"""tests/security/test_schema_constraints.py — Schema constraint, cascade, and integrity tests.

Ticket T4a:
- B4: Document ACL cascades and check constraint:
  - Group deletion cascades to its DocumentACL rows.
  - User deletion cascades to its DocumentACL rows.
  - Cross-tenant user/group DocumentACL insert is rejected by composite FK.
  - Check constraint enforces valid principal target combinations.
- B5: usage_events preservation & tenant hard delete restriction:
  - usage_events survive user deletion.
  - Hard-deleting a tenant that has usage_events fails due to ON DELETE RESTRICT.
- B8: Regression: cross-tenant membership insert rejected by composite FK.
- B9: Uniqueness constraints:
  - Same email in two different tenants is allowed.
  - Same tenant with case/whitespace differences in email is rejected.
  - Same group name with case/whitespace differences in same tenant is rejected.
  - Same group name in different tenants is allowed.
  - Same tenant name with case/whitespace differences globally is rejected.
  - At most one tenant can have is_platform = true.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.db.models import (
    Document,
    DocumentACL,
    DocumentStatus,
    Group,
    PrincipalType,
    Tenant,
    UsageEvent,
    User,
    UserGroup,
)
from app.db.session import AsyncPlatformSessionLocal, set_tenant_context

settings = get_settings()

engine = create_async_engine(
    settings.DATABASE_URL,
    echo=False,
    poolclass=NullPool,
)
SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest.fixture
async def tenant_ids() -> tuple[uuid.UUID, uuid.UUID]:
    """Retrieve CityCare and SecureLife tenant IDs."""
    async with AsyncPlatformSessionLocal() as session:
        stmt = select(Tenant.id, Tenant.name).where(
            Tenant.name.in_(["CityCare", "SecureLife"])
        )
        res = await session.execute(stmt)
        id_map = {name: t_id for t_id, name in res.all()}
        return id_map["CityCare"], id_map["SecureLife"]


# ==============================================================================
# B4. Document ACL DB Constraints & Cascades
# ==============================================================================


@pytest.mark.asyncio
async def test_group_delete_cascades_to_document_acl(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Deleting a group must cascade and delete all associated DocumentACL rows."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)

            # 1. Create document and group
            doc = Document(
                tenant_id=tenant_a,
                title=f"Doc for Group Cascade {unique_suffix}",
                source_hash=f"hash_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            group = Group(
                tenant_id=tenant_a,
                name=f"Group Cascade {unique_suffix}",
            )
            session.add_all([doc, group])
            await session.flush()

            # 2. Add ACL row pointing to group
            acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc.id,
                principal_type=PrincipalType.group,
                group_id=group.id,
            )
            session.add(acl)
            await session.flush()
            acl_id = acl.id

            # Verify ACL exists
            assert (await session.get(DocumentACL, acl_id)) is not None

            # 3. Delete group
            await session.delete(group)
            await session.flush()
            session.expire_all()

            # 4. Verify ACL row was automatically deleted by CASCADE
            result = await session.execute(
                select(DocumentACL).where(
                    DocumentACL.tenant_id == tenant_a,
                    DocumentACL.id == acl_id,
                )
            )
            assert result.scalar_one_or_none() is None

            # Clean up document
            await session.delete(doc)


@pytest.mark.asyncio
async def test_user_delete_cascades_to_document_acl(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Deleting a user must cascade and delete all associated DocumentACL rows."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)

            # 1. Create document and user
            doc = Document(
                tenant_id=tenant_a,
                title=f"Doc for User Cascade {unique_suffix}",
                source_hash=f"hash_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            user = User(
                tenant_id=tenant_a,
                email=f"cascade.user.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add_all([doc, user])
            await session.flush()

            # 2. Add ACL row pointing to user
            acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc.id,
                principal_type=PrincipalType.user,
                user_id=user.id,
            )
            session.add(acl)
            await session.flush()
            acl_id = acl.id

            # Verify ACL exists
            assert (await session.get(DocumentACL, acl_id)) is not None

            # 3. Delete user
            await session.delete(user)
            await session.flush()
            session.expire_all()

            # 4. Verify ACL row was automatically deleted by CASCADE
            result = await session.execute(
                select(DocumentACL).where(
                    DocumentACL.tenant_id == tenant_a,
                    DocumentACL.id == acl_id,
                )
            )
            assert result.scalar_one_or_none() is None

            # Clean up document
            await session.delete(doc)


@pytest.mark.asyncio
async def test_cross_tenant_document_acl_insert_rejected(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Inserting an ACL row linking a Tenant A document to a Tenant B user/group must fail."""
    tenant_a, tenant_b = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    # Create User & Group in Tenant B
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            user_b = User(
                tenant_id=tenant_b,
                email=f"user.b.{unique_suffix}@securelife.com",
                role="employee",
            )
            group_b = Group(
                tenant_id=tenant_b,
                name=f"Group B {unique_suffix}",
            )
            session.add_all([user_b, group_b])
            await session.flush()
            user_b_id = user_b.id
            group_b_id = group_b.id

    # Create Document in Tenant A and attempt cross-tenant ACL inserts
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            doc_a = Document(
                tenant_id=tenant_a,
                title=f"Doc A {unique_suffix}",
                source_hash=f"hash_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            session.add(doc_a)
            await session.flush()
            doc_a_id = doc_a.id

    # 1. Attempt linking Tenant A document with Tenant B user
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_user_acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc_a_id,
                principal_type=PrincipalType.user,
                user_id=user_b_id,
            )
            session.add(bad_user_acl)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # 2. Attempt linking Tenant A document with Tenant B group
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_group_acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc_a_id,
                principal_type=PrincipalType.group,
                group_id=group_b_id,
            )
            session.add(bad_group_acl)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Cleanup Tenant A doc and Tenant B user/group
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            d = await session.get(Document, doc_a_id)
            if d:
                await session.delete(d)
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            u = await session.get(User, user_b_id)
            g = await session.get(Group, group_b_id)
            if u:
                await session.delete(u)
            if g:
                await session.delete(g)


