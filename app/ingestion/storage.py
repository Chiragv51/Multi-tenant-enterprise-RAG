"""app/ingestion/storage.py — Tenant-Scoped MinIO Object Storage Service (T6).

Enforces strict tenant isolation in object storage:
- All objects are stored with a tenant prefix: `{tenant_id}/{document_id}/v{version}/{filename}`.
- Validates that paths belong to the calling tenant before read/delete.
- Handles MinIO connection with graceful fallback for offline/test environments.
"""

from __future__ import annotations

import io
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger("ingestion.storage")
settings = get_settings()


class _BotoObjectRef:
    def __init__(self, object_name: str) -> None:
        self.object_name = object_name


class _BotoResponseStream:
    def __init__(self, body: Any) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body.read()

    def close(self) -> None:
        self._body.close()

    def release_conn(self) -> None:
        return None


class _BotoS3Adapter:
    """Minimal MinIO-compatible adapter over boto3 for S3 endpoints with path prefixes (e.g. Supabase S3)."""

    def __init__(
        self,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        region: str,
        timeout_seconds: float,
    ) -> None:
        import boto3
        from botocore.config import Config

        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=Config(
                s3={"addressing_style": "path"},
                connect_timeout=timeout_seconds,
                read_timeout=timeout_seconds,
                retries={"max_attempts": 2},
            ),
        )

    def bucket_exists(self, bucket: str) -> bool:
        try:
            self._s3.head_bucket(Bucket=bucket)
            return True
        except Exception:
            return False

    def make_bucket(self, bucket: str) -> None:
        self._s3.create_bucket(Bucket=bucket)

    def put_object(
        self,
        bucket_name: str,
        object_name: str,
        data: io.BytesIO,
        length: int,
        content_type: str,
    ) -> None:
        self._s3.put_object(
            Bucket=bucket_name,
            Key=object_name,
            Body=data.read(length),
            ContentType=content_type,
        )

    def get_object(self, bucket_name: str, object_name: str) -> _BotoResponseStream:
        resp = self._s3.get_object(Bucket=bucket_name, Key=object_name)
        return _BotoResponseStream(resp["Body"])

    def remove_object(self, bucket_name: str, object_name: str) -> None:
        self._s3.delete_object(Bucket=bucket_name, Key=object_name)

    def list_objects(
        self, bucket_name: str, prefix: str = "", recursive: bool = True
    ) -> list[_BotoObjectRef]:
        resp = self._s3.list_objects_v2(Bucket=bucket_name, Prefix=prefix)
        return [_BotoObjectRef(item["Key"]) for item in resp.get("Contents", [])]


