import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Match

from app.api.v1.admin_tenants import router as admin_tenants_router
from app.api.v1.api_keys import router as api_keys_router
from app.api.v1.ask import router as ask_router
from app.api.v1.auth import router as auth_router
from app.api.v1.documents import router as documents_router
from app.api.v1.health import router as health_router
from app.api.v1.retrieval import router as retrieval_router
from app.api.v1.usage import router as usage_router
from app.api.v1.users import router as users_router
from app.core.config import get_settings
from app.core.security import (
    AuthError,
    extract_tenant_id_from_api_key,
    hash_api_key,
    verify_access_token,
)
from app.core.tenant import TenantContext
from app.db.models import APIKey, Group, Tenant, TenantStatus, User, UserGroup
from app.db.session import AsyncSessionLocal, close_db, set_tenant_context
from app.observability.metrics import (
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
    render_prometheus_metrics,
)

settings = get_settings()

PUBLIC_PATHS: frozenset[str] = frozenset(
    {
        "/health",
        "/health/live",
        "/health/ready",
        "/v1/health",
        "/v1/health/live",
        "/v1/health/ready",
        "/v1/auth/token",
        "/metrics",
        "/docs",
        "/redoc",
        "/openapi.json",
    }
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Startup actions (e.g., connection pools) can be initialized here
    yield
    # Shutdown actions: drain inline ingestion tasks before closing DB pools
    from app.ingestion.queue import ingestion_queue

    await ingestion_queue.shutdown(timeout=10.0)
    await close_db()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="Multi-tenant Enterprise RAG platform for MedInsure Labs",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

if settings.allowed_hosts_list != ["*"]:
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts_list)


