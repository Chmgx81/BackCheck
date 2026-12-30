"""Recovery environment runtime boundary types and protocol."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal, Protocol

from app.models import CleanupOutcome


class RecoveryRuntimeError(RuntimeError):
    """Base class for sanitized recovery runtime errors."""


class ProvisionError(RecoveryRuntimeError):
    """A disposable recovery environment could not be provisioned."""


class RuntimeFileError(RecoveryRuntimeError):
    """A file could not be transferred to or read from a recovery environment."""


@dataclass(frozen=True)
class RecoveryEnvironment:
    name: str
    root: str
    template: str
    sprite_id: str | None = None
    image: str | None = None
    backend: str | None = None


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.error is None


def validate_relative_path(relative_path: str) -> tuple[str, ...]:
    """Validate a runtime-relative path, rejecting traversal and absolute paths."""
    if not relative_path or "\\" in relative_path or "\x00" in relative_path:
        raise RuntimeFileError("Invalid recovery environment path")
    parsed = PurePosixPath(relative_path)
    if parsed.is_absolute():
        raise RuntimeFileError("Recovery environment paths must be relative")
    parts = relative_path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise RuntimeFileError("Recovery environment path contains an unsafe segment")
    return tuple(parts)


class RecoveryRuntime(Protocol):
    mode: Literal["sprite", "local"]
    python_executable: str

    async def provision(self, recovery_id: str) -> RecoveryEnvironment: ...

    async def write_file(
        self,
        env: RecoveryEnvironment,
        relative_path: str,
        data: bytes,
        *,
        mode: Literal["0600", "0644"] = "0600",
    ) -> str: ...

    async def read_text(
        self, env: RecoveryEnvironment, relative_path: str, *, max_bytes: int = 2_000_000
    ) -> str: ...

    async def execute(
        self, env: RecoveryEnvironment, argv: Sequence[str], *, timeout_seconds: int
    ) -> CommandResult: ...

    async def destroy(self, env: RecoveryEnvironment) -> CleanupOutcome: ...

    async def aclose(self) -> None: ...
