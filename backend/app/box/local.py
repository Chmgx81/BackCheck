"""Local filesystem stand-in for Box, used only in local development mode."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path

from app.box.base import (
    BackupTooLargeError,
    BoxClient,
    BoxConnectionStatus,
    BoxFile,
    BoxNotFoundError,
    BoxUnavailableError,
    BoxUploadResult,
    DownloadedArtifact,
    validate_artifact_name,
    validate_file_id,
)
from app.config import Settings
from app.fixtures import local_workspace_paths

LOCAL_ID_PREFIX = "local_"


def _modified_at(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat().replace("+00:00", "Z")


class LocalBoxClient(BoxClient):
    provider = "local_box"

    def __init__(self, root_dir: Path, settings: Settings) -> None:
        self._root = root_dir
        self._settings = settings
        self._backups_dir, self._receipts_dir = local_workspace_paths(root_dir, settings)

    def _ensure_workspace(self) -> None:
        self._backups_dir.mkdir(parents=True, exist_ok=True)
        self._receipts_dir.mkdir(parents=True, exist_ok=True)

    def _file_id(self, name: str) -> str:
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
        return f"{LOCAL_ID_PREFIX}{digest}"

    def _safe_directory(self, directory: Path) -> list[Path]:
        if not directory.is_dir():
            return []
        base = directory.resolve()
        items: list[Path] = []
        for path in sorted(directory.iterdir(), key=lambda item: item.name.lower()):
            name = path.name
            if name.startswith(".") or name.endswith((".tmp", ".part")):
                continue
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve()
            if resolved.parent != base:
                continue
            items.append(path)
        return items

    def _backup_files(self) -> list[BoxFile]:
        self._ensure_workspace()
        return [
            BoxFile(
                file_id=self._file_id(path.name),
                name=path.name,
                size_bytes=path.stat().st_size,
                modified_at=_modified_at(path),
            )
            for path in self._safe_directory(self._backups_dir)
        ]

    def _resolve_backup(self, file_id: str) -> Path:
        validate_file_id(file_id)
        for path in self._safe_directory(self._backups_dir):
            if self._file_id(path.name) == file_id:
                return path
        raise BoxNotFoundError(f"Backup file {file_id} was not found in the local backups folder.")

    async def status(self) -> BoxConnectionStatus:
        self._ensure_workspace()
        return BoxConnectionStatus(
            connected=True,
            provider=self.provider,
            account_name="Local demo workspace (not Box)",
            scopes="local-demo",
        )

    async def list_backups(self) -> list[BoxFile]:
        return self._backup_files()

    async def get_backup(self, file_id: str) -> BoxFile:
        validate_file_id(file_id)
        for item in self._backup_files():
            if item.file_id == file_id:
                return item
        raise BoxNotFoundError(f"Backup file {file_id} was not found in the local backups folder.")

    async def download_backup(
        self, file_id: str, destination: Path, *, max_bytes: int
    ) -> DownloadedArtifact:
        source = self._resolve_backup(file_id)
        if source.stat().st_size > max_bytes:
            raise BackupTooLargeError("Backup file exceeds the configured maximum size limit.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        digest = hashlib.sha256()
        total = 0
        try:
            with source.open("rb") as reader, partial.open("wb") as writer:
                while True:
                    chunk = reader.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise BackupTooLargeError(
                            "Backup file exceeds the configured maximum size limit."
                        )
                    writer.write(chunk)
                    digest.update(chunk)
            os.replace(partial, destination)
            return DownloadedArtifact(path=destination, sha256=digest.hexdigest(), size_bytes=total)
        finally:
            if partial.exists():
                try:
                    partial.unlink()
                except OSError:
                    pass

    async def upload_receipt(
        self, name: str, content: bytes, *, content_type: str
    ) -> BoxUploadResult:
        del content_type
        validate_artifact_name(name)
        self._ensure_workspace()
        target = self._receipts_dir / name
        if target.is_symlink():
            raise BoxUnavailableError("Refusing to write through a symlink in local receipts.")
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_bytes(content)
        os.replace(temporary, target)
        return BoxUploadResult(
            file_id=self._file_id(name),
            name=name,
            size_bytes=len(content),
            web_url=None,
        )

    async def replace_file(
        self, file_id: str, name: str, content: bytes, *, content_type: str
    ) -> BoxUploadResult:
        validate_file_id(file_id)
        validate_artifact_name(name)
        if file_id != self._file_id(name):
            raise BoxNotFoundError("Local receipt file id did not match the artifact name.")
        return await self.upload_receipt(name, content, content_type=content_type)

    async def aclose(self) -> None:
        return None
