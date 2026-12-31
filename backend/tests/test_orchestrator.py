from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from app.box import BoxUnavailableError, BoxUploadResult, LocalBoxClient
from app.fixtures import (
    CORRUPTED_FILENAME,
    HEALTHY_FILENAME,
    INCOMPLETE_FILENAME,
    local_workspace_paths,
    seed_local_box,
)
from app.models import CleanupOutcome, CleanupStatus, RunCreateRequest, RunStatus, Verdict
from app.orchestrator import Orchestrator
from app.profiles import ProfileRegistry
from app.receipt import receipt_filename, report_filename
from app.runtime import LocalRuntime, RecoveryEnvironment
from app.store import RunStore
from tests.conftest import make_settings


@pytest.fixture()
def services(tmp_path: Path):
    settings = make_settings(tmp_path)
    settings.ensure_data_dirs()
    seed_local_box(settings.backcheck_local_box_dir, settings)
    registry = ProfileRegistry(settings.profiles_dir)
    store = RunStore(settings.backcheck_state_db)
    store.initialize()
    box = LocalBoxClient(settings.backcheck_local_box_dir, settings)
    runtime = LocalRuntime(settings)
    orchestrator = Orchestrator(
        settings=settings, store=store, box=box, runtime=runtime, registry=registry
    )
    return settings, store, box, orchestrator


async def _file_id(box: LocalBoxClient, name: str) -> str:
    for item in await box.list_backups():
        if item.name == name:
            return item.file_id
    raise AssertionError(f"Fixture {name} was not seeded")


async def _submit_and_wait(orchestrator: Orchestrator, file_id: str, *, key: str | None = None):
    record, reused = await orchestrator.submit(
        RunCreateRequest(file_id=file_id, profile_id="demo_orders", idempotency_key=key)
    )
    assert reused is False
    await orchestrator.wait_for_idle()
    reloaded = orchestrator.store.get_run(record.id)
    assert reloaded is not None
    return reloaded


async def test_three_fixtures_produce_pass_fail_fail_with_evidence(services) -> None:
    settings, store, box, orchestrator = services
    backups_dir, receipts_dir = local_workspace_paths(settings.backcheck_local_box_dir, settings)

    expected = [
        (HEALTHY_FILENAME, Verdict.PASS, RunStatus.COMPLETED),
        (CORRUPTED_FILENAME, Verdict.FAIL, RunStatus.FAILED),
        (INCOMPLETE_FILENAME, Verdict.FAIL, RunStatus.FAILED),
    ]
    records = []
    for name, _verdict, _status in expected:
        record = await _submit_and_wait(orchestrator, await _file_id(box, name))
        records.append(store.get_run(record.id))

    for record, (name, verdict, status) in zip(records, expected, strict=True):
        assert record is not None
        assert record.backup_name == name
        assert record.verdict is verdict
        assert record.status is status
        assert record.started_at is not None
        assert record.finished_at is not None
        assert record.duration_ms is not None
        assert record.error is None
        assert record.receipt_json is not None
        assert record.delivery_status == "uploaded"
        assert record.receipt_file_name == receipt_filename(record.id)
        assert record.report_file_name == report_filename(record.id)
        assert record.recovery_sprite_name == f"local-{record.id}"

        receipt = json.loads(record.receipt_json)
        assert receipt["final_status"] == verdict.value
        assert receipt["terminal_state"] == status.value
        assert receipt["source"]["filename"] == name
        assert receipt["source_verification"]["unchanged"] is True
        assert receipt["cleanup"]["status"] == "passed"
        assert receipt["runtime_mode"] == "local"
        assert receipt["limitations"]
        assert receipt["checks"]
        assert receipt["timeline"]

        source_bytes = (backups_dir / name).read_bytes()
        assert receipt["source"]["sha256"] == hashlib.sha256(source_bytes).hexdigest()
        assert receipt["source"]["size_bytes"] == len(source_bytes)

        events = store.list_events(record.id)
        assert [event.seq for event in events] == list(range(1, len(events) + 1))
        stages = [event.stage for event in events]
        assert stages[:2] == ["PENDING", "FETCHING"]
        assert "UPLOADING" in stages
        assert stages[-1] == status.value

    healthy_receipt = json.loads(records[0].receipt_json or "{}")
    assert all(check["status"] == "passed" for check in healthy_receipt["checks"])
    assert all(check["required"] for check in healthy_receipt["checks"])
    assert healthy_receipt["application_startup"]["status"] == "passed"

    corrupted_receipt = json.loads(records[1].receipt_json or "{}")
    integrity = next(
        check for check in corrupted_receipt["checks"] if check["id"] == "sqlite_integrity_check"
    )
    assert integrity["status"] == "failed"
    assert "malformed" in integrity["observed"]
    assert any(check["status"] == "skipped" for check in corrupted_receipt["checks"])

    incomplete_receipt = json.loads(records[2].receipt_json or "{}")
    app_check = next(
        check for check in incomplete_receipt["checks"] if check["id"] == "app_orders_summary_read"
    )
    assert app_check["status"] == "failed"
    assert "expected 3" in app_check["observed"]
    assert "observed 2" in app_check["observed"]

    # Every run uploads both artifacts to the receipts folder with deterministic names.
    uploaded = sorted(path.name for path in receipts_dir.iterdir() if path.is_file())
    assert uploaded == sorted(
        [receipt_filename(record.id) for record in records if record is not None]
        + [report_filename(record.id) for record in records if record is not None]
    )
    for path in receipts_dir.iterdir():
        if path.name.endswith(".json"):
            payload = json.loads(path.read_text(encoding="utf-8"))
            assert payload["recovery_id"] in {record.id for record in records if record}
        if path.name.endswith(".html"):
            assert path.read_text(encoding="utf-8").startswith("<!doctype html>")

    # The disposable runtime directory is removed, and the staging copy is gone.
    assert not list(settings.backcheck_staging_dir.glob("bc-*"))
    assert not list(settings.backcheck_staging_dir.glob("rcv_*"))


