"""0006_sprint2_ingestion_pipeline

Sprint 2 Ingestion Pipeline Migration:
1. documents:
   - Add file_size BIGINT NULLABLE
   - Add mime_type VARCHAR(128) NULLABLE
   - Add storage_path VARCHAR(1024) NULLABLE
   - Add updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
   - Add index ix_documents_tenant_source_hash ON (tenant_id, source_hash)
2. ingestion_jobs:
   - Add progress INTEGER NOT NULL DEFAULT 0
   - Add updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
   - Add index ix_ingestion_jobs_tenant_doc_status ON (tenant_id, document_id, status)
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str = "0005"
branch_labels: str | tuple[str, ...] | None = None
depends_on: str | tuple[str, ...] | None = None


def upgrade() -> None:
    # 1. documents table additions
    op.add_column("documents", sa.Column("file_size", sa.BigInteger(), nullable=True))
    op.add_column("documents", sa.Column("mime_type", sa.String(128), nullable=True))
    op.add_column(
        "documents", sa.Column("storage_path", sa.String(1024), nullable=True)
    )
    op.add_column(
        "documents",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_documents_tenant_source_hash",
        "documents",
        ["tenant_id", "source_hash"],
        unique=False,
    )

    # 2. ingestion_jobs table additions
    op.add_column(
        "ingestion_jobs",
        sa.Column(
            "progress",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "ingestion_jobs",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_ingestion_jobs_tenant_doc_status",
        "ingestion_jobs",
        ["tenant_id", "document_id", "status"],
        unique=False,
    )


def downgrade() -> None:
    # 2. ingestion_jobs rollback
    op.drop_index("ix_ingestion_jobs_tenant_doc_status", table_name="ingestion_jobs")
    op.drop_column("ingestion_jobs", "updated_at")
    op.drop_column("ingestion_jobs", "progress")

    # 1. documents rollback
    op.drop_index("ix_documents_tenant_source_hash", table_name="documents")
    op.drop_column("documents", "updated_at")
    op.drop_column("documents", "storage_path")
    op.drop_column("documents", "mime_type")
    op.drop_column("documents", "file_size")
