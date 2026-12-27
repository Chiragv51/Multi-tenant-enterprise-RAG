"""app/api/v1/documents.py — Document management and ingestion routes (T6–T10).

Routes:
- GET /v1/documents: List accessible documents within current tenant.
- POST /v1/documents/upload: Upload document and trigger asynchronous ingestion pipeline (T6, T9).
- GET /v1/documents/jobs/{job_id}: Retrieve ingestion job processing status (T6, T9).
- GET /v1/documents/{document_id}: Retrieve document metadata by ID within current tenant.
- POST /v1/documents/{document_id}/update: Upload new version of document (T10).
- PUT /v1/documents/{document_id}: Alias for document update (T10).
- DELETE /v1/documents/{document_id}: Delete document, associated chunks, jobs, and storage files (T10).
"""

from __future__ import annotations

import hashlib
import logging
import os
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_authenticated_user, require_tenant_admin
from app.core.tenant import TenantContext
from app.db.models import (
    Chunk,
    Document,
    DocumentACL,
    DocumentStatus,
    Group,
    IngestionJob,
    JobStatus,
    PrincipalType,
    User,
    UserGroup,
)
from app.db.session import get_current_tenant_db
from app.ingestion.queue import ingestion_queue
from app.ingestion.storage import storage_service
from app.retrieval.cache import query_cache
from app.schemas.acl import AclSpec, build_acl_rows

logger = logging.getLogger("api.documents")

router = APIRouter(prefix="/documents", tags=["Documents"])

MAX_FILE_SIZE = 20 * 1024 * 1024  # 20 MB
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".md", ".markdown", ".html", ".htm"}


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    title: str
    status: str
    version: int = 1
    file_size: int | None = None
    mime_type: str | None = None
    created_at: datetime
    updated_at: datetime | None = None

    # T11c metadata fields
    acl_type: str = "tenant_wide"
    acl_visibility: str = "tenant_wide"
    user_count: int = 0
    group_count: int = 0
    acl_user_count: int = 0
    acl_group_count: int = 0
    needs_attention: bool = False
    document_id: uuid.UUID | None = None
    message: str | None = None


class DocumentUploadResponse(BaseModel):
    document_id: uuid.UUID
    job_id: uuid.UUID | None = None
    title: str
    version: int
    status: str
    message: str


class JobStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    status: str
    progress: int
    attempts: int
    error: str | None = None
    created_at: datetime
    updated_at: datetime


audit_logger = logging.getLogger("audit.acl")


