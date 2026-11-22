"""app/api/v1/documents.py — Document management routes (T4b/T12 placeholder).

Routes:
- GET /v1/documents: List accessible documents within current tenant. Requires authenticated user (employee, tenant_admin, platform_admin).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_authenticated_user
from app.core.tenant import TenantContext
from app.db.models import Document, DocumentACL, PrincipalType, UserGroup
from app.db.session import get_current_tenant_db

router = APIRouter(prefix="/documents", tags=["Documents"])


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    title: str
    status: str
    created_at: datetime


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> list[DocumentResponse]:
    """List documents for the current tenant."""
    stmt = (
        select(Document)
        .where(Document.tenant_id == ctx.tenant_id)
        .order_by(Document.created_at)
    )
    result = await session.execute(stmt)
    docs = result.scalars().all()
    return [DocumentResponse.model_validate(d) for d in docs]


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: uuid.UUID,
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentResponse:
    """Retrieve document metadata by ID within current tenant."""
    stmt = select(Document).where(
        Document.tenant_id == ctx.tenant_id,
        Document.id == document_id,
    )
    result = await session.execute(stmt)
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    # Enforce ADR-03 Document ACL visibility for non-admin users
    if ctx.role not in ("tenant_admin", "platform_admin"):
        user_groups_subq = select(UserGroup.group_id).where(
            UserGroup.tenant_id == ctx.tenant_id,
            UserGroup.user_id == ctx.user_id,
        )
        acl_stmt = (
            select(DocumentACL.id)
            .where(
                DocumentACL.tenant_id == ctx.tenant_id,
                DocumentACL.document_id == document_id,
                or_(
                    DocumentACL.principal_type == PrincipalType.tenant,
                    (DocumentACL.principal_type == PrincipalType.user)
                    & (DocumentACL.user_id == ctx.user_id),
                    (DocumentACL.principal_type == PrincipalType.group)
                    & DocumentACL.group_id.in_(user_groups_subq),
                ),
            )
            .limit(1)
        )
        acl_match = (await session.execute(acl_stmt)).scalar_one_or_none()
        if not acl_match:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Document not found.",
            )

    return DocumentResponse.model_validate(doc)
