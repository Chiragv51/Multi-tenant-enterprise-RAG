"""app/api/v1/admin_tenants.py — Platform Administrator Tenant Management Routes (T4b).

Routes:
- GET /v1/admin/tenants: List all tenants across the platform. Strictly restricted to platform_admin.
- POST /v1/admin/tenants: Create a new tenant. Strictly restricted to platform_admin.
- PATCH /v1/admin/tenants/{tenant_id}/status: Update tenant lifecycle status.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_platform_admin
from app.core.tenant import TenantContext
from app.db.models import Tenant, TenantStatus
from app.db.session import get_platform_admin_db

router = APIRouter(prefix="/admin/tenants", tags=["Platform Admin - Tenants"])


class TenantAdminResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    status: TenantStatus
    is_platform: bool
    plan: str
    rate_limit: int
    created_at: datetime


class CreateTenantRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    plan: str = Field(default="free", max_length=64)
    rate_limit: int = Field(default=60, ge=1)


class UpdateTenantStatusRequest(BaseModel):
    status: TenantStatus


@router.get("", response_model=list[TenantAdminResponse])
async def list_tenants_admin(
    ctx: TenantContext = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_platform_admin_db),
) -> list[TenantAdminResponse]:
    """List all enterprise tenants on the platform."""
    stmt = select(Tenant).order_by(Tenant.created_at)
    result = await session.execute(stmt)
    tenants = result.scalars().all()
    return [TenantAdminResponse.model_validate(t) for t in tenants]


@router.post(
    "", response_model=TenantAdminResponse, status_code=status.HTTP_201_CREATED
)
async def create_tenant_admin(
    payload: CreateTenantRequest,
    ctx: TenantContext = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_platform_admin_db),
) -> TenantAdminResponse:
    """Create a new enterprise tenant."""
    clean_name = payload.name.strip()
    if not clean_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Tenant name cannot be empty.",
        )

    # Check for duplicate name
    existing = await session.execute(
        select(Tenant).where(func.lower(func.btrim(Tenant.name)) == clean_name.lower())
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A tenant with this name already exists.",
        )

    tenant = Tenant(
        name=clean_name,
        plan=payload.plan,
        rate_limit=payload.rate_limit,
        status=TenantStatus.active,
        is_platform=False,
    )
    session.add(tenant)
    await session.flush()
    return TenantAdminResponse.model_validate(tenant)


@router.patch("/{tenant_id}/status", response_model=TenantAdminResponse)
async def update_tenant_status(
    tenant_id: uuid.UUID,
    payload: UpdateTenantStatusRequest,
    ctx: TenantContext = Depends(require_platform_admin),
    session: AsyncSession = Depends(get_platform_admin_db),
) -> TenantAdminResponse:
    """Update tenant status (e.g. suspend, activate, schedule deletion)."""
    tenant = await session.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found.",
        )

    if tenant.is_platform and payload.status in (
        TenantStatus.suspended,
        TenantStatus.deletion_pending,
        TenantStatus.deleted,
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot suspend, delete, or deactivate the internal platform tenant.",
        )

    if payload.status == TenantStatus.deleted:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot mark tenant as 'deleted' directly. Transition to 'deletion_pending' to initiate asynchronous cleanup.",
        )

    tenant.status = payload.status
    await session.flush()
    return TenantAdminResponse.model_validate(tenant)
