from __future__ import annotations

from pathlib import Path

import pytest

from app.models import (
    CheckResult,
    CheckStatus,
    Receipt,
    RunRecord,
    RunStatus,
    SourceArtifact,
    Verdict,
    new_recovery_id,
    utc_now,
)
from app.receipt import render_receipt_json, render_report
from app.redaction import redact, sanitize
from app.store import DuplicateIdempotencyKey, RunStore


def _record(run_id: str = "rcv_aaaaaaaaaaaa", **overrides: object) -> RunRecord:
    data: dict[str, object] = {
        "id": run_id,
        "created_at": "2026-12-30T12:00:00Z",
        "file_id": "file-1",
        "backup_file_id": "file-1",
        "backup_name": "backup.sqlite",
        "profile_id": "demo_orders",
        "runtime_mode": "local",
    }
    data.update(overrides)
    return RunRecord.model_validate(data)


def _check(check_id: str, status: CheckStatus, **overrides: object) -> CheckResult:
    data: dict[str, object] = {
        "id": check_id,
        "name": f"Check {check_id}",
        "category": "database",
        "status": status,
        "expected": "expected value",
        "observed": "observed value",
    }
    data.update(overrides)
    return CheckResult.model_validate(data)


def _receipt(**overrides: object) -> Receipt:
    data: dict[str, object] = {
        "recovery_id": "rcv_aaaaaaaaaaaa",
        "generated_at": "2026-12-30T12:00:05Z",
        "final_status": Verdict.PASS,
        "terminal_state": RunStatus.COMPLETED,
        "verdict_stage": RunStatus.VERIFYING,
        "runtime_mode": "local",
        "profile_id": "demo_orders",
        "profile_version": "1.0.0",
        "profile_title": "Demo Orders application recovery",
        "source": SourceArtifact(
            file_id="file-1",
            filename="backup.sqlite",
            size_bytes=24576,
            sha256="a" * 64,
            modified_at="2026-12-30T11:00:00Z",
        ),
        "started_at": "2026-12-30T12:00:00Z",
        "ended_at": "2026-12-30T12:00:05Z",
        "duration_ms": 5000,
        "worker_version": "1.0.0",
        "worker_duration_ms": 100,
        "checks": [
            _check("sqlite_integrity_check", CheckStatus.PASSED),
            _check("app_orders_summary_read", CheckStatus.PASSED, category="application"),
        ],
        "limitations": ["Synthetic limitation for tests."],
        "timeline": [
            {
                "seq": 1,
                "stage": "PENDING",
                "message": "Queued",
                "level": "info",
                "created_at": "2026-12-30T12:00:00Z",
            }
        ],
    }
    data.update(overrides)
    return Receipt.model_validate(data)


def test_run_store_roundtrip_update_and_list(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "state.db")
    store.initialize()
    first = _record("rcv_aaaaaaaaaaaa")
    second = _record(
        "rcv_bbbbbbbbbbbb",
        created_at="2026-12-30T12:01:00Z",
        status=RunStatus.INCOMPLETE,
        verdict=Verdict.INCOMPLETE,
    )
    store.create_run(first)
    store.create_run(second)

    loaded = store.get_run(first.id)
    assert loaded is not None
    assert loaded.status is RunStatus.PENDING
    assert loaded.backup_name == "backup.sqlite"

    updated = store.update_run(first.id, status=RunStatus.FETCHING, backup_sha256="b" * 64)
    assert updated.status is RunStatus.FETCHING
    assert updated.backup_sha256 == "b" * 64

    runs = store.list_runs()
    assert [run.id for run in runs] == [second.id, first.id]
    assert [run.id for run in store.list_runs(limit=1)] == [second.id]
    assert store.get_run("rcv_missing00000") is None
    assert store.count_runs_created_since("2026-12-30T12:01:00Z") == 1
    assert store.count_active_runs() == 1


