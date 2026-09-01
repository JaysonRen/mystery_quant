"""Manifest and checksum primitives for database backup artifacts."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Collection, Mapping
from datetime import datetime
from pathlib import Path
from typing import cast

from mystery_quant.data.exceptions import DataError


class BackupError(DataError):
    """A backup artifact is missing, malformed, or cannot be verified."""


MANIFEST_NAME = "manifest.json"
DATABASE_NAME = "database.duckdb"
MANIFEST_VERSION = 1
CHECKSUM_CHUNK_SIZE = 1024 * 1024


def build_manifest(
    kind: str,
    created_at: datetime,
    checksum: str,
    size: int,
) -> dict[str, object]:
    """Build a path-free manifest for one database snapshot."""
    return {
        "format_version": MANIFEST_VERSION,
        "kind": kind,
        "created_at": created_at.isoformat(),
        "database_file": DATABASE_NAME,
        "size_bytes": size,
        "sha256": checksum,
    }


def write_manifest(path: Path, manifest: Mapping[str, object]) -> None:
    """Write and flush a deterministic UTF-8 JSON manifest."""
    try:
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise BackupError("backup manifest could not be written") from exc


def read_manifest(path: Path) -> Mapping[str, object]:
    """Read a JSON manifest without exposing lower-level parse details."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError("backup manifest is invalid") from exc
    if not isinstance(value, dict):
        raise BackupError("backup manifest is invalid")
    return cast(Mapping[str, object], value)


def validate_manifest(
    manifest: Mapping[str, object], valid_kinds: Collection[str]
) -> tuple[datetime, str, int]:
    """Validate manifest metadata and return its typed identity values."""
    if manifest.get("format_version") != MANIFEST_VERSION:
        raise BackupError("backup manifest version is unsupported")
    if manifest.get("database_file") != DATABASE_NAME:
        raise BackupError("backup manifest database file is invalid")
    kind = manifest.get("kind")
    if not isinstance(kind, str) or kind not in valid_kinds:
        raise BackupError("backup manifest kind is invalid")
    created_value = manifest.get("created_at")
    checksum = manifest.get("sha256")
    size = manifest.get("size_bytes")
    if not isinstance(created_value, str) or not isinstance(checksum, str):
        raise BackupError("backup manifest fields are invalid")
    if len(checksum) != 64 or any(char not in "0123456789abcdef" for char in checksum):
        raise BackupError("backup manifest checksum is invalid")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise BackupError("backup manifest size is invalid")
    try:
        created_at = datetime.fromisoformat(created_value)
    except ValueError as exc:
        raise BackupError("backup manifest timestamp is invalid") from exc
    return created_at, checksum, size


def resolve_artifact_path(value: Path) -> Path:
    """Resolve a backup directory or its manifest path to the directory."""
    path = value.parent if value.is_file() and value.name == MANIFEST_NAME else value
    if not path.is_dir():
        raise BackupError("backup artifact does not exist")
    return path


def verify_file(path: Path, expected_checksum: str, expected_size: int) -> None:
    """Verify a database file's size and SHA-256 digest."""
    if not path.is_file():
        raise BackupError("backup database file does not exist")
    actual_checksum, actual_size = file_digest(path)
    if actual_size != expected_size or actual_checksum != expected_checksum:
        raise BackupError("backup database checksum mismatch")


def file_digest(path: Path) -> tuple[str, int]:
    """Calculate SHA-256 and byte length using bounded reads."""
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(CHECKSUM_CHUNK_SIZE):
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise BackupError("backup file could not be read") from exc
    return digest.hexdigest(), size
