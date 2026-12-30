"""Boundary rules for supported backup artifacts."""

from __future__ import annotations

from pathlib import Path

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".sqlite", ".sqlite3", ".db"})
SQLITE_HEADER = b"SQLite format 3\x00"


def backup_unsupported_reason(name: str, size_bytes: int | None, max_bytes: int) -> str | None:
    """Return a user-facing reason when a Box file is not a supported backup."""
    cleaned = name.strip()
    if not cleaned or "\x00" in name or "/" in name or "\\" in name:
        return "Filename contains unsupported characters"
    if Path(cleaned).name != cleaned or cleaned in {".", ".."}:
        return "Filename contains unsupported path segments"
    suffix = Path(cleaned).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        shown = suffix or "(no extension)"
        return f"Unsupported file extension {shown}; supported: .sqlite, .sqlite3, .db"
    if size_bytes is not None and size_bytes == 0:
        return "File is empty"
    if size_bytes is not None and size_bytes > max_bytes:
        limit_mb = max_bytes // (1024 * 1024)
        return f"File is larger than the {limit_mb} MiB limit"
    return None
