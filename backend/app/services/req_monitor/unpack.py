"""Safe archive unpacking (zip/tar/tar.gz) with path-traversal, bomb & GBK handling."""

from __future__ import annotations

import io
import json
import re
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath

from app import config
from app.services.req_monitor.storage import sha256_bytes

DEFAULT_DOC_RULES: dict[str, list[str]] = {
    "MANIFEST": [r"清单", r"manifest", r"deliver", r"\.xlsx$", r"\.csv$"],
    "INTERFACE": [r"接口", r"api", r"interface", r"协议", r"报文"],
    "DESIGN": [r"设计", r"架构", r"design", r"方案", r"概要"],
    "REQUIREMENT": [r"需求", r"规格", r"prd", r"srs", r"requirement", r"说明书"],
}


@dataclass(frozen=True, slots=True)
class UnpackedFile:
    doc_identity: str
    filename: str
    doc_type: str
    sha256: str
    content: bytes


class ArchiveSecurityError(ValueError):
    """Raised when an uploaded/fetched archive violates size or path constraints."""


def _decode_zip_name(info: zipfile.ZipInfo) -> str:
    raw_name = info.filename
    # Bit 11 (0x800) indicates UTF-8. Without it, Windows/Chinese zip tools often write GBK bytes decoded as cp437.
    if not (info.flag_bits & 0x800):
        try:
            raw_bytes = raw_name.encode("cp437")
            return raw_bytes.decode("gbk")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return raw_name


def _sanitize_archive_relpath(raw_name: str) -> str | None:
    cleaned = raw_name.replace("\\", "/").strip()
    if not cleaned or cleaned.endswith("/"):
        return None
    if cleaned.startswith("/") or re.match(r"^[A-Za-z]:", cleaned):
        raise ArchiveSecurityError(f"Archive contains unsafe absolute path: {raw_name}")
    parts = [p for p in cleaned.split("/") if p not in {"", "."}]
    if not parts:
        return None
    if any(p == ".." for p in parts):
        raise ArchiveSecurityError(f"Archive contains path traversal: {raw_name}")
    # Ignore macOS/Windows metadata clutter
    if parts[0] == "__MACOSX" or parts[-1].startswith("._") or parts[-1] == ".DS_Store":
        return None
    return PurePosixPath(*parts).as_posix()


def parse_doc_rules(raw_json: str | None) -> dict[str, list[str]]:
    if not raw_json:
        return DEFAULT_DOC_RULES
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return DEFAULT_DOC_RULES
    if not isinstance(parsed, dict) or not parsed:
        return DEFAULT_DOC_RULES
    merged = {k: list(v) for k, v in DEFAULT_DOC_RULES.items()}
    for key, patterns in parsed.items():
        upper_key = str(key).upper()
        if isinstance(patterns, list) and patterns:
            merged[upper_key] = [str(p) for p in patterns if p]
    return merged


def classify_document(doc_identity: str, rules: dict[str, list[str]] | None = None) -> str:
    active_rules = rules or DEFAULT_DOC_RULES
    lowered = doc_identity.lower()
    filename = PurePosixPath(lowered).name
    # Check manifest extensions first
    if filename.endswith((".xlsx", ".csv")):
        return "MANIFEST"
    for doc_type in ("MANIFEST", "INTERFACE", "DESIGN", "REQUIREMENT"):
        for pat in active_rules.get(doc_type, []):
            try:
                if re.search(pat, lowered, re.IGNORECASE):
                    return doc_type
            except re.error:
                if pat.lower() in lowered:
                    return doc_type
    if filename.endswith((".docx", ".doc", ".pdf", ".md", ".txt")):
        return "REQUIREMENT"
    return "OTHER"


def unpack_archive(
    archive_bytes: bytes,
    archive_filename: str,
    *,
    doc_rules_json: str | None = None,
    max_total_bytes: int | None = None,
    max_files: int | None = None,
) -> tuple[list[UnpackedFile], list[str]]:
    """Safely extract zip/tar/tar.gz archive into memory and classify documents."""
    byte_limit = max_total_bytes or config.REQ_MONITOR_MAX_ARCHIVE_BYTES
    file_limit = max_files or config.REQ_MONITOR_MAX_ARCHIVE_FILES
    if len(archive_bytes) > byte_limit:
        raise ArchiveSecurityError(f"Archive exceeds maximum size ({byte_limit} bytes)")

    rules = parse_doc_rules(doc_rules_json)
    lowered_name = (archive_filename or "").lower()
    raw_entries: list[tuple[str, bytes]] = []
    total_size = 0

    if lowered_name.endswith(".zip") or zipfile.is_zipfile(io.BytesIO(archive_bytes)):
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                # Skip symlinks (POSIX external_attr high bits 0o120000)
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ArchiveSecurityError(f"Archive symlink forbidden: {info.filename}")
                decoded = _decode_zip_name(info)
                rel = _sanitize_archive_relpath(decoded)
                if rel is None:
                    continue
                if len(raw_entries) >= file_limit:
                    raise ArchiveSecurityError(f"Archive exceeds max file count ({file_limit})")
                if info.file_size > byte_limit:
                    raise ArchiveSecurityError(f"Member too large: {rel}")
                with zf.open(info, "r") as member_fp:
                    data = member_fp.read(byte_limit - total_size + 1)
                total_size += len(data)
                if total_size > byte_limit:
                    raise ArchiveSecurityError(f"Unpacked size exceeds {byte_limit} bytes")
                raw_entries.append((rel, data))
    elif lowered_name.endswith((".tar", ".tar.gz", ".tgz")):
        mode = "r:gz" if lowered_name.endswith((".tar.gz", ".tgz")) else "r:*"
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode=mode) as tf:
            for member in tf.getmembers():
                if member.issym() or member.islnk():
                    raise ArchiveSecurityError(f"Archive link forbidden: {member.name}")
                if not member.isfile():
                    continue
                rel = _sanitize_archive_relpath(member.name)
                if rel is None:
                    continue
                if len(raw_entries) >= file_limit:
                    raise ArchiveSecurityError(f"Archive exceeds max file count ({file_limit})")
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                data = extracted.read(byte_limit - total_size + 1)
                total_size += len(data)
                if total_size > byte_limit:
                    raise ArchiveSecurityError(f"Unpacked size exceeds {byte_limit} bytes")
                raw_entries.append((rel, data))
    else:
        raise ArchiveSecurityError("Unsupported archive format; use .zip, .tar, or .tar.gz")

    # Strip single shared top-level folder so `v1.0/doc.docx` and `v1.1/doc.docx` keep stable doc_identity.
    top_dirs = {PurePosixPath(rel).parts[0] for rel, _ in raw_entries if len(PurePosixPath(rel).parts) > 1}
    has_root_files = any(len(PurePosixPath(rel).parts) == 1 for rel, _ in raw_entries)
    strip_prefix = len(top_dirs) == 1 and not has_root_files

    files: list[UnpackedFile] = []
    logs: list[str] = []
    for rel, data in raw_entries:
        parts = PurePosixPath(rel).parts
        identity = PurePosixPath(*parts[1:]).as_posix() if strip_prefix else rel
        filename = PurePosixPath(identity).name
        doc_type = classify_document(identity, rules)
        files.append(
            UnpackedFile(
                doc_identity=identity,
                filename=filename,
                doc_type=doc_type,
                sha256=sha256_bytes(data),
                content=data,
            )
        )
    logs.append(f"Unpacked {len(files)} files from {archive_filename} ({total_size} bytes)")
    return files, logs
