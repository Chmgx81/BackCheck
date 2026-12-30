"""Disposable Fly.io Sprites 2 runtime for recovery environments."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import httpx

from app.config import Settings
from app.models import CleanupOutcome, CleanupStatus, validate_recovery_id
from app.runtime.base import (
    CommandResult,
    ProvisionError,
    RecoveryEnvironment,
    RuntimeFileError,
    validate_relative_path,
)

FS_WRITE_MAX_BYTES = 16 * 1024 * 1024
EXEC_OUTPUT_MAX_BYTES = 2 * 1024 * 1024
SECRET_PATTERN = re.compile(r"(fm2_[A-Za-z0-9._~+/=-]+|Bearer\s+[A-Za-z0-9._~+/=-]+)")


def _redact(text: str) -> str:
    return SECRET_PATTERN.sub("[redacted]", text)


def _sanitize(text: object, limit: int = 240) -> str:
    cleaned = _redact(" ".join(str(text).split()))
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _json_or_first_line(text: str) -> Any:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    try:
        return json.loads(stripped.splitlines()[0])
    except ValueError:
        return None


def _extract_error_detail(payload: Any, *, fallback_code: object = None) -> str:
    """Extract a safe message from Sprites 2 error bodies and NDJSON error events."""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = error.get("code") or fallback_code
            message = error.get("message") or ""
            if code and message:
                return f"{code}: {message}"
            return str(message or code or "")
        for key in ("message", "error", "code"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if isinstance(payload, str) and payload.strip():
        return payload.strip()
    return ""


class SpritesRuntime:
    mode = "sprite"
    python_executable = "python3"

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        token = settings.sprites_management_token
        if token is None or not token.get_secret_value():
            raise ValueError("SPRITES_MANAGEMENT_TOKEN is required in sprite runtime mode")
        self._settings = settings
        self._token = token.get_secret_value()
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.sprites_http_timeout_seconds, connect=10.0),
            follow_redirects=False,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _url(self, path: str) -> str:
        return f"{self._settings.sprites_api_base_url}{path}"

    def _headers(self, *, content_type: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Sprites-Api-Version": self._settings.sprites_api_version,
        }
        if content_type is not None:
            headers["Content-Type"] = content_type
        return headers

    def _response_error(self, response: httpx.Response) -> str:
        detail = _extract_error_detail(
            _json_or_first_line(response.text),
            fallback_code=response.status_code,
        )
        suffix = f": {_sanitize(detail, 180)}" if detail else ""
        return f"HTTP {response.status_code}{suffix}"

    def _network_error(self, exc: httpx.HTTPError) -> str:
        return _sanitize(f"{type(exc).__name__}: {exc}", 220)

    async def provision(self, recovery_id: str) -> RecoveryEnvironment:
        validate_recovery_id(recovery_id)
        name = f"{self._settings.sprites_recovery_prefix}{recovery_id}"
        if len(name) > 64:
            raise ProvisionError("Recovery Sprite name would exceed the 64 byte platform limit")
        body: dict[str, Any] = {
            "name": name,
            "start": True,
            "labels": ["backcheck", "recovery"],
            "config": {
                "max_cpus": self._settings.sprites_recovery_max_cpus,
                "max_ram_gb": self._settings.sprites_recovery_max_ram_gb,
                "max_disk_gb": self._settings.sprites_recovery_max_disk_gb,
                "ephemeral_disk": self._settings.sprites_recovery_ephemeral_disk,
            },
        }
        try:
            response = await self._client.post(
                self._url("/sprites"),
                headers=self._headers(content_type="application/json"),
                json=body,
                timeout=httpx.Timeout(
                    self._settings.sprites_provision_timeout_seconds, connect=10.0
                ),
            )
        except httpx.TimeoutException as exc:
            raise ProvisionError(
                "Recovery Sprite creation request timed out; the outcome is unknown and "
                f"the Sprite name {name} may need manual cleanup."
            ) from exc
        except httpx.HTTPError as exc:
            detail = self._network_error(exc)
            raise ProvisionError(
                f"Recovery Sprite creation failed due to a network error ({detail})."
            ) from exc
        if response.status_code not in {200, 201, 202}:
            raise ProvisionError(
                f"Could not create recovery Sprite: {self._response_error(response)}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProvisionError("Recovery Sprite creation returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise ProvisionError("Recovery Sprite creation returned an unexpected response.")
        sprite_id = payload.get("id") if isinstance(payload.get("id"), str) else None
        raw_config = payload.get("config")
        config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
        raw_image = config.get("image_url")
        image = raw_image if isinstance(raw_image, str) else None
        backend = payload.get("backend") if isinstance(payload.get("backend"), str) else None
        return RecoveryEnvironment(
            name=name,
            root=f"{self._settings.sprites_worker_root.rstrip('/')}/{recovery_id}",
            template=self._settings.sprites_template_name,
            sprite_id=sprite_id,
            image=image,
            backend=backend,
        )

    async def write_file(self, env: RecoveryEnvironment, relative_path: str, data: bytes) -> str:
        parts = validate_relative_path(relative_path)
        if len(data) > FS_WRITE_MAX_BYTES:
            raise RuntimeFileError("File exceeds the 16 MiB Sprites fs/write limit.")
        remote_path = f"{env.root}/{'/'.join(parts)}"
        try:
            response = await self._client.put(
                self._url(f"/sprites/{quote(env.name, safe='')}/fs/write"),
                params={"path": remote_path, "mode": "0600", "mkdirParents": "true"},
                headers=self._headers(content_type="application/octet-stream"),
                content=data,
            )
        except httpx.HTTPError as exc:
            raise RuntimeFileError(
                f"Could not write {relative_path} to recovery Sprite ({self._network_error(exc)})."
            ) from exc
        if response.status_code != 200:
            raise RuntimeFileError(
                f"Could not write {relative_path} to recovery Sprite: "
                f"{self._response_error(response)}"
            )
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get("size"), int):
            if payload["size"] != len(data):
                raise RuntimeFileError(
                    f"Recovery Sprite wrote {payload['size']} bytes for {relative_path}; "
                    f"expected {len(data)}."
                )
        return remote_path

    async def execute(
        self, env: RecoveryEnvironment, argv: Sequence[str], *, timeout_seconds: int
    ) -> CommandResult:
        if not argv:
            return CommandResult(None, "", "", 0, error="Empty command argv")
        timeout_ms = max(1000, min(int(timeout_seconds * 1000), 600_000))
        body = {
            "argv": list(argv),
            "timeout_ms": timeout_ms,
            "max_output_bytes": EXEC_OUTPUT_MAX_BYTES,
            "stream": False,
        }
        started = time.perf_counter()
        try:
            response = await self._client.post(
                self._url(f"/sprites/{quote(env.name, safe='')}/exec"),
                headers=self._headers(content_type="application/json"),
                json=body,
                timeout=httpx.Timeout(timeout_seconds + 15.0, connect=10.0),
            )
        except httpx.TimeoutException:
            return CommandResult(
                None,
                "",
                "",
                max(0, int((time.perf_counter() - started) * 1000)),
                timed_out=True,
                error="Recovery Sprite exec request timed out.",
            )
        except httpx.HTTPError as exc:
            return CommandResult(
                None,
                "",
                "",
                max(0, int((time.perf_counter() - started) * 1000)),
                error=f"Recovery Sprite exec failed due to a network error "
                f"({self._network_error(exc)}).",
            )
        elapsed = max(0, int((time.perf_counter() - started) * 1000))
        if response.status_code >= 400:
            return CommandResult(
                None,
                "",
                "",
                elapsed,
                error=f"Recovery Sprite exec failed: {self._response_error(response)}",
            )
        final_stdout = ""
        final_stderr = ""
        exit_code: int | None = None
        error: str | None = None
        timed_out = False
        saw_result = False
        for line in response.text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            event_type = event.get("type")
            if event_type == "exec":
                saw_result = True
                raw_exit = event.get("exit_status")
                exit_code = raw_exit if isinstance(raw_exit, int) else None
                final_stdout = str(event.get("stdout") or "")
                final_stderr = str(event.get("stderr") or "")
            elif event_type == "error":
                detail = _extract_error_detail(event) or "unknown exec error"
                error = _sanitize(detail, 300)
                nested = event.get("error")
                code = (
                    str(nested.get("code") or "")
                    if isinstance(nested, dict)
                    else str(event.get("code") or "")
                )
                if "timeout" in code.lower() or "timeout" in detail.lower():
                    timed_out = True
        if not saw_result and error is None:
            error = "Recovery Sprite exec ended without a result event."
        return CommandResult(
            exit_code=exit_code,
            stdout=final_stdout,
            stderr=final_stderr,
            duration_ms=elapsed,
            timed_out=timed_out,
            error=error,
        )

    async def read_text(
        self, env: RecoveryEnvironment, relative_path: str, *, max_bytes: int = 2_000_000
    ) -> str:
        parts = validate_relative_path(relative_path)
        remote_path = f"{env.root}/{'/'.join(parts)}"
        result = await self.execute(env, ["cat", remote_path], timeout_seconds=30)
        if not result.ok:
            detail = result.error or _sanitize(result.stderr, 200) or "cat failed"
            raise RuntimeFileError(f"Could not read {relative_path} from recovery Sprite: {detail}")
        encoded = result.stdout.encode("utf-8")
        if len(encoded) > max_bytes:
            raise RuntimeFileError(f"File {relative_path} exceeded the read limit.")
        return result.stdout

    async def destroy(self, env: RecoveryEnvironment) -> CleanupOutcome:
        started = time.perf_counter()
        try:
            response = await self._client.delete(
                self._url(f"/sprites/{quote(env.name, safe='')}"),
                headers=self._headers(),
                timeout=httpx.Timeout(30.0, connect=10.0),
            )
        except httpx.HTTPError as exc:
            return CleanupOutcome(
                status=CleanupStatus.FAILED,
                strategy="delete_sprite",
                resource_name=env.name,
                duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                error=f"Recovery Sprite deletion request failed ({self._network_error(exc)}); "
                "the resource may still exist.",
            )
        elapsed = max(0, int((time.perf_counter() - started) * 1000))
        if response.status_code in {200, 202, 204, 404}:
            return CleanupOutcome(
                status=CleanupStatus.PASSED,
                strategy="delete_sprite",
                resource_name=env.name,
                duration_ms=elapsed,
            )
        return CleanupOutcome(
            status=CleanupStatus.FAILED,
            strategy="delete_sprite",
            resource_name=env.name,
            duration_ms=elapsed,
            error=f"Recovery Sprite deletion failed: {self._response_error(response)}",
        )
