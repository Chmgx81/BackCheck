"""HTTP contract tests for the dashboard API."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.fixtures import HEALTHY_FILENAME, seed_local_box
from app.main import create_app
from tests.conftest import make_settings


@pytest.fixture()
def client(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def _backup_id(client: TestClient, name: str) -> str:
    response = client.get("/api/backups")
    assert response.status_code == 200
    for item in response.json()["files"]:
        if item["name"] == name:
            return item["file_id"]
    raise AssertionError(f"Backup {name} missing from API response")


def test_health_and_status_are_safe_and_descriptive(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": "backcheck-api"}

    status = client.get("/api/status")
    assert status.status_code == 200
    payload = status.json()
    assert payload["service"] == "backcheck"
    assert payload["runtime_mode"] == "local"
    assert payload["connector"]["connected"] is True
    assert payload["connector"]["provider"] == "local_box"
    assert payload["profiles"][0]["id"] == "demo_orders"
    assert payload["limits"]["max_backup_size_mb"] == 16
    body = status.text.lower()
    assert "fm2_" not in body
    assert "bearer" not in body


def test_backups_are_listed_with_support_flags(client: TestClient) -> None:
    response = client.get("/api/backups")
    assert response.status_code == 200
    payload = response.json()
    names = {item["name"] for item in payload["files"]}
    assert names >= {HEALTHY_FILENAME}
    assert payload["workspace"]["workspace"] == "BACKCHECK"
    assert payload["workspace"]["backups"] == "backups"
    assert payload["workspace"]["receipts"] == "receipts"
    assert all(item["supported"] for item in payload["files"])


def test_run_lifecycle_and_artifacts(client: TestClient) -> None:
    file_id = _backup_id(client, HEALTHY_FILENAME)
    created = client.post(
        "/api/runs",
        json={"file_id": file_id, "profile_id": "demo_orders"},
    )
    assert created.status_code == 202
    run_id = created.json()["id"]
    assert run_id.startswith("rcv_")

    # The run is executed in the background; poll briefly for a terminal state.
    import time

    deadline = time.monotonic() + 20
    detail = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        detail = response.json()
        if detail["run"]["verdict"] is not None:
            break
        time.sleep(0.05)
    assert detail is not None
    assert detail["run"]["verdict"] == "PASS"
    assert detail["run"]["status"] == "COMPLETED"
    assert detail["run"]["delivery"]["status"] == "uploaded"
    assert detail["run"]["receipt_available"] is True
    assert detail["receipt"]["recovery_id"] == run_id
    assert {event["seq"] for event in detail["events"]}
    assert all("fm2_" not in event["message"] for event in detail["events"])

    receipt = client.get(f"/api/runs/{run_id}/receipt")
    assert receipt.status_code == 200
    assert receipt.headers["content-type"].startswith("application/json")
    assert receipt.json()["final_status"] == "PASS"

    report = client.get(f"/api/runs/{run_id}/report")
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/html")
    assert report.text.startswith("<!doctype html>")
    assert "PASS" in report.text
    assert "Content-Security-Policy" in report.headers

    listing = client.get("/api/runs")
    assert listing.status_code == 200
    assert any(item["id"] == run_id for item in listing.json()["runs"])

    # An idempotent replay returns the same run and a replay header.
    replay = client.post(
        "/api/runs",
        json={"file_id": file_id, "profile_id": "demo_orders", "idempotency_key": "api-key-1"},
    )
    assert replay.status_code == 202
    replay_id = replay.json()["id"]
    again = client.post(
        "/api/runs",
        json={"file_id": file_id, "profile_id": "demo_orders", "idempotency_key": "api-key-1"},
    )
    assert again.status_code == 202
    assert again.json()["id"] == replay_id
    assert again.headers.get("Idempotent-Replay") == "true"


def test_bad_requests_are_rejected_cleanly(client: TestClient) -> None:
    missing = client.post("/api/runs", json={"file_id": "missing", "profile_id": "demo_orders"})
    assert missing.status_code == 404

    unknown_profile = client.post(
        "/api/runs", json={"file_id": "local_abc", "profile_id": "unknown_profile"}
    )
    assert unknown_profile.status_code == 404

    bad_body = client.post("/api/runs", json={"file_id": "", "profile_id": "demo_orders"})
    assert bad_body.status_code == 422

    traversal = client.get("/api/runs/..%2F..%2Fetc")
    assert traversal.status_code == 404

    no_receipt = client.get("/api/runs/rcv_aaaaaaaaaaaa/receipt")
    assert no_receipt.status_code == 404
    no_report = client.get("/api/runs/rcv_aaaaaaaaaaaa/report")
    assert no_report.status_code == 404


def test_receipt_and_report_do_not_contain_secrets(client: TestClient) -> None:
    file_id = _backup_id(client, HEALTHY_FILENAME)
    created = client.post("/api/runs", json={"file_id": file_id, "profile_id": "demo_orders"})
    run_id = created.json()["id"]

    import time

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        detail = client.get(f"/api/runs/{run_id}").json()
        if detail["run"]["verdict"] is not None:
            break
        time.sleep(0.05)
    assert detail["run"]["verdict"] == "PASS"

    for content in (
        detail["receipt"],
        client.get(f"/api/runs/{run_id}/report").text,
        json.dumps(detail),
    ):
        text = content if isinstance(content, str) else json.dumps(content)
        assert "fm2_" not in text
        assert "Bearer " not in text
        assert "sprites_management_token" not in text
