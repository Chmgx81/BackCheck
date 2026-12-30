from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.models import CleanupStatus
from app.runtime import (
    LocalRuntime,
    ProvisionError,
    RecoveryEnvironment,
    RuntimeFileError,
    SpritesRuntime,
)
from app.runtime.sprites import FS_WRITE_MAX_BYTES
from tests.conftest import make_settings

SECRET = "fm2_super_secret_token_value_123456"
RECOVERY_ID = "rcv_0123456789ab"
SPRITE_NAME = f"bc-recovery-{RECOVERY_ID}"
EXPECTED_ROOT = f"/tmp/backcheck/{RECOVERY_ID}"


def sprite_settings(tmp_path: Path) -> Settings:
    return make_settings(
        tmp_path,
        backcheck_mode="sprite",
        sprites_management_token=SECRET,
        sprites_api_base_url="https://api.sprites.dev/v1/",
    )


def _ndjson(*events: dict[str, Any]) -> bytes:
    return ("\n".join(json.dumps(event) for event in events) + "\n").encode("utf-8")


def test_sprites_runtime_requires_management_token(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, backcheck_mode="sprite", sprites_management_token=None)
    with pytest.raises(ValueError, match="SPRITES_MANAGEMENT_TOKEN"):
        SpritesRuntime(settings)


async def test_provision_sends_expected_body_and_reads_response(tmp_path: Path) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert request.method == "POST"
        assert str(request.url) == "https://api.sprites.dev/v1/sprites"
        assert request.headers["authorization"] == f"Bearer {SECRET}"
        assert request.headers["sprites-api-version"] == "2026-12-01"
        body = json.loads(request.content)
        assert body == {
            "name": SPRITE_NAME,
            "start": True,
            "config": {
                "max_cpus": 1,
                "max_ram_gb": 1.0,
                "max_disk_gb": 20.0,
                "ephemeral_disk": True,
            },
        }
        return httpx.Response(
            201,
            json={
                "id": "sprite-abc",
                "name": SPRITE_NAME,
                "backend": "sprites_2",
                "config": {"image_url": "sprites-2-default"},
            },
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = await runtime.provision(RECOVERY_ID)
    assert env.name == SPRITE_NAME
    assert env.root == EXPECTED_ROOT
    assert env.sprite_id == "sprite-abc"
    assert env.image == "sprites-2-default"
    assert env.backend == "sprites_2"
    assert env.template == "sprites-2-default"
    assert len(captured) == 1


async def test_provision_converts_structured_error_and_redacts_secret(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "error": {
                    "code": "concurrent_sprite_limit_exceeded",
                    "message": f"limit reached; token {SECRET}",
                    "details": {},
                    "request_id": "req_1",
                }
            },
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ProvisionError) as exc_info:
        await runtime.provision(RECOVERY_ID)
    message = str(exc_info.value)
    assert "concurrent_sprite_limit_exceeded" in message
    assert "limit reached" in message
    assert SECRET not in message
    assert "[redacted]" in message


async def test_provision_network_error_is_sanitized(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {SECRET}", request=request)

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ProvisionError) as exc_info:
        await runtime.provision(RECOVERY_ID)
    assert SECRET not in str(exc_info.value)
    assert "network error" in str(exc_info.value)