def test_run_store_rejects_unknown_update_fields(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "state.db")
    store.initialize()
    store.create_run(_record())
    with pytest.raises(ValueError, match="Cannot update run fields"):
        store.update_run("rcv_aaaaaaaaaaaa", id="rcv_hacked000000")
    with pytest.raises(ValueError, match="Cannot update run fields"):
        store.update_run("rcv_aaaaaaaaaaaa", status="BOGUS")
    with pytest.raises(KeyError):
        store.update_run("rcv_missing00000", status=RunStatus.FETCHING)


def test_public_demo_state_requires_an_empty_dedicated_database(tmp_path: Path) -> None:
    clean_store = RunStore(tmp_path / "clean.db")
    clean_store.initialize()
    clean_store.activate_public_demo()
    clean_store.activate_public_demo()

    reused_store = RunStore(tmp_path / "reused.db")
    reused_store.initialize()
    reused_store.create_run(_record())
    with pytest.raises(RuntimeError, match="dedicated empty public-demo state database"):
        reused_store.activate_public_demo()


def test_run_store_idempotency_key_is_unique(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "state.db")
    store.initialize()
    store.create_run(_record("rcv_aaaaaaaaaaaa", idempotency_key="key-1"))
    assert store.find_by_idempotency_key("key-1") is not None
    with pytest.raises(DuplicateIdempotencyKey):
        store.create_run(_record("rcv_bbbbbbbbbbbb", idempotency_key="key-1"))
    # Runs without a key do not collide.
    store.create_run(_record("rcv_cccccccccccc"))
    store.create_run(_record("rcv_dddddddddddd"))
    assert len(store.list_runs()) == 3


def test_run_events_are_ordered_redacted_and_bounded(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "state.db")
    store.initialize()
    store.create_run(_record())
    first = store.add_event("rcv_aaaaaaaaaaaa", "PENDING", "Queued with Bearer abc.def.ghi")
    second = store.add_event(
        "rcv_aaaaaaaaaaaa",
        "FETCHING",
        f"Token fm2_secret_value_123 leaked and long message {'x' * 1200}",
        level="error",
    )
    third = store.add_event("rcv_aaaaaaaaaaaa", "STAGING", "ok", level="not-a-level")
    events = store.list_events("rcv_aaaaaaaaaaaa")
    assert [event.seq for event in events] == [1, 2, 3]
    assert "abc.def.ghi" not in first.message
    assert "[redacted]" in first.message
    assert "fm2_secret_value_123" not in second.message
    assert len(second.message) <= 1000
    assert second.level == "error"
    assert third.level == "info"


def test_recover_interrupted_runs_marks_only_active_runs(tmp_path: Path) -> None:
    store = RunStore(tmp_path / "state.db")
    store.initialize()
    active = _record(
        "rcv_aaaaaaaaaaaa",
        status=RunStatus.VERIFYING,
        started_at="2026-12-30T12:00:00Z",
        recovery_sprite_name="bc-recovery-rcv_aaaaaaaaaaaa",
    )
    terminal = _record(
        "rcv_bbbbbbbbbbbb",
        status=RunStatus.COMPLETED,
        verdict=Verdict.PASS,
        created_at="2026-12-30T12:01:00Z",
        started_at="2026-12-30T12:01:00Z",
        finished_at="2026-12-30T12:01:05Z",
    )
    store.create_run(active)
    store.create_run(terminal)

    recovered = store.recover_interrupted_runs()
    assert recovered == [active.id]
    loaded = store.get_run(active.id)
    assert loaded is not None
    assert loaded.status is RunStatus.INCOMPLETE
    assert loaded.verdict is Verdict.INCOMPLETE
    assert loaded.verdict_stage is RunStatus.VERIFYING
    assert loaded.error is not None
    assert "restarted" in loaded.error
    assert "bc-recovery-rcv_aaaaaaaaaaaa" in loaded.error
    assert loaded.finished_at is not None
    assert loaded.duration_ms is not None and loaded.duration_ms >= 0

    events = store.list_events(active.id)
    assert len(events) == 1
    assert events[0].stage == "INCOMPLETE"
    assert events[0].level == "error"

    unchanged = store.get_run(terminal.id)
    assert unchanged is not None
    assert unchanged.status is RunStatus.COMPLETED
    assert unchanged.verdict is Verdict.PASS
    assert store.recover_interrupted_runs() == []


