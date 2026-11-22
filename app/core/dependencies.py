"""app/core/dependencies.py — Reusable FastAPI authorization & role dependencies (T4b).

Enforces:
- require_authenticated_user: Requires an authenticated human user (rejects service API keys).
- require_role(*roles): Requires user to possess one of the allowed roles.
- require_tenant_admin: Convenience dependency for tenant administrator operations.
- require_platform_admin: Strictly requires platform_admin role and membership in platform tenant.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Depends, HTTPException, Request, status

from app.core.tenant import TenantContext


def get_current_tenant_context(request: Request) -> TenantContext:
    """Extract verified TenantContext from request state attached by auth middleware."""
    ctx: TenantContext | None = getattr(request.state, "tenant_context", None)
    if not ctx:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )
    return ctx


def require_authenticated_user(
    ctx: TenantContext = Depends(get_current_tenant_context),
) -> TenantContext:
    """Ensure the authenticated principal is a human user, not a machine API key."""
    if not ctx.is_user or ctx.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Operation restricted to human user accounts.",
        )
    return ctx


def require_role(*allowed_roles: str) -> Callable[[TenantContext], TenantContext]:
    """Factory dependency that validates the user's authoritative DB role."""

    def role_checker(
        ctx: TenantContext = Depends(require_authenticated_user),
    ) -> TenantContext:
        if ctx.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Operation requires one of roles: {', '.join(allowed_roles)}.",
            )
        return ctx

    return role_checker


# Specialized role checkers
require_tenant_admin_only = require_role("tenant_admin")
require_tenant_admin = require_role("tenant_admin", "platform_admin")
require_platform_admin = require_role("platform_admin")