@pytest.mark.asyncio
async def test_document_acl_check_constraint_rejects_invalid_targets(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """CHECK constraint ck_document_acl_principal_target must reject invalid principal combinations."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            doc = Document(
                tenant_id=tenant_a,
                title=f"Doc Check {unique_suffix}",
                source_hash=f"hash_{unique_suffix}",
                version=1,
                status=DocumentStatus.indexed,
            )
            user = User(
                tenant_id=tenant_a,
                email=f"user.check.{unique_suffix}@citycare.org",
                role="employee",
            )
            group = Group(
                tenant_id=tenant_a,
                name=f"Group Check {unique_suffix}",
            )
            session.add_all([doc, user, group])
            await session.flush()
            doc_id, user_id, group_id = doc.id, user.id, group.id

    # Scenario 1: principal_type='user' but user_id is NULL
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=None,
            )
            session.add(bad_acl)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Scenario 2: principal_type='group' but group_id is NULL
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc_id,
                principal_type=PrincipalType.group,
                group_id=None,
            )
            session.add(bad_acl)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Scenario 3: principal_type='tenant' but user_id is NOT NULL
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc_id,
                principal_type=PrincipalType.tenant,
                user_id=user_id,
            )
            session.add(bad_acl)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Scenario 4: principal_type='user' but both user_id AND group_id are provided
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_acl = DocumentACL(
                tenant_id=tenant_a,
                document_id=doc_id,
                principal_type=PrincipalType.user,
                user_id=user_id,
                group_id=group_id,
            )
            session.add(bad_acl)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            d = await session.get(Document, doc_id)
            u = await session.get(User, user_id)
            g = await session.get(Group, group_id)
            if d:
                await session.delete(d)
            if u:
                await session.delete(u)
            if g:
                await session.delete(g)


# ==============================================================================
# B5. usage_events Preservation & Tenant Hard Delete Restrict
# ==============================================================================


@pytest.mark.asyncio
async def test_usage_events_survive_user_deletion(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Deleting a user must preserve historical usage_events without foreign key cascading."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=f"audit.user.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

            event = UsageEvent(
                tenant_id=tenant_a,
                user_id=user_id,
                query_tokens=100,
                answer_tokens=250,
                cost=0.005,
                latency_ms=120,
            )
            session.add(event)
            await session.flush()
            event_id = event.id

            # Delete user
            await session.delete(user)
            await session.flush()

            # Verify usage_event is intact
            preserved_event = await session.get(UsageEvent, event_id)
            assert preserved_event is not None
            assert preserved_event.user_id == user_id

            # Clean up event
            await session.delete(preserved_event)


@pytest.mark.asyncio
async def test_hard_deleting_tenant_with_usage_events_fails_restrict() -> None:
    """Hard-deleting a tenant that has usage_events must be blocked by ON DELETE RESTRICT."""
    unique_suffix = uuid.uuid4().hex[:8]
    random_user_id = uuid.uuid4()

    async with SessionLocal() as session:
        async with session.begin():
            temp_tenant = Tenant(
                name=f"Temp Tenant {unique_suffix}",
                plan="free",
                rate_limit=30,
            )
            session.add(temp_tenant)
            await session.flush()
            temp_id = temp_tenant.id

        async with session.begin():
            await set_tenant_context(session, temp_id)
            event = UsageEvent(
                tenant_id=temp_id,
                user_id=random_user_id,
                query_tokens=50,
                answer_tokens=50,
                cost=0.001,
                latency_ms=80,
            )
            session.add(event)
            await session.flush()
            event_id = event.id

        # Attempt to hard-delete the tenant while usage_events exist
        async with session.begin():
            tenant_to_delete = await session.get(Tenant, temp_id)
            assert tenant_to_delete is not None
            await session.delete(tenant_to_delete)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

        # Teardown: delete usage_events first, then delete tenant
        async with session.begin():
            await set_tenant_context(session, temp_id)
            ev = await session.get(UsageEvent, event_id)
            if ev:
                await session.delete(ev)

        async with session.begin():
            t = await session.get(Tenant, temp_id)
            if t:
                await session.delete(t)


# ==============================================================================
# B8. Cross-Tenant Membership Insert Rejected by Composite FK
# ==============================================================================


@pytest.mark.asyncio
async def test_cross_tenant_membership_insert_rejected(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Attempting to assign a Tenant A user to a Tenant B group must be rejected by composite FK."""
    tenant_a, tenant_b = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]

    # Create User in Tenant A
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user_a = User(
                tenant_id=tenant_a,
                email=f"cross.user.{unique_suffix}@citycare.org",
                role="employee",
            )
            session.add(user_a)
            await session.flush()
            user_a_id = user_a.id

    # Create Group in Tenant B
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            group_b = Group(
                tenant_id=tenant_b,
                name=f"Cross Group {unique_suffix}",
            )
            session.add(group_b)
            await session.flush()
            group_b_id = group_b.id

    # 1. Attempt membership with tenant_id = tenant_a (mismatch on group FK)
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            bad_membership_1 = UserGroup(
                tenant_id=tenant_a,
                user_id=user_a_id,
                group_id=group_b_id,
            )
            session.add(bad_membership_1)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # 2. Attempt membership with tenant_id = tenant_b (mismatch on user FK)
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            bad_membership_2 = UserGroup(
                tenant_id=tenant_b,
                user_id=user_a_id,
                group_id=group_b_id,
            )
            session.add(bad_membership_2)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            u = await session.get(User, user_a_id)
            if u:
                await session.delete(u)
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            g = await session.get(Group, group_b_id)
            if g:
                await session.delete(g)