def test_new_recovery_id_format() -> None:
    first = new_recovery_id()
    second = new_recovery_id()
    assert first.startswith("rcv_") and len(first) == 16
    assert first != second


def test_redaction_helpers() -> None:
    text = "auth=Bearer abc.def-123 token=fm2_abcdef_123456 tail"
    cleaned = redact(text)
    assert "abc.def-123" not in cleaned
    assert "fm2_abcdef_123456" not in cleaned
    assert cleaned.count("[redacted]") == 2
    assert len(sanitize("word " * 500, 80)) == 80
    assert sanitize("a\n b\tc") == "a b c"
    # A normal UUID or hash is not treated as a secret.
    assert redact("sha=abc123def456") == "sha=abc123def456"


def test_receipt_json_is_deterministic_and_report_contains_evidence() -> None:
    receipt = _receipt()
    first = render_receipt_json(receipt)
    second = render_receipt_json(_receipt())
    assert first == second
    assert first.endswith("\n")
    assert '"final_status": "PASS"' in first

    report = render_report(receipt)
    assert report == render_report(_receipt())
    assert report.startswith("<!doctype html>")
    assert "<title>BackCheck report — rcv_aaaaaaaaaaaa — PASS</title>" in report
    assert "<h1>PASS</h1>" in report
    assert "All 2 required checks passed" in report
    assert "sqlite_integrity_check" in report
    assert "app_orders_summary_read" in report
    assert "Synthetic limitation for tests." in report
    assert "No AI model influenced the verdict." in report
    assert "<td>1</td><td>2026-12-30T12:00:00Z</td><td>PENDING</td>" in report
    assert "Queued" in report


def test_report_shows_failure_and_skipped_checks_clearly() -> None:
    receipt = _receipt(
        final_status=Verdict.FAIL,
        terminal_state=RunStatus.FAILED,
        checks=[
            _check(
                "sqlite_integrity_check",
                CheckStatus.FAILED,
                observed="DatabaseError: database disk image is malformed",
                error="DatabaseError: database disk image is malformed",
            ),
            _check(
                "required_tables",
                CheckStatus.SKIPPED,
                observed="Not run: sqlite_integrity_check failed",
            ),
        ],
    )
    report = render_report(receipt)
    assert "<h1>FAIL</h1>" in report
    assert "1 of 2 required checks failed" in report
    assert "First failure: <code>sqlite_integrity_check</code>" in report
    assert "database disk image is malformed" in report
    assert "Not run: sqlite_integrity_check failed" in report
    assert 'class="pill pill-failed">failed</span>' in report
    assert 'class="pill pill-skipped">skipped</span>' in report


def test_report_renders_incomplete_unsupported_and_escapes_html() -> None:
    incomplete = _receipt(
        final_status=Verdict.INCOMPLETE,
        terminal_state=RunStatus.INCOMPLETE,
        error="Source changed <script>alert(1)</script> | stale",
        checks=[_check("sqlite_readonly_open", CheckStatus.SKIPPED)],
    )
    incomplete_report = render_report(incomplete)
    assert "<h1>INCOMPLETE</h1>" in incomplete_report
    assert "Verification did not complete" in incomplete_report
    assert "<script>alert(1)</script>" not in incomplete_report
    assert "&lt;script&gt;alert(1)&lt;/script&gt; | stale" in incomplete_report

    unsupported = _receipt(
        final_status=Verdict.UNSUPPORTED,
        terminal_state=RunStatus.UNSUPPORTED,
        error="Unsupported file extension .txt",
        source=None,
        checks=[],
        source_verification=None,
    )
    unsupported_report = render_report(unsupported)
    assert "<h1>UNSUPPORTED</h1>" in unsupported_report
    assert "unsupported" in unsupported_report.lower()
    assert "No supported backup artifact was fetched." in unsupported_report
    assert "No checks were executed." in unsupported_report
    # The receipt generated_at timestamp comes from the provided model only.
    assert "2026-12-30T12:00:05Z" in unsupported_report
    assert str(utc_now().year) in unsupported_report or "2026" in unsupported_report
