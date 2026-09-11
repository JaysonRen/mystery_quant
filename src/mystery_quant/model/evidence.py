"""Small reproducibility records without environment or credential capture."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path


def file_sha256(path: Path) -> str:
    """Hash a file using bounded reads."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_evidence() -> dict[str, object]:
    """Record source identity; missing Git does not prevent research."""
    root = Path(__file__).resolve().parents[3]
    files = {
        path.relative_to(root).as_posix(): file_sha256(path)
        for path in sorted((root / "src" / "mystery_quant").rglob("*.py"))
    }
    digest = hashlib.sha256()
    for name, fingerprint in files.items():
        digest.update(f"{name}:{fingerprint}\n".encode())
    result: dict[str, object] = {"source_sha256": digest.hexdigest(), "source_files": files}
    for key, args in (
        ("git_head", ["rev-parse", "HEAD"]),
        ("git_source_status", ["status", "--short", "--", "src"]),
    ):
        try:
            process = subprocess.run(
                ["git", *args],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            result[key] = None
        else:
            result[key] = process.stdout.strip() if process.returncode == 0 else None
    return result