# ==============================================================================
# B9. Uniqueness Constraints
# ==============================================================================


@pytest.mark.asyncio
async def test_uniqueness_same_email_in_two_tenants_allowed(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """The same email address can exist in multiple distinct tenants."""
    tenant_a, tenant_b = tenant_ids
    shared_email = f"shared.consultant.{uuid.uuid4().hex[:8]}@partner.org"

    # User in Tenant A
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user_a = User(
                tenant_id=tenant_a,
                email=shared_email,
                role="employee",
            )
            session.add(user_a)
            await session.flush()
            user_a_id = user_a.id

    # User in Tenant B with identical email
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            user_b = User(
                tenant_id=tenant_b,
                email=shared_email,
                role="employee",
            )
            session.add(user_b)
            await session.flush()
            user_b_id = user_b.id

    assert user_a_id != user_b_id

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            u = await session.get(User, user_a_id)
            if u:
                await session.delete(u)
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            u = await session.get(User, user_b_id)
            if u:
                await session.delete(u)


@pytest.mark.asyncio
async def test_uniqueness_same_tenant_different_case_whitespace_email_rejected(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Within the same tenant, emails varying only by case or whitespace must be rejected."""
    tenant_a, _ = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]
    base_email = f"unique.nurse.{unique_suffix}@citycare.org"

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            user = User(
                tenant_id=tenant_a,
                email=base_email,
                role="nurse",
            )
            session.add(user)
            await session.flush()
            user_id = user.id

    # Attempt to insert same email with uppercase and leading/trailing whitespace
    cased_whitespace_email = f"   UNIQUE.NURSE.{unique_suffix}@CITYCARE.ORG   "
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            dupe_user = User(
                tenant_id=tenant_a,
                email=cased_whitespace_email,
                role="nurse",
            )
            session.add(dupe_user)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            u = await session.get(User, user_id)
            if u:
                await session.delete(u)


@pytest.mark.asyncio
async def test_uniqueness_group_name_case_whitespace_in_same_tenant_rejected(
    tenant_ids: tuple[uuid.UUID, uuid.UUID],
) -> None:
    """Within a tenant, group names varying only by case or whitespace must be rejected."""
    tenant_a, tenant_b = tenant_ids
    unique_suffix = uuid.uuid4().hex[:8]
    base_name = f"Cardiology Unit {unique_suffix}"

    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            group = Group(
                tenant_id=tenant_a,
                name=base_name,
            )
            session.add(group)
            await session.flush()
            group_a_id = group.id

    # Same group name with whitespace and uppercase in same tenant must fail
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            dupe_group = Group(
                tenant_id=tenant_a,
                name=f"   CARDIOLOGY UNIT {unique_suffix}   ",
            )
            session.add(dupe_group)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Same group name in Tenant B is allowed
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            group_b = Group(
                tenant_id=tenant_b,
                name=base_name,
            )
            session.add(group_b)
            await session.flush()
            group_b_id = group_b.id

    assert group_a_id != group_b_id

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            await set_tenant_context(session, tenant_a)
            g = await session.get(Group, group_a_id)
            if g:
                await session.delete(g)
        async with session.begin():
            await set_tenant_context(session, tenant_b)
            g = await session.get(Group, group_b_id)
            if g:
                await session.delete(g)


@pytest.mark.asyncio
async def test_uniqueness_tenant_name_case_whitespace_rejected() -> None:
    """Globally, tenant names varying only by case or whitespace must be rejected."""
    unique_suffix = uuid.uuid4().hex[:8]
    base_name = f"Global Health Network {unique_suffix}"

    async with SessionLocal() as session:
        async with session.begin():
            tenant = Tenant(name=base_name)
            session.add(tenant)
            await session.flush()
            tenant_id = tenant.id

    # Attempt inserting with different casing and whitespace
    async with SessionLocal() as session:
        async with session.begin():
            dupe_tenant = Tenant(name=f"  GLOBAL HEALTH NETWORK {unique_suffix}  ")
            session.add(dupe_tenant)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            t = await session.get(Tenant, tenant_id)
            if t:
                await session.delete(t)


@pytest.mark.asyncio
async def test_uniqueness_is_platform_partial_index() -> None:
    """At most one tenant can have is_platform = true; multiple false values are allowed."""
    unique_suffix = uuid.uuid4().hex[:8]

    # Create first platform tenant
    async with SessionLocal() as session:
        async with session.begin():
            platform_tenant_1 = Tenant(
                name=f"Platform Tenant 1 {unique_suffix}",
                is_platform=True,
            )
            session.add(platform_tenant_1)
            await session.flush()
            pt1_id = platform_tenant_1.id

    # Attempt to create a second platform tenant with is_platform=True
    async with SessionLocal() as session:
        async with session.begin():
            platform_tenant_2 = Tenant(
                name=f"Platform Tenant 2 {unique_suffix}",
                is_platform=True,
            )
            session.add(platform_tenant_2)
            with pytest.raises((IntegrityError, DBAPIError)):
                await session.flush()

    # Multiple tenants with is_platform=False are allowed
    async with SessionLocal() as session:
        async with session.begin():
            non_platform_1 = Tenant(
                name=f"Non Platform 1 {unique_suffix}",
                is_platform=False,
            )
            non_platform_2 = Tenant(
                name=f"Non Platform 2 {unique_suffix}",
                is_platform=False,
            )
            session.add_all([non_platform_1, non_platform_2])
            await session.flush()
            np1_id, np2_id = non_platform_1.id, non_platform_2.id

    # Cleanup
    async with SessionLocal() as session:
        async with session.begin():
            t1 = await session.get(Tenant, pt1_id)
            t2 = await session.get(Tenant, np1_id)
            t3 = await session.get(Tenant, np2_id)
            if t1:
                await session.delete(t1)
            if t2:
                await session.delete(t2)
            if t3:
                await session.delete(t3)
