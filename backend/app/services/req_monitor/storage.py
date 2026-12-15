"""Pluggable blob storage abstraction (LocalDiskStorage + S3 adapter skeleton)."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Protocol, runtime_checkable

from app import config


@runtime_checkable
class BlobStorage(Protocol):
    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        ...

    def get_bytes(self, key: str) -> bytes:
        ...

    def exists(self, key: str) -> bool:
        ...

    def delete(self, key: str) -> None:
        ...


def _safe_rel_key(key: str) -> Path:
    normalized = key.replace("\\", "/").strip("/")
    if not normalized:
        raise ValueError("Empty storage key")
    parts = [part for part in normalized.split("/") if part]
    if any(part in {".", ".."} for part in parts):
        raise ValueError(f"Unsafe storage key: {key}")
    return Path(*parts)


def make_version_key(project_id: int, version: str, category: str, filename: str) -> str:
    safe_ver = re.sub(r"[^A-Za-z0-9._-]+", "_", version.strip()) or "v0"
    safe_cat = re.sub(r"[^A-Za-z0-9_-]+", "_", category.strip()) or "misc"
    rel = filename.replace("\\", "/").lstrip("/")
    rel_parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", p) for p in rel.split("/") if p and p not in {".", ".."}]
    if not rel_parts:
        rel_parts = ["file.bin"]
    return "/".join(["projects", str(project_id), safe_ver, safe_cat, *rel_parts])


def make_asset_key(project_id: int, sha256_hex: str, ext: str = ".png") -> str:
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    return f"projects/{project_id}/assets/{sha256_hex}{clean_ext}"


class LocalDiskStorage:
    """Filesystem blob storage jailed under ``DATA_DIR/req_monitor``."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = (root or config.REQ_MONITOR_DIR).resolve()

    def _resolve(self, key: str) -> Path:
        target = (self.root / _safe_rel_key(key)).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"Storage key escapes root: {key}") from exc
        return target

    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        target = self._resolve(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return key

    def get_bytes(self, key: str) -> bytes:
        target = self._resolve(key)
        if not target.is_file():
            raise FileNotFoundError(f"Blob not found: {key}")
        return target.read_bytes()

    def exists(self, key: str) -> bool:
        return self._resolve(key).is_file()

    def delete(self, key: str) -> None:
        target = self._resolve(key)
        if target.is_file():
            target.unlink()


class S3BlobStorage:
    """Production S3 adapter skeleton (uses boto3 when configured)."""

    def __init__(self, bucket: str, prefix: str = "req-monitor") -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("boto3 is required when REQ_MONITOR_STORAGE=s3") from exc
        self._client = boto3.client("s3")

    def _full_key(self, key: str) -> str:
        rel = _safe_rel_key(key).as_posix()
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def put_bytes(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> str:
        self._client.put_object(
            Bucket=self.bucket,
            Key=self._full_key(key),
            Body=data,
            ContentType=content_type,
            ServerSideEncryption="AES256",
        )
        return key

    def get_bytes(self, key: str) -> bytes:
        resp = self._client.get_object(Bucket=self.bucket, Key=self._full_key(key))
        return bytes(resp["Body"].read())

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self.bucket, Key=self._full_key(key))
            return True
        except Exception:  # noqa: BLE001
            return False

    def delete(self, key: str) -> None:
        self._client.delete_object(Bucket=self.bucket, Key=self._full_key(key))


def get_blob_storage() -> BlobStorage:
    mode = (config.REQ_MONITOR_STORAGE or "local").lower()
    if mode == "s3":
        import os

        bucket = os.getenv("REQ_MONITOR_S3_BUCKET", "").strip()
        if bucket:
            return S3BlobStorage(bucket=bucket)
    return LocalDiskStorage()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
