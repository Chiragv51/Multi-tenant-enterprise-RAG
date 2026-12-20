"""tests/ingestion/test_storage_isolation.py — Object storage tenant isolation tests (T6, T10).

Verifies:
- Object storage keys follow `{tenant_id}/{document_id}/v{version}/{filename}` pattern.
- Tenant boundary enforcement: Cross-tenant download and delete attempts raise PermissionError.
- Correct tenant download succeeds and returns exact file bytes.
- Document file purge deletes all versioned files for the target document only.
"""

from __future__ import annotations

import uuid

import pytest

from app.ingestion.storage import StorageService


def test_storage_key_pattern():
    t_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    key = StorageService.build_object_key(
        tenant_id=t_id,
        document_id=doc_id,
        version=1,
        filename="report.pdf",
    )
    assert key == f"{t_id}/{doc_id}/v1/report.pdf"


def test_storage_cross_tenant_isolation():
    service = StorageService()
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    doc_id = uuid.uuid4()

    content = b"Confidential financial statement for Tenant A."
    key = service.upload_file(
        tenant_id=tenant_a,
        document_id=doc_id,
        version=1,
        filename="statement.pdf",
        content=content,
    )

    # 1. Tenant A can read own file
    data = service.download_file(key, expected_tenant_id=tenant_a)
    assert data == content

    # 2. Tenant B attempting to read Tenant A's object key must fail with PermissionError
    with pytest.raises(PermissionError) as exc_info:
        service.download_file(key, expected_tenant_id=tenant_b)
    assert "Access denied" in str(exc_info.value)

    # 3. Tenant B attempting to delete Tenant A's object key must fail with PermissionError
    with pytest.raises(PermissionError) as exc_info:
        service.delete_file(key, expected_tenant_id=tenant_b)
    assert "Access denied" in str(exc_info.value)

    # 4. Tenant A can delete own file
    deleted = service.delete_file(key, expected_tenant_id=tenant_a)
    assert deleted is True

    # 5. File is no longer found
    with pytest.raises(FileNotFoundError):
        service.download_file(key, expected_tenant_id=tenant_a)


def test_storage_delete_document_files_multi_version():
    service = StorageService()
    tenant_id = uuid.uuid4()
    doc1_id = uuid.uuid4()
    doc2_id = uuid.uuid4()

    # Upload multiple versions for doc1
    k1_v1 = service.upload_file(
        tenant_id, doc1_id, version=1, filename="file.txt", content=b"v1"
    )
    k1_v2 = service.upload_file(
        tenant_id, doc1_id, version=2, filename="file.txt", content=b"v2"
    )

    # Upload doc2
    k2_v1 = service.upload_file(
        tenant_id, doc2_id, version=1, filename="other.txt", content=b"other"
    )

    # Purge all files for doc1
    purged_count = service.delete_document_files(
        tenant_id=tenant_id, document_id=doc1_id
    )
    assert purged_count >= 2

    # Verify doc1 files are deleted
    with pytest.raises(FileNotFoundError):
        service.download_file(k1_v1, expected_tenant_id=tenant_id)
    with pytest.raises(FileNotFoundError):
        service.download_file(k1_v2, expected_tenant_id=tenant_id)

    # Verify doc2 file remains intact
    assert service.download_file(k2_v1, expected_tenant_id=tenant_id) == b"other"
