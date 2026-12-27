"""DocumentACL — per-document access control entries (Option B).

principal_type controls whether access is user-specific, group-specific, or tenant-wide:
  - 'user'   → user_id IS NOT NULL, group_id IS NULL
  - 'group'  → group_id IS NOT NULL, user_id IS NULL
  - 'tenant' → user_id IS NULL, group_id IS NULL (all users of the tenant can access)

Both user_id and group_id carry composite foreign keys (tenant_id + id) to guarantee
referential integrity and eliminate cross-tenant association attacks.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Enum, ForeignKeyConstraint, Index, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.models.base import Base, timestamp_now


class PrincipalType(enum.StrEnum):
    user = "user"
    group = "group"
    tenant = "tenant"


class DocumentACL(Base):
    __tablename__ = "document_acl"

    __table_args__ = (
        # Composite FK ensures document belongs to same tenant (cross-tenant mismatch guard)
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
            name="fk_document_acl_document",
        ),
        # Composite FK to users table (Option B)
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["users.tenant_id", "users.id"],
            ondelete="CASCADE",
            name="fk_document_acl_user",
        ),
        # Composite FK to groups table (Option B)
        ForeignKeyConstraint(
            ["tenant_id", "group_id"],
            ["groups.tenant_id", "groups.id"],
            ondelete="CASCADE",
            name="fk_document_acl_group",
        ),
        # Indexes for fast lookup
        Index("ix_document_acl_tenant_user", "tenant_id", "user_id"),
        Index("ix_document_acl_tenant_group", "tenant_id", "group_id"),
        Index(
            "ix_document_acl_lookup",
            "document_id",
            "principal_type",
            "user_id",
            "group_id",
        ),
        # Partial unique indexes preventing duplicate grants (T11a)
        Index(
            "uq_document_acl_tenant",
            "tenant_id",
            "document_id",
            unique=True,
            postgresql_where=text("principal_type = 'tenant'"),
        ),
        Index(
            "uq_document_acl_user",
            "tenant_id",
            "document_id",
            "user_id",
            unique=True,
            postgresql_where=text("principal_type = 'user' AND user_id IS NOT NULL"),
        ),
        Index(
            "uq_document_acl_group",
            "tenant_id",
            "document_id",
            "group_id",
            unique=True,
            postgresql_where=text("principal_type = 'group' AND group_id IS NOT NULL"),
        ),
        # Check constraint: target matches principal_type exactly
        CheckConstraint(
            "(principal_type = 'tenant' AND user_id IS NULL AND group_id IS NULL) OR "
            "(principal_type = 'user' AND user_id IS NOT NULL AND group_id IS NULL) OR "
            "(principal_type = 'group' AND group_id IS NOT NULL AND user_id IS NULL)",
            name="ck_document_acl_principal_target",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    principal_type: Mapped[PrincipalType] = mapped_column(
        Enum(PrincipalType, name="principal_type"),
        nullable=False,
    )
    # Option B: non-polymorphic, composite-FK protected targets
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = timestamp_now()

    # Relationships
    document: Mapped["Document"] = relationship(  # noqa: F821
        back_populates="acl_entries",
        foreign_keys="[DocumentACL.tenant_id, DocumentACL.document_id]",
    )
    user: Mapped["User | None"] = relationship(  # noqa: F821
        foreign_keys="[DocumentACL.tenant_id, DocumentACL.user_id]",
        overlaps="acl_entries,document",
    )
    group: Mapped["Group | None"] = relationship(  # noqa: F821
        foreign_keys="[DocumentACL.tenant_id, DocumentACL.group_id]",
        overlaps="acl_entries,document,user",
    )