@app.middleware("http")
async def tenant_auth_middleware(request: Request, call_next):
    """Authenticate protected routes using Bearer JWT or API key and attach TenantContext.

    Public routes (/health, /v1/health, /v1/auth/token) bypass authentication.
    Non-existent routes pass through to router for standard 404 handling.
    All other application routes strictly enforce authentication.
    """
    path = request.url.path.rstrip("/") or "/"
    if path in PUBLIC_PATHS:
        return await call_next(request)

    # Check if the requested route exists in application routing
    has_match = False
    for route in request.app.routes:
        match, _ = route.matches(request.scope)
        if match == Match.FULL:
            has_match = True
            break

    # If the route does not exist at all, let router handle standard 404
    if not has_match:
        return await call_next(request)

    request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    auth_header = request.headers.get("Authorization")
    api_key_header = request.headers.get("X-API-Key")

    # 1. Reject conflicting credentials
    if auth_header and api_key_header:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            headers={"X-Request-ID": request_id},
            content={
                "error": {
                    "code": "BAD_REQUEST",
                    "message": "Conflicting authentication credentials: both Authorization and X-API-Key provided.",
                    "request_id": request_id,
                }
            },
        )

    # 2. Reject missing credentials
    if not auth_header and not api_key_header:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"X-Request-ID": request_id},
            content={
                "error": {
                    "code": "UNAUTHORIZED",
                    "message": "Missing authentication credentials.",
                    "request_id": request_id,
                }
            },
        )

    # 3. Handle Bearer JWT Authentication
    if auth_header:
        if not auth_header.startswith("Bearer "):
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                headers={"X-Request-ID": request_id},
                content={
                    "error": {
                        "code": "UNAUTHORIZED",
                        "message": "Missing or invalid bearer token.",
                        "request_id": request_id,
                    }
                },
            )

        token = auth_header[7:].strip()
        try:
            claims = verify_access_token(token)
        except AuthError as err:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                headers={"X-Request-ID": request_id},
                content={
                    "error": {
                        "code": "UNAUTHORIZED",
                        "message": str(err),
                        "request_id": request_id,
                    }
                },
            )

        claim_tenant_id = uuid.UUID(claims["tenant_id"])
        claim_user_id = uuid.UUID(claims["user_id"])

        # Re-verify tenant and user directly against DB
        async with AsyncSessionLocal() as session:
            async with session.begin():
                # 1. Scope session to claimed tenant before querying tenants (strict RLS)
                await set_tenant_context(session, claim_tenant_id)
                tenant_stmt = select(Tenant).where(Tenant.id == claim_tenant_id)
                tenant = (await session.execute(tenant_stmt)).scalar_one_or_none()
                if not tenant:
                    return JSONResponse(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        headers={"X-Request-ID": request_id},
                        content={
                            "error": {
                                "code": "UNAUTHORIZED",
                                "message": "Tenant not found.",
                                "request_id": request_id,
                            }
                        },
                    )

                # 2. Check tenant status (must be active)
                if tenant.status != TenantStatus.active:
                    return JSONResponse(
                        status_code=status.HTTP_403_FORBIDDEN,
                        headers={"X-Request-ID": request_id},
                        content={
                            "error": {
                                "code": "FORBIDDEN",
                                "message": f"Tenant is {tenant.status.value}.",
                                "request_id": request_id,
                            }
                        },
                    )

                # 3. Verify user exists and belongs to this tenant (tenant context already set)
                user_stmt = select(User).where(
                    User.tenant_id == claim_tenant_id,
                    User.id == claim_user_id,
                )
                user = (await session.execute(user_stmt)).scalar_one_or_none()
                if not user:
                    return JSONResponse(
                        status_code=status.HTTP_401_UNAUTHORIZED,
                        headers={"X-Request-ID": request_id},
                        content={
                            "error": {
                                "code": "UNAUTHORIZED",
                                "message": "User not found or revoked.",
                                "request_id": request_id,
                            }
                        },
                    )

                # 5. Fetch fresh authoritative groups and map role from DB
                groups_stmt = (
                    select(Group.name)
                    .join(UserGroup, UserGroup.group_id == Group.id)
                    .where(
                        UserGroup.tenant_id == claim_tenant_id,
                        UserGroup.user_id == user.id,
                        Group.tenant_id == claim_tenant_id,
                    )
                    .order_by(Group.name)
                )
                fresh_groups = list((await session.scalars(groups_stmt)).all())

        request.state.tenant_context = TenantContext(
            tenant_id=claim_tenant_id,
            user_id=claim_user_id,
            role=user.role,
            groups=fresh_groups,
            principal_type="user",
        )
        return await call_next(request)

    # 4. Handle API Key Authentication (X-API-Key)
    raw_key = api_key_header.strip() if api_key_header else ""
    tenant_hint = extract_tenant_id_from_api_key(raw_key)
    if not tenant_hint:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"X-Request-ID": request_id},
            content={
                "error": {
                    "code": "UNAUTHORIZED",
                    "message": "Invalid API key.",
                    "request_id": request_id,
                }
            },
        )

    key_hash = hash_api_key(raw_key)

    async with AsyncSessionLocal() as session:
        async with session.begin():
            # 1. Scope session to API key's tenant before querying tenants (strict RLS)
            await set_tenant_context(session, tenant_hint)
            tenant_stmt = select(Tenant).where(Tenant.id == tenant_hint)
            tenant = (await session.execute(tenant_stmt)).scalar_one_or_none()
            if not tenant:
                return JSONResponse(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    headers={"X-Request-ID": request_id},
                    content={
                        "error": {
                            "code": "UNAUTHORIZED",
                            "message": "Invalid API key.",
                            "request_id": request_id,
                        }
                    },
                )

            if tenant.status != TenantStatus.active:
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    headers={"X-Request-ID": request_id},
                    content={
                        "error": {
                            "code": "FORBIDDEN",
                            "message": f"Tenant is {tenant.status.value}.",
                            "request_id": request_id,
                        }
                    },
                )

            # 2. Scope session to tenant to respect RLS
            await set_tenant_context(session, tenant_hint)
            stmt = select(APIKey).where(
                APIKey.tenant_id == tenant_hint,
                APIKey.key_hash == key_hash,
                APIKey.revoked_at.is_(None),
            )
            api_key_record = (await session.execute(stmt)).scalar_one_or_none()

    if not api_key_record:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"X-Request-ID": request_id},
            content={
                "error": {
                    "code": "UNAUTHORIZED",
                    "message": "Invalid API key.",
                    "request_id": request_id,
                }
            },
        )

    request.state.tenant_context = TenantContext(
        tenant_id=api_key_record.tenant_id,
        user_id=None,
        role="service",
        groups=[],
        principal_type="service",
        api_key_id=api_key_record.id,
    )
    return await call_next(request)


