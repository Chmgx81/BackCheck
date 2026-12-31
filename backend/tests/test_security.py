"""Authentication and public-demo boundary tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.fixtures import HEALTHY_FILENAME, seed_local_box
from app.main import create_app
from app.models import RunRecord, iso_now
from tests.conftest import make_settings

API_TOKEN = "server-only-test-token-123456789"
SPRITE_TOKEN = "sprite-management-token-not-used-by-test"


def _app_state(client: TestClient) -> Any:
    return cast(Any, client.app).state.backcheck


def _sprite_settings(tmp_path: Path, **overrides: Any) -> Any:
    return make_settings(
        tmp_path,
        backcheck_mode="sprite",
        backcheck_api_token=SecretStr(API_TOKEN),
        sprites_management_token=SecretStr(SPRITE_TOKEN),
        **overrides,
    )


def test_sprite_api_requires_bearer_token(tmp_path: Path) -> None:
    with TestClient(create_app(_sprite_settings(tmp_path))) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/profiles").status_code == 401
        assert (
            client.get("/api/profiles", headers={"Authorization": "Bearer wrong-token"}).status_code
            == 401
        )
        authorized = client.get("/api/profiles", headers={"Authorization": f"Bearer {API_TOKEN}"})
        assert authorized.status_code == 200
        assert API_TOKEN not in authorized.text


def test_sprite_mode_requires_an_api_token_at_startup(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_mode="sprite",
        sprites_management_token=SecretStr(SPRITE_TOKEN),
    )
    with pytest.raises(RuntimeError, match="requires BACKCHECK_API_TOKEN"):
        with TestClient(create_app(settings)):
            pass


def test_public_demo_requires_token_and_hides_non_fixture_files(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    backup_dir = settings.backcheck_local_box_dir / "BackCheck" / "backups"
    (backup_dir / "private-not-a-demo.sqlite").write_bytes(b"private")

    with TestClient(create_app(settings)) as client:
        assert client.get("/api/status").status_code == 401
        headers = {"Authorization": f"Bearer {API_TOKEN}"}
        assert client.get("/api/status", headers=headers).status_code == 200
        files = client.get("/api/backups", headers=headers).json()["files"]
        assert {item["name"] for item in files} == {
            "demo_orders_healthy.sqlite",
            "demo_orders_corrupted.sqlite",
            "demo_orders_incomplete.sqlite",
        }
        assert client.get("/health").status_code == 200


def test_public_demo_applies_request_and_global_daily_limits(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
        backcheck_public_demo_requests_per_minute=2,
        backcheck_public_demo_max_runs_per_day=1,
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    with TestClient(create_app(settings)) as client:
        auth = {"Authorization": f"Bearer {API_TOKEN}"}
        limited = client.get("/api/status", headers={**auth, "X-Backcheck-Client-IP": "192.0.2.10"})
        assert limited.status_code == 200
        allowed_once = client.get(
            "/api/status", headers={**auth, "X-Backcheck-Client-IP": "192.0.2.10"}
        )
        assert allowed_once.status_code == 200
        blocked = client.get("/api/status", headers={**auth, "X-Backcheck-Client-IP": "192.0.2.10"})
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) >= 1

        # A second synthetic client can still use the public demo. Its first
        # run fills the global daily cap for the next client.
        first = client.get("/api/backups", headers={**auth, "X-Backcheck-Client-IP": "192.0.2.11"})
        assert first.status_code == 200
        backup = next(item for item in first.json()["files"] if item["name"] == HEALTHY_FILENAME)
        created = client.post(
            "/api/runs",
            headers={**auth, "X-Backcheck-Client-IP": "192.0.2.11"},
            json={"file_id": backup["file_id"], "profile_id": "demo_orders"},
        )
        assert created.status_code == 202
        rejected = client.post(
            "/api/runs",
            headers={**auth, "X-Backcheck-Client-IP": "192.0.2.12"},
            json={"file_id": backup["file_id"], "profile_id": "demo_orders"},
        )
        assert rejected.status_code == 429
        assert "daily" in rejected.json()["detail"].lower()


def test_local_public_demo_fails_closed_with_sprite_credentials(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_mode="local",
        backcheck_api_token=SecretStr(API_TOKEN),
        sprites_management_token=SecretStr(SPRITE_TOKEN),
    )
    with pytest.raises(RuntimeError, match="must not have Sprite credentials"):
        with TestClient(create_app(settings)):
            pass


def test_public_demo_rejects_same_name_non_synthetic_fixture(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    fixture = settings.backcheck_local_box_dir / "BackCheck" / "backups" / HEALTHY_FILENAME
    fixture.write_bytes(b"private database stored under a fixture name")
    with pytest.raises(RuntimeError, match="does not match the generated synthetic fixture"):
        with TestClient(create_app(settings)):
            pass


def test_public_demo_rejects_run_when_global_queue_is_full(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
        backcheck_public_demo_max_pending_runs=1,
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    with TestClient(create_app(settings)) as client:
        state = _app_state(client)
        state.store.create_run(
            RunRecord(
                id="rcv_aaaaaaaaaaaa",
                created_at=iso_now(),
                file_id="reserved-run",
                runtime_mode="local",
            )
        )
        headers = {"Authorization": f"Bearer {API_TOKEN}"}
        backups = client.get("/api/backups", headers=headers).json()["files"]
        backup = next(item for item in backups if item["name"] == HEALTHY_FILENAME)
        rejected = client.post(
            "/api/runs",
            headers=headers,
            json={"file_id": backup["file_id"], "profile_id": "demo_orders"},
        )
        assert rejected.status_code == 429
        assert "queue" in rejected.json()["detail"].lower()


def test_public_demo_applies_per_ip_run_limit(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
        backcheck_public_demo_runs_per_hour=1,
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    with TestClient(create_app(settings)) as client:
        headers = {
            "Authorization": f"Bearer {API_TOKEN}",
            "X-Backcheck-Client-IP": "192.0.2.31",
        }
        backups = client.get("/api/backups", headers=headers).json()["files"]
        backup = next(item for item in backups if item["name"] == HEALTHY_FILENAME)
        payload = {"file_id": backup["file_id"], "profile_id": "demo_orders"}
        assert client.post("/api/runs", headers=headers, json=payload).status_code == 202
        rejected = client.post("/api/runs", headers=headers, json=payload)
        assert rejected.status_code == 429
        assert "run limit" in rejected.json()["detail"].lower()


def test_public_demo_does_not_reveal_existing_non_demo_runs(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    with TestClient(create_app(settings)) as client:
        state = _app_state(client)
        state.store.create_run(
            RunRecord(
                id="rcv_bbbbbbbbbbbb",
                idempotency_key="private-run-key",
                created_at=iso_now(),
                file_id="box-private-file-id",
                backup_file_id="box-private-file-id",
                backup_name="customer-backup.sqlite",
                runtime_mode="sprite",
                receipt_json='{"private":"do not expose"}',
            )
        )
        headers = {"Authorization": f"Bearer {API_TOKEN}"}
        listed = client.get("/api/runs", headers=headers)
        assert listed.status_code == 200
        assert listed.json()["runs"] == []
        assert client.get("/api/runs/rcv_bbbbbbbbbbbb", headers=headers).status_code == 404
        assert client.get("/api/runs/rcv_bbbbbbbbbbbb/receipt", headers=headers).status_code == 404
        replay = client.post(
            "/api/runs",
            headers=headers,
            json={
                "file_id": "local_35d04247a30a",
                "profile_id": "demo_orders",
                "idempotency_key": "private-run-key",
            },
        )
        assert replay.status_code == 404
        assert "do not expose" not in listed.text


def test_sprite_public_demo_allows_only_fixture_records(tmp_path: Path) -> None:
    with TestClient(create_app(_sprite_settings(tmp_path, backcheck_public_demo=True))) as client:
        state = _app_state(client)
        fixture_id = "1234567890"
        state.store.create_run(
            RunRecord(
                id="rcv_cccccccccccc",
                created_at=iso_now(),
                file_id=fixture_id,
                backup_file_id=fixture_id,
                backup_name=HEALTHY_FILENAME,
                runtime_mode="sprite",
                receipt_json='{"verdict":"PASS"}',
            )
        )
        state.store.create_run(
            RunRecord(
                id="rcv_dddddddddddd",
                created_at=iso_now(),
                file_id="9876543210",
                backup_file_id="9876543210",
                backup_name="customer-backup.sqlite",
                runtime_mode="sprite",
                receipt_json='{"private":"do not expose"}',
            )
        )
        state.store.create_run(
            RunRecord(
                id="rcv_eeeeeeeeeeee",
                created_at=iso_now(),
                file_id=fixture_id,
                backup_file_id=fixture_id,
                backup_name=HEALTHY_FILENAME,
                runtime_mode="local",
                receipt_json='{"private":"local record"}',
            )
        )
        auth = {"Authorization": f"Bearer {API_TOKEN}"}
        assert client.get("/api/status").status_code == 401
        assert client.get("/api/runs", headers=auth).json()["runs"][0]["id"] == "rcv_cccccccccccc"
        assert [run["id"] for run in client.get("/api/runs", headers=auth).json()["runs"]] == [
            "rcv_cccccccccccc"
        ]
        assert client.get("/api/runs/rcv_cccccccccccc", headers=auth).status_code == 200
        assert client.get("/api/runs/rcv_dddddddddddd", headers=auth).status_code == 404
        assert client.get("/api/runs/rcv_eeeeeeeeeeee", headers=auth).status_code == 404
        hidden = client.get("/api/runs/rcv_dddddddddddd", headers=auth)
        assert "do not expose" not in hidden.text


def test_fly_ip_header_is_not_trusted_without_proxy_forwarding(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        backcheck_public_demo=True,
        backcheck_api_token=SecretStr(API_TOKEN),
        backcheck_public_demo_requests_per_minute=1,
    )
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    with TestClient(create_app(settings)) as client:
        auth = {"Authorization": f"Bearer {API_TOKEN}"}
        assert (
            client.get("/api/profiles", headers={**auth, "Fly-Client-IP": "192.0.2.21"}).status_code
            == 200
        )
        blocked = client.get("/api/profiles", headers={**auth, "Fly-Client-IP": "192.0.2.22"})
        assert blocked.status_code == 429


def test_production_local_api_requires_a_token(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, app_env="production", backcheck_mode="local")
    with pytest.raises(RuntimeError, match="requires BACKCHECK_API_TOKEN"):
        with TestClient(create_app(settings)):
            pass
