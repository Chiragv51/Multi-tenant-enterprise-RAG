"""0005_tenant_lifecycle_acl_hardening

Ticket T4a:
1. tenants:
   - Add status enum ('active', 'suspended', 'deletion_pending', 'deleted'), default 'active'
   - Add deleted_at TIMESTAMPTZ NULLABLE
   - Add is_platform BOOLEAN NOT NULL DEFAULT false
   - Add partial unique index uq_tenants_is_platform ON (is_platform) WHERE is_platform = true
   - Add unique index uq_tenants_lower_name ON (lower(btrim(name)))
2. users:
   - Add normalized_email VARCHAR(320) GENERATED ALWAYS AS (lower(btrim(email))) STORED NOT NULL
   - Drop old constraint uq_users_tenant_email
   - Create unique constraint uq_users_tenant_normalized_email ON (tenant_id, normalized_email)
3. groups:
   - Add unique index uq_groups_tenant_lower_name ON (tenant_id, lower(btrim(name)))
4. usage_events:
   - Change tenant_id FK from ON DELETE CASCADE to ON DELETE RESTRICT
5. document_acl (Option B):
   - Add user_id UUID NULLABLE
   - Add group_id UUID NULLABLE
   - Migrate data from principal_id: user_id = principal_id for user, group_id = principal_id for group
   - Drop index ix_document_acl_lookup
   - Drop column principal_id
   - Add composite FK fk_document_acl_user (tenant_id, user_id) -> users(tenant_id, id) ON DELETE CASCADE
   - Add composite FK fk_document_acl_group (tenant_id, group_id) -> groups(tenant_id, id) ON DELETE CASCADE
   - Add indexes on (tenant_id, user_id) and (tenant_id, group_id)
   - Add index ix_document_acl_lookup on (document_id, principal_type, user_id, group_id)
   - Add check constraint ck_document_acl_principal_target
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str = "0004"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    conn = op.get_bind()

    # -------------------------------------------------------------------------
    # 0. Pre-checks: Fail and report if existing data violates new constraints
    # -------------------------------------------------------------------------
    # Check tenants unique lower(btrim(name))
    duplicate_tenants = conn.execute(sa.text("""
            SELECT lower(btrim(name)), count(*)
            FROM tenants
            GROUP BY lower(btrim(name))
            HAVING count(*) > 1;
            """)).fetchall()
    if duplicate_tenants:
        offenders = [f"name='{r[0]}' (count={r[1]})" for r in duplicate_tenants]
        raise ValueError(
            f"Existing tenants violate unique name constraint: {', '.join(offenders)}"
        )

    # Check users unique (tenant_id, lower(btrim(email)))
    duplicate_users = conn.execute(sa.text("""
            SELECT tenant_id, lower(btrim(email)), count(*)
            FROM users
            GROUP BY tenant_id, lower(btrim(email))
            HAVING count(*) > 1;
            """)).fetchall()
    if duplicate_users:
        offenders = [
            f"tenant_id={r[0]} email='{r[1]}' (count={r[2]})" for r in duplicate_users
        ]
        raise ValueError(
            f"Existing users violate unique normalized_email constraint: {', '.join(offenders)}"
        )

    # Check groups unique (tenant_id, lower(btrim(name)))
    duplicate_groups = conn.execute(sa.text("""
            SELECT tenant_id, lower(btrim(name)), count(*)
            FROM groups
            GROUP BY tenant_id, lower(btrim(name))
            HAVING count(*) > 1;
            """)).fetchall()
    if duplicate_groups:
        offenders = [
            f"tenant_id={r[0]} name='{r[1]}' (count={r[2]})" for r in duplicate_groups
        ]
        raise ValueError(
            f"Existing groups violate unique lower name constraint: {', '.join(offenders)}"
        )

    # Check document_acl referential integrity for existing rows
    orphaned_acl_users = conn.execute(sa.text("""
            SELECT da.id, da.tenant_id, da.principal_id
            FROM document_acl da
            LEFT JOIN users u ON u.tenant_id = da.tenant_id AND u.id = da.principal_id
            WHERE da.principal_type = 'user' AND u.id IS NULL;
            """)).fetchall()
    if orphaned_acl_users:
        offenders = [str(r[0]) for r in orphaned_acl_users]
        raise ValueError(
            f"Document ACL rows have orphaned user principals: {', '.join(offenders)}"
        )

    orphaned_acl_groups = conn.execute(sa.text("""
            SELECT da.id, da.tenant_id, da.principal_id
            FROM document_acl da
            LEFT JOIN groups g ON g.tenant_id = da.tenant_id AND g.id = da.principal_id
            WHERE da.principal_type = 'group' AND g.id IS NULL;
            """)).fetchall()
    if orphaned_acl_groups:
        offenders = [str(r[0]) for r in orphaned_acl_groups]
        raise ValueError(
            f"Document ACL rows have orphaned group principals: {', '.join(offenders)}"
        )

    # -------------------------------------------------------------------------
    # 1. tenants
    # -------------------------------------------------------------------------
    op.execute(
        "CREATE TYPE tenant_status AS ENUM ('active', 'suspended', 'deletion_pending', 'deleted');"
    )
    op.add_column(
        "tenants",
        sa.Column(
            "status",
            postgresql.ENUM(
                "active",
                "suspended",
                "deletion_pending",
                "deleted",
                name="tenant_status",
                create_type=False,
            ),
            nullable=False,
            server_default="active",
        ),
    )
    op.add_column(
        "tenants",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "tenants",
        sa.Column(
            "is_platform",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_tenants_is_platform ON tenants (is_platform) WHERE is_platform = true;"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_tenants_lower_name ON tenants (lower(btrim(name)));"
    )

    # -------------------------------------------------------------------------
    # 2. users
    # -------------------------------------------------------------------------
    op.execute(
        "ALTER TABLE users ADD COLUMN normalized_email VARCHAR(320) "
        "GENERATED ALWAYS AS (lower(btrim(email))) STORED NOT NULL;"
    )
    op.drop_constraint("uq_users_tenant_email", "users", type_="unique")
    op.create_unique_constraint(
        "uq_users_tenant_normalized_email", "users", ["tenant_id", "normalized_email"]
    )

    # -------------------------------------------------------------------------
    # 3. groups
    # -------------------------------------------------------------------------
    op.execute(
        "CREATE UNIQUE INDEX uq_groups_tenant_lower_name ON groups (tenant_id, lower(btrim(name)));"
    )

    # -------------------------------------------------------------------------
    # 4. usage_events (ON DELETE CASCADE -> ON DELETE RESTRICT)
    # -------------------------------------------------------------------------
    op.drop_constraint(
        "usage_events_tenant_id_fkey", "usage_events", type_="foreignkey"
    )
    op.create_foreign_key(
        "usage_events_tenant_id_fkey",
        "usage_events",
        "tenants",
        ["tenant_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # -------------------------------------------------------------------------
    # 5. document_acl (Option B: user_id, group_id, composite FKs, CHECK)
    # -------------------------------------------------------------------------
    op.add_column(
        "document_acl",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "document_acl",
        sa.Column("group_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    # Migrate existing data
    op.execute("""
        UPDATE document_acl
        SET user_id = principal_id
        WHERE principal_type = 'user';
        """)
    op.execute("""
        UPDATE document_acl
        SET group_id = principal_id
        WHERE principal_type = 'group';
        """)

    op.drop_index("ix_document_acl_lookup", table_name="document_acl")
    op.drop_column("document_acl", "principal_id")

    op.create_foreign_key(
        "fk_document_acl_user",
        "document_acl",
        "users",
        ["tenant_id", "user_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_document_acl_group",
        "document_acl",
        "groups",
        ["tenant_id", "group_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )

    op.create_index(
        "ix_document_acl_tenant_user",
        "document_acl",
        ["tenant_id", "user_id"],
    )
    op.create_index(
        "ix_document_acl_tenant_group",
        "document_acl",
        ["tenant_id", "group_id"],
    )
    op.create_index(
        "ix_document_acl_lookup",
        "document_acl",
        ["document_id", "principal_type", "user_id", "group_id"],
    )

    op.execute("""
        ALTER TABLE document_acl
        ADD CONSTRAINT ck_document_acl_principal_target CHECK (
            (principal_type = 'tenant' AND user_id IS NULL AND group_id IS NULL) OR
            (principal_type = 'user' AND user_id IS NOT NULL AND group_id IS NULL) OR
            (principal_type = 'group' AND group_id IS NOT NULL AND user_id IS NULL)
        );
        """)


def downgrade() -> None:
    # -------------------------------------------------------------------------
    # 5. document_acl (revert Option B)
    # -------------------------------------------------------------------------
    op.execute(
        "ALTER TABLE document_acl DROP CONSTRAINT IF EXISTS ck_document_acl_principal_target;"
    )
    op.drop_index("ix_document_acl_lookup", table_name="document_acl")
    op.drop_index("ix_document_acl_tenant_group", table_name="document_acl")
    op.drop_index("ix_document_acl_tenant_user", table_name="document_acl")
    op.drop_constraint("fk_document_acl_group", "document_acl", type_="foreignkey")
    op.drop_constraint("fk_document_acl_user", "document_acl", type_="foreignkey")

    op.add_column(
        "document_acl",
        sa.Column("principal_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    op.execute("""
        UPDATE document_acl
        SET principal_id = user_id
        WHERE principal_type = 'user';
        """)
    op.execute("""
        UPDATE document_acl
        SET principal_id = group_id
        WHERE principal_type = 'group';
        """)

    op.create_index(
        "ix_document_acl_lookup",
        "document_acl",
        ["document_id", "principal_type", "principal_id"],
    )

    op.drop_column("document_acl", "group_id")
    op.drop_column("document_acl", "user_id")

    # -------------------------------------------------------------------------
    # 4. usage_events (RESTRICT -> CASCADE)
    # -------------------------------------------------------------------------
    op.drop_constraint(
        "usage_events_tenant_id_fkey", "usage_events", type_="foreignkey"
    )
    op.create_foreign_key(
        "usage_events_tenant_id_fkey",
        "usage_events",
        "tenants",
        ["tenant_id"],
        ["id"],
        ondelete="CASCADE",
    )

    # -------------------------------------------------------------------------
    # 3. groups
    # -------------------------------------------------------------------------
    op.execute("DROP INDEX IF EXISTS uq_groups_tenant_lower_name;")

    # -------------------------------------------------------------------------
    # 2. users
    # -------------------------------------------------------------------------
    op.drop_constraint("uq_users_tenant_normalized_email", "users", type_="unique")
    op.create_unique_constraint(
        "uq_users_tenant_email", "users", ["tenant_id", "email"]
    )
    op.drop_column("users", "normalized_email")

    # -------------------------------------------------------------------------
    # 1. tenants
    # -------------------------------------------------------------------------
    op.execute("DROP INDEX IF EXISTS uq_tenants_lower_name;")
    op.execute("DROP INDEX IF EXISTS uq_tenants_is_platform;")
    op.drop_column("tenants", "is_platform")
    op.drop_column("tenants", "deleted_at")
    op.drop_column("tenants", "status")
    op.execute("DROP TYPE IF EXISTS tenant_status;")