def _log_acl_audit_event(
    ctx_tenant_id: uuid.UUID,
    document_id: uuid.UUID,
    actor_id: uuid.UUID,
    action: str,
) -> None:
    """Record structured ACL change event containing only identifiers."""
    event = {
        "tenant_id": str(ctx_tenant_id),
        "document_id": str(document_id),
        "actor_id": str(actor_id),
        "action": action,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    audit_logger.info("ACL audit event: %s", event, extra=event)


def _build_document_response(
    doc: Document,
    acls: list[DocumentACL],
    message: str | None = None,
) -> DocumentResponse:
    """Construct DocumentResponse with ACL visibility metadata and counts."""
    is_tenant_wide = any(a.principal_type == PrincipalType.tenant for a in acls)
    if is_tenant_wide:
        acl_type = "tenant_wide"
        user_count = 0
        group_count = 0
        needs_attention = False
    elif acls:
        acl_type = "restricted"
        user_count = len(
            {
                a.user_id
                for a in acls
                if a.principal_type == PrincipalType.user and a.user_id is not None
            }
        )
        group_count = len(
            {
                a.group_id
                for a in acls
                if a.principal_type == PrincipalType.group and a.group_id is not None
            }
        )
        needs_attention = user_count == 0 and group_count == 0
    else:
        # All user/group ACL entries were deleted (e.g. cascade) or empty
        acl_type = "restricted"
        user_count = 0
        group_count = 0
        needs_attention = True

    return DocumentResponse(
        id=doc.id,
        document_id=doc.id,
        tenant_id=doc.tenant_id,
        title=doc.title,
        status=doc.status.value if hasattr(doc.status, "value") else str(doc.status),
        version=doc.version,
        file_size=doc.file_size,
        mime_type=doc.mime_type,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
        acl_type=acl_type,
        acl_visibility=acl_type,
        user_count=user_count,
        group_count=group_count,
        acl_user_count=user_count,
        acl_group_count=group_count,
        needs_attention=needs_attention,
        message=message,
    )


def _validate_file_upload(filename: str, content: bytes) -> str:
    """Validate file extension and size, returning lowercase extension."""
    if not filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file must have a valid filename.",
        )

    _, ext = os.path.splitext(filename)
    ext_lower = ext.lower()
    if ext_lower not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unsupported file format '{ext}'. Allowed formats: "
                f"{', '.join(sorted(ALLOWED_EXTENSIONS))}."
            ),
        )

    if len(content) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty (0 bytes).",
        )

    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File size exceeds maximum allowed limit ({MAX_FILE_SIZE // (1024 * 1024)}MB).",
        )

    return ext_lower


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> list[DocumentResponse]:
    """List documents for the current tenant."""
    stmt = (
        select(Document)
        .where(
            Document.tenant_id == ctx.tenant_id,
            Document.status != DocumentStatus.deleted,
        )
        .order_by(Document.created_at)
    )
    result = await session.execute(stmt)
    docs = result.scalars().all()
    if not docs:
        return []

    doc_ids = [d.id for d in docs]
    acl_stmt = select(DocumentACL).where(
        DocumentACL.tenant_id == ctx.tenant_id,
        DocumentACL.document_id.in_(doc_ids),
    )
    all_acls = (await session.execute(acl_stmt)).scalars().all()
    acl_map: dict[uuid.UUID, list[DocumentACL]] = {d.id: [] for d in docs}
    for a in all_acls:
        acl_map[a.document_id].append(a)

    return [_build_document_response(d, acl_map.get(d.id, [])) for d in docs]


def _parse_and_validate_acl(acl_str: str) -> AclSpec:
    """Parse JSON string into AclSpec and validate."""
    if not acl_str or not acl_str.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="ACL specification must be provided.",
        )
    try:
        return AclSpec.model_validate_json(acl_str)
    except Exception as err:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid ACL specification: {err}",
        ) from err


async def _validate_principals_exist(
    acl_spec: AclSpec,
    tenant_id: uuid.UUID,
    session: AsyncSession,
) -> None:
    """Ensure all specified user and group principals exist within the active tenant."""
    if acl_spec.tenant_wide:
        return

    if acl_spec.user_ids:
        user_stmt = select(User.id).where(
            User.tenant_id == tenant_id,
            User.id.in_(acl_spec.user_ids),
        )
        found_users = set((await session.execute(user_stmt)).scalars().all())
        if found_users != set(acl_spec.user_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid ACL specification: one or more principals do not exist.",
            )

    if acl_spec.group_ids:
        group_stmt = select(Group.id).where(
            Group.tenant_id == tenant_id,
            Group.id.in_(acl_spec.group_ids),
        )
        found_groups = set((await session.execute(group_stmt)).scalars().all())
        if found_groups != set(acl_spec.group_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid ACL specification: one or more principals do not exist.",
            )