async def test_cleanup_failure_downgrades_healthy_run_to_incomplete(services) -> None:
    settings, _store, box, orchestrator = services

    class CleanupFailsRuntime(LocalRuntime):
        async def destroy(self, env: RecoveryEnvironment) -> CleanupOutcome:
            return CleanupOutcome(
                status=CleanupStatus.FAILED,
                strategy="remove_local_directory",
                resource_name=env.name,
                error="simulated cleanup failure",
            )

    orchestrator.runtime = CleanupFailsRuntime(settings)
    record = await _submit_and_wait(orchestrator, await _file_id(box, HEALTHY_FILENAME))

    assert record.verdict is Verdict.INCOMPLETE
    assert record.status is RunStatus.INCOMPLETE
    assert "cleanup could not be verified" in (record.error or "").lower()
    assert record.receipt_json is not None
    receipt = json.loads(record.receipt_json)
    assert receipt["final_status"] == Verdict.INCOMPLETE.value
    assert receipt["cleanup"]["status"] == CleanupStatus.FAILED.value
    assert receipt["cleanup"]["error"] == "simulated cleanup failure"

    failed_record = await _submit_and_wait(orchestrator, await _file_id(box, CORRUPTED_FILENAME))
    assert failed_record.verdict is Verdict.FAIL
    assert failed_record.status is RunStatus.FAILED
    assert failed_record.receipt_json is not None
    failed_receipt = json.loads(failed_record.receipt_json)
    assert failed_receipt["final_status"] == Verdict.FAIL.value
    assert failed_receipt["cleanup"]["status"] == CleanupStatus.FAILED.value
    assert any(
        event["level"] == "warning" and "cleanup failed" in event["message"].lower()
        for event in failed_receipt["timeline"]
    )


async def test_idempotency_key_returns_the_original_run(services) -> None:
    _, store, box, orchestrator = services
    file_id = await _file_id(box, HEALTHY_FILENAME)
    first = await _submit_and_wait(orchestrator, file_id, key="demo-key-1")
    second, reused = await orchestrator.submit(
        RunCreateRequest(file_id=file_id, profile_id="demo_orders", idempotency_key="demo-key-1")
    )
    assert reused is True
    assert second.id == first.id
    assert len(store.list_runs()) == 1


