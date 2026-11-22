"""app/api/v1/users.py — Tenant user management routes (T4b/T4c).

Routes:
- GET /v1/users: List users within current tenant. Requires tenant_admin or platform_admin.
- POST /v1/users: Create a new user within current tenant.
- PATCH /v1/users/{user_id}: Update user role, email, or credentials.
- DELETE /v1/users/{user_id}: Delete user.
Enforces:
- Strict tenant scoping (cross-tenant access rejected with 404).
- Employee privilege escalation prevention (cannot create or promote to admin).
- Tenant admin cannot assign platform_admin role (HTTP 403).
- Last admin protection with row-level database locking (HTTP 400).
- Machine API keys blocked from human user administration routes (HTTP 403).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_tenant_admin
from app.core.security import MAX_BCRYPT_PASSWORD_BYTES, VALID_ROLES, get_password_hash
from app.core.tenant import TenantContext
from app.db.models import User
from app.db.session import get_current_tenant_db

router = APIRouter(prefix="/users", tags=["Users"])


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    role: str
    created_at: datetime


class CreateUserRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    role: str = Field(default="employee")
    password: str | None = Field(default=None, max_length=MAX_BCRYPT_PASSWORD_BYTES)


class UpdateUserRequest(BaseModel):
    email: str | None = Field(default=None, min_length=3, max_length=320)
    role: str | None = Field(default=None)
    password: str | None = Field(default=None, max_length=MAX_BCRYPT_PASSWORD_BYTES)


@router.get("", response_model=list[UserResponse])
async def list_users(
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> list[UserResponse]:
    """List all users belonging to the current tenant."""
    stmt = select(User).where(User.tenant_id == ctx.tenant_id).order_by(User.created_at)
    result = await session.execute(stmt)
    users = result.scalars().all()
    return [UserResponse.model_validate(u) for u in users]


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: uuid.UUID,
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> UserResponse:
    """Retrieve a single user by ID within the current tenant."""
    stmt = select(User).where(
        User.tenant_id == ctx.tenant_id,
        User.id == user_id,
    )
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )
    return UserResponse.model_validate(user)


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> UserResponse:
    """Create a new user within the current tenant."""
    clean_email = payload.email.strip().lower()
    if "@" not in clean_email or len(clean_email) < 3:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid email address format.",
        )

    clean_role = payload.role.strip()
    if clean_role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid role. Role must be one of: {', '.join(sorted(VALID_ROLES))}",
        )

    # Escalation protection: Only platform_admin can create or assign platform_admin
    if clean_role == "platform_admin" and ctx.role != "platform_admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant admins cannot create or assign platform_admin role.",
        )

    # Duplicate email check scoped to current tenant
    existing = await session.execute(
        select(User).where(
            User.tenant_id == ctx.tenant_id,
            func.lower(func.btrim(User.email)) == clean_email,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User with this email already exists in this tenant.",
        )

    password_hash = get_password_hash(payload.password) if payload.password else None

    new_user = User(
        tenant_id=ctx.tenant_id,
        email=payload.email.strip(),
        role=clean_role,
        password_hash=password_hash,
    )
    session.add(new_user)
    await session.flush()
    return UserResponse.model_validate(new_user)


@router.patch("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: uuid.UUID,
    payload: UpdateUserRequest,
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> UserResponse:
    """Update user role, email, or credentials with last-admin and escalation protection."""
    # Serialize tenant admin operations using PostgreSQL advisory transaction lock
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:tenant_str))"),
        {"tenant_str": str(ctx.tenant_id)},
    )

    # Retrieve target user
    target_stmt = select(User).where(
        User.tenant_id == ctx.tenant_id,
        User.id == user_id,
    )
    target_res = await session.execute(target_stmt)
    target_user = target_res.scalar_one_or_none()
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    # Role update checks
    if payload.role is not None:
        clean_role = payload.role.strip()
        if clean_role not in VALID_ROLES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid role. Role must be one of: {', '.join(sorted(VALID_ROLES))}",
            )

        if clean_role == target_user.role:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"User already has role '{clean_role}'.",
            )

        # Escalation check
        if clean_role == "platform_admin" and ctx.role != "platform_admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant admins cannot create or assign platform_admin role.",
            )

        # Last admin demotion check
        if target_user.role == "tenant_admin" and clean_role != "tenant_admin":
            count_stmt = (
                select(func.count())
                .select_from(User)
                .where(
                    User.tenant_id == ctx.tenant_id,
                    User.role == "tenant_admin",
                )
            )
            admin_count = (await session.execute(count_stmt)).scalar_one()
            if admin_count <= 1:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Cannot delete or demote the last tenant_admin.",
                )

        target_user.role = clean_role

    # Email update check
    if payload.email is not None:
        clean_email = payload.email.strip().lower()
        if "@" not in clean_email or len(clean_email) < 3:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid email address format.",
            )
        existing = await session.execute(
            select(User).where(
                User.tenant_id == ctx.tenant_id,
                func.lower(func.btrim(User.email)) == clean_email,
                User.id != user_id,
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User with this email already exists in this tenant.",
            )
        target_user.email = payload.email.strip()

    # Password update
    if payload.password is not None:
        target_user.password_hash = get_password_hash(payload.password)

    await session.flush()
    return UserResponse.model_validate(target_user)


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: uuid.UUID,
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> Response:
    """Delete a user with last-admin protection."""
    # Serialize tenant admin operations using PostgreSQL advisory transaction lock
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:tenant_str))"),
        {"tenant_str": str(ctx.tenant_id)},
    )

    # Retrieve target user
    target_stmt = select(User).where(
        User.tenant_id == ctx.tenant_id,
        User.id == user_id,
    )
    target_res = await session.execute(target_stmt)
    target_user = target_res.scalar_one_or_none()
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )

    # Last admin deletion check
    if target_user.role == "tenant_admin":
        count_stmt = (
            select(func.count())
            .select_from(User)
            .where(
                User.tenant_id == ctx.tenant_id,
                User.role == "tenant_admin",
            )
        )
        admin_count = (await session.execute(count_stmt)).scalar_one()
        if admin_count <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot delete or demote the last tenant_admin.",
            )

    await session.delete(target_user)
    await session.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