class StorageService:
    """Tenant-scoped object storage service wrapping MinIO or S3-compatible storage."""

    def __init__(self, minio_client: Any | None = None) -> None:
        self.bucket = settings.MINIO_BUCKET_DOCUMENTS
        self._minio_client = minio_client
        self._memory_store: dict[str, bytes] = {}
        self._disk_cache_dir = Path(tempfile.gettempdir()) / "rag_storage"
        self._disk_cache_dir.mkdir(parents=True, exist_ok=True)
        self._bucket_checked = False

    def _get_client(self) -> Any | None:
        if self._minio_client is not None:
            return self._minio_client
        try:
            if settings.S3_ENDPOINT_URL:
                client = _BotoS3Adapter(
                    endpoint_url=settings.S3_ENDPOINT_URL,
                    access_key=settings.S3_ACCESS_KEY_ID or settings.MINIO_ROOT_USER,
                    secret_key=settings.S3_SECRET_ACCESS_KEY
                    or settings.MINIO_ROOT_PASSWORD,
                    region=settings.S3_REGION,
                    timeout_seconds=max(5.0, settings.MINIO_TIMEOUT_SECONDS),
                )
                self._minio_client = client
                return client

            import urllib3
            from minio import Minio

            http_client = urllib3.PoolManager(
                timeout=urllib3.Timeout(
                    connect=min(2.0, settings.MINIO_TIMEOUT_SECONDS),
                    read=settings.MINIO_TIMEOUT_SECONDS,
                ),
                retries=urllib3.Retry(total=1, connect=1, read=1),
            )
            client = Minio(
                endpoint=settings.MINIO_ENDPOINT,
                access_key=settings.MINIO_ROOT_USER,
                secret_key=settings.MINIO_ROOT_PASSWORD,
                secure=settings.MINIO_SECURE,
                http_client=http_client,
            )
            self._minio_client = client
            return client
        except Exception as err:
            logger.warning("Could not initialize object storage client: %s", err)
            return None

    def _ensure_bucket(self, client: Any) -> None:
        if self._bucket_checked:
            return
        try:
            if not client.bucket_exists(self.bucket):
                client.make_bucket(self.bucket)
            self._bucket_checked = True
        except Exception as err:
            logger.warning(
                "Failed to verify/create MinIO bucket %s: %s", self.bucket, err
            )
            self._minio_client = None
            raise

    @staticmethod
    def build_object_key(
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version: int,
        filename: str,
    ) -> str:
        """Construct deterministic, tenant-isolated object storage key."""
        safe_name = filename.replace("/", "_").replace("\\", "_")
        return f"{tenant_id}/{document_id}/v{version}/{safe_name}"

    def upload_file(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
        version: int,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Upload raw file content to MinIO with tenant-scoped prefix."""
        object_key = self.build_object_key(tenant_id, document_id, version, filename)
        client = self._get_client()

        if client is not None:
            try:
                self._ensure_bucket(client)
                client.put_object(
                    bucket_name=self.bucket,
                    object_name=object_key,
                    data=io.BytesIO(content),
                    length=len(content),
                    content_type=content_type,
                )
                logger.info("Uploaded %s (%d bytes) to MinIO", object_key, len(content))
                # Keep memory store synchronized for fast test retrieval
                self._memory_store[object_key] = content
                try:
                    cache_file = self._disk_cache_dir / object_key
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    cache_file.write_bytes(content)
                except Exception as disk_err:
                    logger.debug(
                        "Disk cache write failed for %s: %s", object_key, disk_err
                    )
                return object_key
            except Exception as err:
                logger.warning(
                    "MinIO put_object failed for %s (%s). Falling back to memory storage.",
                    object_key,
                    err,
                )
                self._minio_client = None

        # Fallback in-memory and disk storage for test/offline environments
        self._memory_store[object_key] = content
        try:
            cache_file = self._disk_cache_dir / object_key
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(content)
        except Exception as disk_err:
            logger.debug("Disk cache write failed for %s: %s", object_key, disk_err)
        return object_key

    def download_file(
        self,
        object_key: str,
        expected_tenant_id: uuid.UUID | None = None,
    ) -> bytes:
        """Download raw file content from MinIO with tenant path guard."""
        if expected_tenant_id is not None:
            expected_prefix = f"{expected_tenant_id}/"
            if not object_key.startswith(expected_prefix):
                raise PermissionError(
                    f"Access denied: Object key '{object_key}' does not belong to tenant '{expected_tenant_id}'."
                )

        if object_key in self._memory_store:
            return self._memory_store[object_key]

        client = self._get_client()
        if client is not None:
            try:
                response = client.get_object(self.bucket, object_key)
                try:
                    data = response.read()
                    self._memory_store[object_key] = data
                    return data
                finally:
                    response.close()
                    response.release_conn()
            except Exception as err:
                logger.debug("Failed to download %s from MinIO: %s", object_key, err)

        disk_file = self._disk_cache_dir / object_key
        if disk_file.is_file():
            content = disk_file.read_bytes()
            self._memory_store[object_key] = content
            return content

        raise FileNotFoundError(
            f"Object {object_key} not found in memory, MinIO, or disk storage."
        )

    def delete_file(
        self,
        object_key: str,
        expected_tenant_id: uuid.UUID | None = None,
    ) -> bool:
        """Delete an object from storage with tenant path guard."""
        if expected_tenant_id is not None:
            expected_prefix = f"{expected_tenant_id}/"
            if not object_key.startswith(expected_prefix):
                raise PermissionError(
                    f"Access denied: Object key '{object_key}' does not belong to tenant '{expected_tenant_id}'."
                )

        self._memory_store.pop(object_key, None)
        disk_file = self._disk_cache_dir / object_key
        if disk_file.is_file():
            disk_file.unlink(missing_ok=True)

        client = self._get_client()
        if client is not None:
            try:
                client.remove_object(self.bucket, object_key)
                return True
            except Exception as err:
                logger.warning("MinIO remove_object failed for %s: %s", object_key, err)
        return True

    def delete_document_files(
        self,
        tenant_id: uuid.UUID,
        document_id: uuid.UUID,
    ) -> int:
        """Purge all versioned files for a document under the tenant prefix."""
        prefix = f"{tenant_id}/{document_id}/"
        deleted_count = 0

        # Remove from memory store
        keys_to_remove = [k for k in self._memory_store if k.startswith(prefix)]
        for k in keys_to_remove:
            self._memory_store.pop(k, None)
            deleted_count += 1

        import shutil

        doc_dir = self._disk_cache_dir / str(tenant_id) / str(document_id)
        if doc_dir.is_dir():
            shutil.rmtree(doc_dir, ignore_errors=True)

        client = self._get_client()
        if client is not None:
            try:
                objects = list(
                    client.list_objects(self.bucket, prefix=prefix, recursive=True)
                )
                for obj in objects:
                    client.remove_object(self.bucket, obj.object_name)
                    deleted_count += 1
            except Exception as err:
                logger.warning(
                    "Failed listing/removing MinIO objects with prefix %s: %s",
                    prefix,
                    err,
                )

        return deleted_count


# Global singleton instance
storage_service = StorageService()
