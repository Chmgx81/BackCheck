"""Local subprocess runtime for development and tests.

This is NOT an isolation boundary. It runs the same worker as the Sprites 2
runtime inside a temporary directory and is clearly labelled `local` in the
API, receipt and dashboard. Real recovery runs use Fly.io Sprites 2.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from app.config import Settings
from app.models import CleanupOutcome, CleanupStatus, validate_recovery_id
from app.runtime.base import (
    CommandResult,
    ProvisionError,
    RecoveryEnvironment,
    RuntimeFileError,
    validate_relative_path,
)

LOCAL_OUTPUT_LIMIT = 2 * 1024 * 1024


def _limit_text(data: bytes, limit: int = LOCAL_OUTPUT_LIMIT) -> str:
    if len(data) > limit:
        data = data[:limit]
    return data.decode("utf-8", errors="replace")


class LocalRuntime:
    mode: Literal["sprite", "local"] = "local"
    python_executable: str = sys.executable

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def provision(self, recovery_id: str) -> RecoveryEnvironment:
        validate_recovery_id(recovery_id)
        staging_root = self._settings.backcheck_staging_dir
        try:
            staging_root.mkdir(parents=True, exist_ok=True)
            root = Path(tempfile.mkdtemp(prefix=f"bc-{recovery_id}-", dir=staging_root))
        except OSError as exc:
            raise ProvisionError(f"Could not create local recovery directory: {exc}") from exc
        return RecoveryEnvironment(
            name=f"local-{recovery_id}",
            root=str(root),
            template="local-subprocess",
            sprite_id=None,
            image=None,
            backend="local",
        )

    def _safe_path(self, env: RecoveryEnvironment, relative_path: str) -> Path:
        parts = validate_relative_path(relative_path)
        root = Path(env.root).resolve()
        if not root.is_dir():
            raise RuntimeFileError("Local recovery environment directory is missing")
        target = root.joinpath(*parts).resolve()
        if not target.is_relative_to(root) or target == root:
            raise RuntimeFileError("Recovery environment path escaped its root")
        return target

    async def write_file(
        self,
        env: RecoveryEnvironment,
        relative_path: str,
        data: bytes,
        *,
        mode: Literal["0600", "0644"] = "0600",
    ) -> str:
        target = self._safe_path(env, relative_path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            os.chmod(target, int(mode, 8))
        except OSError as exc:
            raise RuntimeFileError(f"Could not write {relative_path}: {exc}") from exc
        return str(target)

    async def read_text(
        self, env: RecoveryEnvironment, relative_path: str, *, max_bytes: int = 2_000_000
    ) -> str:
        target = self._safe_path(env, relative_path)
        try:
            size = target.stat().st_size
            if size > max_bytes:
                raise RuntimeFileError(f"File {relative_path} exceeded the read limit.")
            return target.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise RuntimeFileError(f"File {relative_path} was not found in recovery env") from exc
        except OSError as exc:
            raise RuntimeFileError(f"Could not read {relative_path}: {exc}") from exc

    async def execute(
        self, env: RecoveryEnvironment, argv: Sequence[str], *, timeout_seconds: int
    ) -> CommandResult:
        if not argv:
            return CommandResult(None, "", "", 0, error="Empty command argv")
        root = Path(env.root).resolve()
        if not root.is_dir():
            return CommandResult(None, "", "", 0, error="Local recovery directory is missing")
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(root),
            "TMPDIR": str(root),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
        }
        started = time.perf_counter()
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(root),
                env=environment,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return CommandResult(
                None,
                "",
                "",
                max(0, int((time.perf_counter() - started) * 1000)),
                error=f"Could not start local recovery command: {exc}",
            )
        timed_out = False
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=float(timeout_seconds)
            )
        except TimeoutError:
            timed_out = True
            process.kill()
            stdout_bytes, stderr_bytes = await process.communicate()
        elapsed = max(0, int((time.perf_counter() - started) * 1000))
        return CommandResult(
            exit_code=None if timed_out else process.returncode,
            stdout=_limit_text(stdout_bytes),
            stderr=_limit_text(stderr_bytes),
            duration_ms=elapsed,
            timed_out=timed_out,
            error=f"Command timed out after {timeout_seconds}s" if timed_out else None,
        )

    async def destroy(self, env: RecoveryEnvironment) -> CleanupOutcome:
        started = time.perf_counter()
        root = Path(env.root)
        try:
            if root.exists():
                shutil.rmtree(root)
            return CleanupOutcome(
                status=CleanupStatus.PASSED,
                strategy="remove_local_directory",
                resource_name=env.name,
                duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
            )
        except OSError as exc:
            return CleanupOutcome(
                status=CleanupStatus.FAILED,
                strategy="remove_local_directory",
                resource_name=env.name,
                duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                error=f"Could not remove local recovery directory: {exc}",
            )

    async def aclose(self) -> None:
        return None
