"""0007_document_acl_exclusivity_and_uniqueness

T11a ACL Schema Hardening:
1. Partial unique indexes:
   - uq_document_acl_tenant: at most 1 tenant-wide grant per document.
   - uq_document_acl_user: prevent duplicate user grants per document.
   - uq_document_acl_group: prevent duplicate group grants per document.
2. Mutual exclusivity trigger with concurrency safety:
   - Locks parent document row (FOR UPDATE) to serialize concurrent ACL modifications.
   - Ensures a document cannot have both tenant-wide and user/group ACL entries.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str = "0006"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    # 1. Partial Unique Indexes
    op.create_index(
        "uq_document_acl_tenant",
        "document_acl",
        ["tenant_id", "document_id"],
        unique=True,
        postgresql_where=sa.text("principal_type = 'tenant'"),
    )
    op.create_index(
        "uq_document_acl_user",
        "document_acl",
        ["tenant_id", "document_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("principal_type = 'user' AND user_id IS NOT NULL"),
    )
    op.create_index(
        "uq_document_acl_group",
        "document_acl",
        ["tenant_id", "document_id", "group_id"],
        unique=True,
        postgresql_where=sa.text("principal_type = 'group' AND group_id IS NOT NULL"),
    )

    # 2. Concurrency-Safe Trigger Function
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_document_acl_enforce_exclusivity()
        RETURNS TRIGGER AS $$
        BEGIN
            -- Concurrency guard: Lock parent document row to serialize concurrent transactions
            PERFORM 1 FROM documents
            WHERE tenant_id = NEW.tenant_id AND id = NEW.document_id
            FOR UPDATE;

            IF NEW.principal_type = 'tenant' THEN
                IF EXISTS (
                    SELECT 1 FROM document_acl
                    WHERE tenant_id = NEW.tenant_id
                      AND document_id = NEW.document_id
                      AND id <> NEW.id
                ) THEN
                    RAISE EXCEPTION 'ACL Exclusivity Violation: Cannot grant tenant-wide access because document already has restricted user or group ACL entries.'
                        USING ERRCODE = 'check_violation';
                END IF;
            ELSE
                IF EXISTS (
                    SELECT 1 FROM document_acl
                    WHERE tenant_id = NEW.tenant_id
                      AND document_id = NEW.document_id
                      AND principal_type = 'tenant'
                      AND id <> NEW.id
                ) THEN
                    RAISE EXCEPTION 'ACL Exclusivity Violation: Cannot grant restricted user/group access because document is already shared tenant-wide.'
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql;
        """)

    # 3. Create Trigger on document_acl
    op.execute("""
        CREATE TRIGGER trg_document_acl_exclusivity
        BEFORE INSERT OR UPDATE ON document_acl
        FOR EACH ROW
        EXECUTE FUNCTION fn_document_acl_enforce_exclusivity();
        """)


def downgrade() -> None:
    # 1. Drop trigger and function
    op.execute("DROP TRIGGER IF EXISTS trg_document_acl_exclusivity ON document_acl;")
    op.execute("DROP FUNCTION IF EXISTS fn_document_acl_enforce_exclusivity();")

    # 2. Drop partial unique indexes
    op.drop_index("uq_document_acl_group", table_name="document_acl")
    op.drop_index("uq_document_acl_user", table_name="document_acl")
    op.drop_index("uq_document_acl_tenant", table_name="document_acl")