async def _handle_document_ingestion_upload(
    file: UploadFile,
    acl_spec: AclSpec,
    title: str | None,
    ctx: TenantContext,
    session: AsyncSession,
    response: Response,
) -> DocumentUploadResponse:
    """Execute upload, storage, atomic ACL attachment, and background job queueing."""
    filename = file.filename or "uploaded_document"
    content = await file.read()
    _validate_file_upload(filename, content)

    source_hash = hashlib.sha256(content).hexdigest()

    # T9 Duplicate detection per tenant
    dup_stmt = select(Document).where(
        Document.tenant_id == ctx.tenant_id,
        Document.source_hash == source_hash,
        Document.status != DocumentStatus.deleted,
    )
    existing_doc = (await session.execute(dup_stmt)).scalar_one_or_none()
    if existing_doc:
        response.status_code = status.HTTP_200_OK
        return DocumentUploadResponse(
            document_id=existing_doc.id,
            job_id=None,
            title=existing_doc.title,
            version=existing_doc.version,
            status=existing_doc.status.value,
            message="Duplicate document detected. Content has already been ingested.",
        )

    # Create new document record
    doc_id = uuid.uuid4()
    job_id = uuid.uuid4()
    doc_title = title.strip() if title and title.strip() else filename

    # Upload raw bytes to tenant-scoped object storage
    try:
        storage_path = storage_service.upload_file(
            tenant_id=ctx.tenant_id,
            document_id=doc_id,
            version=1,
            filename=filename,
            content=content,
            content_type=file.content_type or "application/octet-stream",
        )
    except Exception as err:
        logger.error(
            "Failed to upload file to storage for document %s: %s", doc_id, err
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to store uploaded document file.",
        ) from err

    new_doc = Document(
        id=doc_id,
        tenant_id=ctx.tenant_id,
        title=doc_title,
        source_hash=source_hash,
        version=1,
        status=DocumentStatus.pending,
        file_size=len(content),
        mime_type=file.content_type or "application/octet-stream",
        storage_path=storage_path,
    )
    session.add(new_doc)

    # Build and insert all ACL rows atomically in the same transaction
    acl_rows = build_acl_rows(acl_spec, tenant_id=ctx.tenant_id, document_id=doc_id)
    if not acl_rows:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid ACL specification: no valid access entries generated.",
        )
    session.add_all(acl_rows)

    # Create initial ingestion job
    job = IngestionJob(
        id=job_id,
        tenant_id=ctx.tenant_id,
        document_id=doc_id,
        status=JobStatus.pending,
        progress=0,
        attempts=0,
    )
    session.add(job)
    await session.flush()
    await query_cache.invalidate_tenant(ctx.tenant_id)

    # Enqueue background ingestion task with safe failure handling
    try:
        ingestion_queue.enqueue_job(
            job_id=job_id,
            tenant_id=ctx.tenant_id,
            document_id=doc_id,
        )
    except Exception as err:
        logger.error("Failed to enqueue ingestion task for job %s: %s", job_id, err)
        job.status = JobStatus.failed
        job.error = f"Failed to enqueue ingestion task: {err}"
        new_doc.status = DocumentStatus.failed
        await session.flush()

    response.status_code = status.HTTP_202_ACCEPTED
    return DocumentUploadResponse(
        document_id=doc_id,
        job_id=job_id,
        title=doc_title,
        version=1,
        status=new_doc.status.value,
        message="Document uploaded and ingestion job queued.",
    )