SAFE_REQUEST_ID_REGEX = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def sanitize_request_id(raw_id: str | None) -> str:
    """Validate and sanitize a request ID against safe allowlist [A-Za-z0-9._-].

    Rejects CR, LF, control characters, whitespace-only values, and values over 128 chars.
    Generates a secure UUIDv4 when the supplied header is missing or malformed.
    """
    if raw_id:
        trimmed = raw_id.strip()
        if SAFE_REQUEST_ID_REGEX.match(trimmed):
            return trimmed
    return str(uuid.uuid4())


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Outermost middleware: capture/generate request_id and attach to response header."""
    request_id = sanitize_request_id(request.headers.get("X-Request-ID"))
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(
    request: Request, exc: StarletteHTTPException
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or sanitize_request_id(
        request.headers.get("X-Request-ID")
    )
    return JSONResponse(
        status_code=exc.status_code,
        headers={"X-Request-ID": request_id},
        content={
            "error": {
                "code": f"HTTP_{exc.status_code}",
                "message": exc.detail,
                "request_id": request_id,
            },
            "detail": exc.detail,
        },
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or sanitize_request_id(
        request.headers.get("X-Request-ID")
    )

    # Sanitize validation errors: expose field locations and messages, but NEVER raw inputs
    messages: list[str] = []
    for err in exc.errors():
        loc_parts = [str(part) for part in err.get("loc", []) if part != "body"]
        loc_str = ".".join(loc_parts) if loc_parts else "request"
        msg = err.get("msg", "Invalid value")
        messages.append(f"{loc_str}: {msg}")

    sanitized_message = (
        "; ".join(messages) if messages else "Request validation failed."
    )

    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        headers={"X-Request-ID": request_id},
        content={
            "error": {
                "code": "VALIDATION_ERROR",
                "message": sanitized_message,
                "request_id": request_id,
            }
        },
    )


def _cors_error_headers(request: Request, request_id: str) -> dict[str, str]:
    headers = {"X-Request-ID": request_id}
    origin = request.headers.get("origin")
    if origin and origin in settings.cors_origins_list:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
        headers["Vary"] = "Origin"
    return headers


@app.exception_handler(SQLAlchemyError)
@app.exception_handler(OSError)
@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or sanitize_request_id(
        request.headers.get("X-Request-ID")
    )
    headers = _cors_error_headers(request, request_id)
    is_db_err = isinstance(exc, (SQLAlchemyError, OSError)) or type(
        exc
    ).__module__.startswith("asyncpg")
    if is_db_err:
        logging.getLogger("api.error").error(
            "Database/service unavailable (request_id=%s, error_type=%s)",
            request_id,
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers=headers,
            content={
                "error": {
                    "code": "SERVICE_UNAVAILABLE",
                    "message": "Database service is temporarily unavailable.",
                    "request_id": request_id,
                },
                "detail": "Database service is temporarily unavailable.",
            },
        )
    logging.getLogger("api.error").exception(
        "Unhandled exception (request_id=%s)", request_id
    )
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        headers=headers,
        content={
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected internal error occurred.",
                "request_id": request_id,
            },
            "detail": "An unexpected internal error occurred.",
        },
    )


# Mount health check endpoints at both /health and /v1/health
app.include_router(health_router, prefix="")
app.include_router(health_router, prefix="/v1")

# Mount auth endpoints at /v1/auth
app.include_router(auth_router, prefix="/v1/auth")

# Mount API key management endpoints at /v1/api-keys
app.include_router(api_keys_router, prefix="/v1")

# Mount document management endpoints at /v1/documents
app.include_router(documents_router, prefix="/v1")

# Mount retrieval and search endpoints at /v1/retrieval and /v1/search
app.include_router(retrieval_router, prefix="/v1")

# Mount Q&A SSE streaming endpoint at /v1/ask
app.include_router(ask_router, prefix="/v1")

# Mount tenant usage reporting endpoint at /v1/usage
app.include_router(usage_router, prefix="/v1")


@app.middleware("http")
async def observability_and_correlation_middleware(request: Request, call_next):
    """Attach X-Request-ID, record Prometheus HTTP metrics, and log request metadata."""
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    start = time.perf_counter()
    response = await call_next(request)
    duration = time.perf_counter() - start
    path = request.url.path
    HTTP_REQUESTS_TOTAL.labels(
        method=request.method, path=path, status=str(response.status_code)
    ).inc()
    HTTP_REQUEST_DURATION_SECONDS.labels(method=request.method, path=path).observe(
        duration
    )
    response.headers.setdefault("X-Request-ID", request_id)
    logging.getLogger("api.access").info(
        "http_request",
        extra={
            "request_id": request_id,
            "status_code": response.status_code,
            "duration_ms": round(duration * 1000, 2),
        },
    )
    return response


@app.get("/metrics", tags=["Observability"], include_in_schema=False)
async def prometheus_metrics():
    """Expose Prometheus metrics for scraping."""
    payload, content_type = render_prometheus_metrics()
    return Response(content=payload, media_type=content_type)


# Mount user management endpoints at /v1/users
app.include_router(users_router, prefix="/v1")

# Mount platform admin tenant management at /v1/admin/tenants
app.include_router(admin_tenants_router, prefix="/v1")


@app.get("/")
async def root():
    return {
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/v1/me", tags=["Authentication"])
async def get_current_user_context(request: Request):
    """Return the verified TenantContext for the authenticated request."""
    ctx: TenantContext = request.state.tenant_context
    return {
        "tenant_id": str(ctx.tenant_id),
        "user_id": str(ctx.user_id) if ctx.user_id else None,
        "role": ctx.role,
        "groups": ctx.groups,
        "principal_type": ctx.principal_type,
        "api_key_id": str(ctx.api_key_id) if ctx.api_key_id else None,
    }


# Register CORSMiddleware last so it wraps all HTTP middlewares and exception responses
if settings.cors_origins_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "X-API-Key",
            "X-Tenant-ID",
            "X-Request-ID",
            "Content-Type",
            "Accept",
        ],
    )
