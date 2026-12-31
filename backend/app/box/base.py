"""Box connector boundary types and protocol."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

FILE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
ARTIFACT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


class BoxError(RuntimeError):
    """Base class for sanitized Box connector errors."""


class BoxUnavailableError(BoxError):
    """The connector gateway is unavailable, unauthorized or restricted."""


class BoxNotFoundError(BoxError):
    """The requested Box file was not found in the BackCheck workspace."""


class BackupTooLargeError(BoxError):
    """The downloaded artifact exceeded the configured size limit."""


@dataclass(frozen=True)
class BoxConnectionStatus:
    connected: bool
    provider: str = "box"
    account_name: str | None = None
    scopes: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class BoxFile:
    file_id: str
    name: str
    size_bytes: int | None = None
    modified_at: str | None = None


@dataclass(frozen=True)
class DownloadedArtifact:
    path: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class BoxUploadResult:
    file_id: str
    name: str
    size_bytes: int | None = None
    web_url: str | None = None


def validate_file_id(file_id: str) -> str:
    if not FILE_ID_RE.match(file_id):
        raise ValueError("Invalid Box file id")
    return file_id


def validate_artifact_name(name: str) -> str:
    if not ARTIFACT_NAME_RE.match(name) or name in {".", ".."} or ".." in name:
        raise ValueError("Invalid artifact name")
    return name


class BoxClient(Protocol):
    provider: str

    async def status(self) -> BoxConnectionStatus: ...

    async def list_backups(self) -> list[BoxFile]: ...

    async def get_backup(self, file_id: str) -> BoxFile: ...

    async def download_backup(
        self, file_id: str, destination: Path, *, max_bytes: int
    ) -> DownloadedArtifact: ...

    async def upload_receipt(
        self, name: str, content: bytes, *, content_type: str
    ) -> BoxUploadResult: ...

    async def replace_file(
        self, file_id: str, name: str, content: bytes, *, content_type: str
    ) -> BoxUploadResult: ...

    async def aclose(self) -> None: ...