@router.post(
    "",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_document(
    response: Response,
    file: UploadFile = File(...),
    acl: str = Form(...),
    title: str | None = Form(None),
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentUploadResponse:
    """Upload document and attach ACL specification atomically (T11b)."""
    acl_spec = _parse_and_validate_acl(acl)
    await _validate_principals_exist(acl_spec, ctx.tenant_id, session)

    return await _handle_document_ingestion_upload(
        file=file,
        acl_spec=acl_spec,
        title=title,
        ctx=ctx,
        session=session,
        response=response,
    )


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def upload_document(
    response: Response,
    file: UploadFile = File(...),
    acl: str | None = Form(None),
    title: str | None = Form(None),
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentUploadResponse:
    """Upload document with optional ACL specification (T6 compatibility)."""
    if acl is not None:
        acl_spec = _parse_and_validate_acl(acl)
        await _validate_principals_exist(acl_spec, ctx.tenant_id, session)
    else:
        acl_spec = AclSpec(tenant_wide=True)

    return await _handle_document_ingestion_upload(
        file=file,
        acl_spec=acl_spec,
        title=title,
        ctx=ctx,
        session=session,
        response=response,
    )


@router.get("/jobs/{job_id}", response_model=JobStatusResponse)
async def get_job_status(
    job_id: uuid.UUID,
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> JobStatusResponse:
    """Retrieve ingestion job status by ID strictly within current tenant."""
    stmt = select(IngestionJob).where(
        IngestionJob.tenant_id == ctx.tenant_id,
        IngestionJob.id == job_id,
    )
    result = await session.execute(stmt)
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found.",
        )
    return JobStatusResponse.model_validate(job)


@router.post(
    "/{document_id}/update",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
@router.put(
    "/{document_id}",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def update_document(
    document_id: uuid.UUID,
    file: UploadFile = File(...),
    acl: str | None = Form(None),
    title: str | None = Form(None),
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentUploadResponse:
    """Upload new version of document, replacing previous version (T10 & T11c)."""
    # Fetch existing document with row lock to serialize concurrent updates
    doc_stmt = (
        select(Document)
        .where(
            Document.tenant_id == ctx.tenant_id,
            Document.id == document_id,
            Document.status != DocumentStatus.deleted,
        )
        .with_for_update()
    )
    doc = (await session.execute(doc_stmt)).scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    # ACL update logic (T11c)
    if acl is not None and acl.strip():
        if ctx.role not in ("tenant_admin", "platform_admin"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only tenant administrators can update document ACLs.",
            )
        acl_spec = _parse_and_validate_acl(acl)
        await _validate_principals_exist(acl_spec, ctx.tenant_id, session)

        # Atomically replace ACL rows
        await session.execute(
            delete(DocumentACL).where(
                DocumentACL.tenant_id == ctx.tenant_id,
                DocumentACL.document_id == doc.id,
            )
        )
        new_acl_rows = build_acl_rows(
            acl_spec, tenant_id=ctx.tenant_id, document_id=doc.id
        )
        session.add_all(new_acl_rows)
        _log_acl_audit_event(
            ctx_tenant_id=ctx.tenant_id,
            document_id=doc.id,
            actor_id=ctx.user_id,
            action="document.version_update_with_acl",
        )

    filename = file.filename or doc.title
    content = await file.read()
    _validate_file_upload(filename, content)

    source_hash = hashlib.sha256(content).hexdigest()
    new_version = doc.version + 1

    # Upload new version to storage
    storage_path = storage_service.upload_file(
        tenant_id=ctx.tenant_id,
        document_id=doc.id,
        version=new_version,
        filename=filename,
        content=content,
        content_type=file.content_type or "application/octet-stream",
    )

    doc.version = new_version
    doc.source_hash = source_hash
    doc.file_size = len(content)
    doc.mime_type = file.content_type or "application/octet-stream"
    doc.storage_path = storage_path
    if title and title.strip():
        doc.title = title.strip()
    doc.status = DocumentStatus.pending
    doc.updated_at = datetime.now(UTC)

    job_id = uuid.uuid4()
    job = IngestionJob(
        id=job_id,
        tenant_id=ctx.tenant_id,
        document_id=doc.id,
        status=JobStatus.pending,
        progress=0,
        attempts=0,
    )
    session.add(job)
    await session.flush()
    await query_cache.invalidate_tenant(ctx.tenant_id)

    # Enqueue background ingestion
    ingestion_queue.enqueue_job(
        job_id=job_id,
        tenant_id=ctx.tenant_id,
        document_id=doc.id,
    )

    return DocumentUploadResponse(
        document_id=doc.id,
        job_id=job_id,
        title=doc.title,
        version=new_version,
        status=JobStatus.pending.value,
        message=f"Document version {new_version} uploaded and ingestion job queued.",
    )


@router.put(
    "/{document_id}/acl",
    response_model=DocumentResponse,
    status_code=status.HTTP_200_OK,
)
async def update_document_acl(
    document_id: uuid.UUID,
    acl_spec: AclSpec,
    ctx: TenantContext = Depends(require_tenant_admin),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> DocumentResponse:
    """Update document ACL specification atomically without re-indexing (T11c)."""
    # Parent document row locking to serialize concurrent ACL updates
    doc_stmt = (
        select(Document)
        .where(
            Document.tenant_id == ctx.tenant_id,
            Document.id == document_id,
        )
        .with_for_update()
    )
    doc = (await session.execute(doc_stmt)).scalar_one_or_none()
    if not doc or doc.status == DocumentStatus.deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    # Pending or failed documents reject ACL updates with 409 Conflict
    if doc.status in (DocumentStatus.pending, DocumentStatus.failed):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot update ACL for document in '{doc.status.value}' state. Document must be 'indexed'.",
        )

    # Validate principal existence and ownership in active tenant
    await _validate_principals_exist(acl_spec, ctx.tenant_id, session)

    # Atomically replace ACL rows
    await session.execute(
        delete(DocumentACL).where(
            DocumentACL.tenant_id == ctx.tenant_id,
            DocumentACL.document_id == doc.id,
        )
    )
    new_acl_rows = build_acl_rows(acl_spec, tenant_id=ctx.tenant_id, document_id=doc.id)
    session.add_all(new_acl_rows)
    await session.flush()

    # Record structured audit logging (identifiers only)
    _log_acl_audit_event(
        ctx_tenant_id=ctx.tenant_id,
        document_id=doc.id,
        actor_id=ctx.user_id,
        action="document.acl.update",
    )
    await query_cache.invalidate_tenant(ctx.tenant_id)

    return _build_document_response(
        doc,
        new_acl_rows,
        message="Document ACL updated successfully.",
    )


@router.delete("/{document_id}", status_code=status.HTTP_200_OK)
async def delete_document(
    document_id: uuid.UUID,
    ctx: TenantContext = Depends(require_authenticated_user),
    session: AsyncSession = Depends(get_current_tenant_db),
) -> dict[str, Any]:
    """Delete document, purging associated chunks, vectors, jobs, and storage files (T10)."""
    if ctx.role not in ("tenant_admin", "platform_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant administrators can delete documents.",
        )

    doc_stmt = select(Document).where(
        Document.tenant_id == ctx.tenant_id,
        Document.id == document_id,
    )
    doc = (await session.execute(doc_stmt)).scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    # 1. Purge all chunks and vectors for this document
    await session.execute(
        delete(Chunk).where(
            Chunk.tenant_id == ctx.tenant_id,
            Chunk.document_id == document_id,
        )
    )

    # 2. Delete ingestion jobs
    await session.execute(
        delete(IngestionJob).where(
            IngestionJob.tenant_id == ctx.tenant_id,
            IngestionJob.document_id == document_id,
        )
    )

    # 3. Delete document ACLs
    await session.execute(
        delete(DocumentACL).where(
            DocumentACL.tenant_id == ctx.tenant_id,
            DocumentACL.document_id == document_id,
        )
    )

    # 4. Remove all files from object storage under tenant prefix
    storage_service.delete_document_files(
        tenant_id=ctx.tenant_id, document_id=document_id
    )

    # 5. Delete document record
    await session.delete(doc)
    await query_cache.invalidate_tenant(ctx.tenant_id)

    return {
        "detail": "Document, chunks, vectors, and storage files deleted successfully.",
        "document_id": str(document_id),
    }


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
        Document.status != DocumentStatus.deleted,
    )
    result = await session.execute(stmt)
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found.",
        )

    # Fetch document ACLs
    acl_stmt = select(DocumentACL).where(
        DocumentACL.tenant_id == ctx.tenant_id,
        DocumentACL.document_id == document_id,
    )
    acls = (await session.execute(acl_stmt)).scalars().all()

    # Enforce ADR-03 Document ACL visibility for non-admin users
    if ctx.role not in ("tenant_admin", "platform_admin"):
        user_groups_subq = select(UserGroup.group_id).where(
            UserGroup.tenant_id == ctx.tenant_id,
            UserGroup.user_id == ctx.user_id,
        )
        user_group_ids = set((await session.execute(user_groups_subq)).scalars().all())

        has_access = any(
            a.principal_type == PrincipalType.tenant
            or (a.principal_type == PrincipalType.user and a.user_id == ctx.user_id)
            or (
                a.principal_type == PrincipalType.group and a.group_id in user_group_ids
            )
            for a in acls
        )
        if not has_access:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Document not found.",
            )

    return _build_document_response(doc, acls)