async def test_unsupported_backup_is_rejected_without_provisioning(services) -> None:
    settings, store, box, orchestrator = services
    backups_dir, _ = local_workspace_paths(settings.backcheck_local_box_dir, settings)
    source = backups_dir / "not_a_database.txt"
    source.write_text("this is not sqlite", encoding="utf-8")
    record = await _submit_and_wait(orchestrator, await _file_id(box, source.name))
    loaded = store.get_run(record.id)
    assert loaded is not None
    record = loaded
    assert record.verdict is Verdict.UNSUPPORTED
    assert record.status is RunStatus.UNSUPPORTED
    assert record.error is not None and "extension" in record.error.lower()
    assert record.receipt_json is not None
    assert record.recovery_sprite_name is None
    receipt = json.loads(record.receipt_json)
    assert receipt["source"] is None
    assert receipt["checks"] == []
    assert receipt["cleanup"]["status"] == "not_required"
    assert record.delivery_status == "uploaded"


async def test_partial_delivery_rewrites_uploaded_report_to_incomplete(services) -> None:
    settings, _store, _box, orchestrator = services
    report_uploaded = False

    class ReceiptUploadFailsOnce(LocalBoxClient):
        async def upload_receipt(
            self, name: str, content: bytes, *, content_type: str
        ) -> BoxUploadResult:
            nonlocal report_uploaded
            if content_type == "application/json":
                raise BoxUnavailableError("receipt upload unavailable")
            result = await super().upload_receipt(name, content, content_type=content_type)
            report_uploaded = True
            return result

    box = ReceiptUploadFailsOnce(settings.backcheck_local_box_dir, settings)
    orchestrator.box = box
    file_id = await _file_id(box, HEALTHY_FILENAME)
    record = await _submit_and_wait(orchestrator, file_id)

    assert report_uploaded is True
    assert record.verdict is Verdict.INCOMPLETE
    assert record.status is RunStatus.INCOMPLETE
    assert record.delivery_status == "partial"
    assert "receipt: receipt upload unavailable" in (record.delivery_error or "")
    assert record.receipt_json is not None
    assert json.loads(record.receipt_json)["final_status"] == Verdict.INCOMPLETE.value

    _, receipts_dir = local_workspace_paths(settings.backcheck_local_box_dir, settings)
    report_path = receipts_dir / report_filename(record.id)
    report_html = report_path.read_text(encoding="utf-8")
    assert "<h1>INCOMPLETE</h1>" in report_html
    assert "receipt upload unavailable" in report_html


async def test_failed_report_rewrite_records_delivery_warning(services) -> None:
    settings, _store, _box, orchestrator = services

    class ReportRewriteFails(LocalBoxClient):
        async def upload_receipt(
            self, name: str, content: bytes, *, content_type: str
        ) -> BoxUploadResult:
            if content_type == "application/json":
                raise BoxUnavailableError("receipt upload unavailable")
            return await super().upload_receipt(name, content, content_type=content_type)

        async def replace_file(
            self, file_id: str, name: str, content: bytes, *, content_type: str
        ) -> BoxUploadResult:
            if content_type.startswith("text/html"):
                raise BoxUnavailableError("report replacement unavailable")
            return await super().replace_file(file_id, name, content, content_type=content_type)

    box = ReportRewriteFails(settings.backcheck_local_box_dir, settings)
    orchestrator.box = box
    record = await _submit_and_wait(orchestrator, await _file_id(box, HEALTHY_FILENAME))

    assert record.verdict is Verdict.INCOMPLETE
    assert record.delivery_status == "partial"
    assert "receipt upload unavailable" in (record.delivery_error or "")
    assert "report replacement unavailable" in (record.delivery_error or "")
    assert record.receipt_json is not None
    assert json.loads(record.receipt_json)["final_status"] == Verdict.INCOMPLETE.value

    _, receipts_dir = local_workspace_paths(settings.backcheck_local_box_dir, settings)
    report_path = receipts_dir / report_filename(record.id)
    assert "<h1>PASS</h1>" in report_path.read_text(encoding="utf-8")


async def test_unknown_profile_and_missing_file_are_rejected(services) -> None:
    _, store, box, orchestrator = services
    with pytest.raises(Exception) as error:
        await orchestrator.submit(RunCreateRequest(file_id="missing", profile_id="demo_orders"))
    assert getattr(error.value, "status_code", None) == 404
    with pytest.raises(Exception) as error:
        await orchestrator.submit(
            RunCreateRequest(
                file_id=await _file_id(box, HEALTHY_FILENAME), profile_id="unknown_profile"
            )
        )
    assert getattr(error.value, "status_code", None) == 404
    assert len(store.list_runs()) == 0