async def test_provision_rejects_invalid_recovery_id(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made")

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    with pytest.raises(ValueError, match="Invalid recovery id"):
        await runtime.provision("../escape")


async def test_write_file_uses_fs_write_contract(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "path": request.url.params["path"],
                "size": len(request.content),
                "mode": request.url.params["mode"],
            },
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    remote = await runtime.write_file(env, "worker/worker.py", b"print('hi')")
    assert remote == f"{EXPECTED_ROOT}/worker/worker.py"
    request = calls[0]
    assert request.method == "PUT"
    assert request.url.path == f"/v1/sprites/{SPRITE_NAME}/fs/write"
    assert request.url.params["path"] == f"{EXPECTED_ROOT}/worker/worker.py"
    assert request.url.params["mode"] == "0600"
    assert request.url.params["mkdirParents"] == "true"
    assert request.headers["content-type"] == "application/octet-stream"
    assert request.content == b"print('hi')"
    assert request.headers["authorization"] == f"Bearer {SECRET}"

    await runtime.write_file(env, "worker/demo_app.py", b"print('demo')", mode="0644")
    assert calls[1].url.params["mode"] == "0644"


async def test_write_file_rejects_oversize_and_traversal_before_network(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made")

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    with pytest.raises(RuntimeFileError, match="16 MiB"):
        await runtime.write_file(env, "big.sqlite", b"x" * (FS_WRITE_MAX_BYTES + 1))
    for bad in ("../escape", "/absolute", "a//b", "a/./b", "", "a\\b"):
        with pytest.raises(RuntimeFileError):
            await runtime.write_file(env, bad, b"x")


async def test_execute_parses_final_exec_event(tmp_path: Path) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        assert request.url.path == f"/v1/sprites/{SPRITE_NAME}/exec"
        assert request.headers["sprites-api-version"] == "2026-12-01"
        return httpx.Response(
            200,
            content=_ndjson(
                {"type": "exec_status", "status": "running", "name": SPRITE_NAME},
                {
                    "type": "exec",
                    "argv": body["argv"],
                    "exit_status": 3,
                    "stdout": "hello\n",
                    "stderr": "warn\n",
                    "truncated": False,
                },
            ),
            headers={"content-type": "application/x-ndjson"},
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    result = await runtime.execute(env, ["python3", "worker.py"], timeout_seconds=90)
    assert result.exit_code == 3
    assert result.stdout == "hello\n"
    assert result.stderr == "warn\n"
    assert result.timed_out is False
    assert result.error is None
    assert result.ok is False
    assert seen[0] == {
        "argv": ["python3", "worker.py"],
        "timeout_ms": 90_000,
        "max_output_bytes": 2 * 1024 * 1024,
        "stream": False,
    }


async def test_execute_timeout_error_event_is_reported(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_ndjson(
                {"type": "exec_status", "status": "running"},
                {
                    "type": "error",
                    "error": {
                        "code": "exec_timeout",
                        "message": f"killed after timeout using {SECRET}",
                        "details": {},
                        "request_id": None,
                    },
                },
            ),
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    result = await runtime.execute(env, ["sleep", "999"], timeout_seconds=1)
    assert result.exit_code is None
    assert result.timed_out is True
    assert result.error is not None
    assert "exec_timeout" in result.error
    assert SECRET not in result.error
    assert "[redacted]" in result.error


async def test_execute_http_error_returns_command_result(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"error": {"code": "bad_request", "message": "argv is required"}}
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    result = await runtime.execute(env, ["true"], timeout_seconds=10)
    assert result.exit_code is None
    assert result.error is not None
    assert "bad_request" in result.error
    assert "argv is required" in result.error


async def test_execute_without_result_event_is_an_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_ndjson({"type": "exec_status", "status": "running"}))

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    result = await runtime.execute(env, ["true"], timeout_seconds=10)
    assert result.exit_code is None
    assert result.error == "Recovery Sprite exec ended without a result event."


async def test_read_text_uses_cat_and_raises_on_failure(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["argv"][0] == "cat":
            return httpx.Response(
                200,
                content=_ndjson(
                    {
                        "type": "exec",
                        "exit_status": 0,
                        "stdout": '{"checks": []}',
                        "stderr": "",
                    }
                ),
            )
        return httpx.Response(
            200,
            content=_ndjson(
                {"type": "exec", "exit_status": 1, "stdout": "", "stderr": "No such file"}
            ),
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    assert await runtime.read_text(env, "evidence.json") == '{"checks": []}'


async def test_read_text_missing_file_raises_runtime_file_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=_ndjson(
                {
                    "type": "exec",
                    "exit_status": 1,
                    "stdout": "",
                    "stderr": "cat: missing: No such file",
                }
            ),
        )

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")
    with pytest.raises(RuntimeFileError, match="Could not read evidence.json"):
        await runtime.read_text(env, "evidence.json")


async def test_destroy_handles_success_idempotent_and_failure(tmp_path: Path) -> None:
    outcomes: list[httpx.Response | Exception] = [
        httpx.Response(204),
        httpx.Response(404, json={"error": {"code": "not_found", "message": "gone"}}),
        httpx.Response(500, json={"error": {"code": "internal", "message": f"oops {SECRET}"}}),
        httpx.ConnectError("offline"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == f"/v1/sprites/{SPRITE_NAME}"
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise httpx.ConnectError(str(outcome), request=request)
        return outcome

    runtime = SpritesRuntime(
        sprite_settings(tmp_path), client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    env = RecoveryEnvironment(name=SPRITE_NAME, root=EXPECTED_ROOT, template="sprites-2-default")

    first = await runtime.destroy(env)
    assert first.status is CleanupStatus.PASSED
    second = await runtime.destroy(env)
    assert second.status is CleanupStatus.PASSED
    third = await runtime.destroy(env)
    assert third.status is CleanupStatus.FAILED
    assert third.error is not None
    assert SECRET not in third.error
    assert third.resource_name == SPRITE_NAME
    fourth = await runtime.destroy(env)
    assert fourth.status is CleanupStatus.FAILED
    assert fourth.error is not None
    assert "may still exist" in fourth.error


async def test_local_runtime_worker_roundtrip_and_cleanup(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    runtime = LocalRuntime(settings)
    env = await runtime.provision(RECOVERY_ID)
    assert env.name == f"local-{RECOVERY_ID}"
    root = Path(env.root)
    assert root.is_dir()

    script = (
        "import json, sys\n"
        "data = open('work/input.txt').read()\n"
        "open('work/output.json', 'w').write(json.dumps({'echo': data, 'argv': sys.argv[1:]}))\n"
    )
    await runtime.write_file(env, "work/input.txt", b"hello")
    assert (root / "work/input.txt").stat().st_mode & 0o777 == 0o600
    await runtime.write_file(env, "work/run.py", script.encode(), mode="0644")
    assert (root / "work/run.py").stat().st_mode & 0o777 == 0o644
    result = await runtime.execute(
        env, [runtime.python_executable, "work/run.py", "a", "b"], timeout_seconds=10
    )
    assert result.ok, result
    output = await runtime.read_text(env, "work/output.json")
    assert json.loads(output) == {"echo": "hello", "argv": ["a", "b"]}

    with pytest.raises(RuntimeFileError):
        await runtime.write_file(env, "../escape.txt", b"nope")
    with pytest.raises(RuntimeFileError):
        await runtime.read_text(env, "missing.txt")

    cleanup = await runtime.destroy(env)
    assert cleanup.status is CleanupStatus.PASSED
    assert cleanup.strategy == "remove_local_directory"
    assert not root.exists()
    # Destroy is idempotent for local directories too.
    assert (await runtime.destroy(env)).status is CleanupStatus.PASSED


async def test_local_runtime_timeout(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    runtime = LocalRuntime(settings)
    env = await runtime.provision(RECOVERY_ID)
    try:
        result = await runtime.execute(
            env, [runtime.python_executable, "-c", "import time; time.sleep(5)"], timeout_seconds=1
        )
        assert result.timed_out is True
        assert result.exit_code is None
        assert result.error == "Command timed out after 1s"
    finally:
        await runtime.destroy(env)


async def test_local_runtime_environment_is_scrubbed(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    runtime = LocalRuntime(settings)
    env = await runtime.provision(RECOVERY_ID)
    try:
        result = await runtime.execute(
            env,
            [
                runtime.python_executable,
                "-c",
                "import os, json; print(json.dumps(sorted(os.environ)))",
            ],
            timeout_seconds=10,
        )
        assert result.ok
        keys = set(json.loads(result.stdout))
        assert keys == {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "PYTHONUNBUFFERED"}
        assert "SPRITES_MANAGEMENT_TOKEN" not in keys
    finally:
        await runtime.destroy(env)
