import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from app.config import BACKEND_ROOT
from app.fixtures import (
    CORRUPTED_FILENAME,
    HEALTHY_FILENAME,
    INCOMPLETE_FILENAME,
    create_fixture_files,
    write_corrupted_database,
    write_healthy_database,
    write_incomplete_database,
)
from app.models import CheckStatus, Verdict, WorkerEvidence
from app.verdict import compute_verdict

WORKER_PATH = BACKEND_ROOT / "app" / "worker" / "worker.py"
PROFILE_PATH = BACKEND_ROOT / "profiles" / "demo_orders.v1.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_worker(
    backup: Path, tmp_path: Path, run_name: str
) -> tuple[subprocess.CompletedProcess[str], dict]:
    work_dir = tmp_path / f"work-{run_name}"
    out_path = work_dir / "evidence.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(WORKER_PATH),
            "--backup",
            str(backup),
            "--profile",
            str(PROFILE_PATH),
            "--out",
            str(out_path),
            "--work-dir",
            str(work_dir),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    evidence = json.loads(out_path.read_text(encoding="utf-8"))
    return completed, evidence


def _checks(evidence: dict) -> dict[str, dict]:
    return {check["id"]: check for check in evidence["checks"]}


@pytest.fixture()
def fixtures(tmp_path: Path) -> dict[str, Path]:
    return create_fixture_files(tmp_path / "fixtures")


def test_fixture_creation_is_deterministic(tmp_path: Path) -> None:
    first = create_fixture_files(tmp_path / "a")
    second = create_fixture_files(tmp_path / "b")
    assert first["healthy"].read_bytes() == second["healthy"].read_bytes()
    assert first["incomplete"].read_bytes() == second["incomplete"].read_bytes()
    assert first["corrupted"].read_bytes() == second["corrupted"].read_bytes()


def test_healthy_fixture_integrity_and_rows(tmp_path: Path) -> None:
    path = write_healthy_database(tmp_path / HEALTHY_FILENAME)
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT COUNT(*) FROM orders").fetchone() == (3,)
        assert connection.execute("SELECT SUM(total_cents) FROM orders").fetchone() == (249700,)
    finally:
        connection.close()


def test_incomplete_fixture_is_valid_sqlite_but_missing_an_order(tmp_path: Path) -> None:
    path = write_incomplete_database(tmp_path / INCOMPLETE_FILENAME)
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute("SELECT COUNT(*) FROM orders").fetchone() == (2,)
        assert connection.execute("SELECT SUM(total_cents) FROM orders").fetchone() == (179800,)
    finally:
        connection.close()


def test_corrupted_fixture_opens_schema_but_integrity_check_raises_actual_error(
    tmp_path: Path,
) -> None:
    path = write_corrupted_database(tmp_path / CORRUPTED_FILENAME)
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        schema_row = connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
        assert schema_row is not None and schema_row[0] >= 3
        with pytest.raises(sqlite3.DatabaseError, match="database disk image is malformed"):
            connection.execute("PRAGMA integrity_check").fetchall()
    finally:
        connection.close()


def test_worker_healthy_fixture_passes(fixtures: dict[str, Path], tmp_path: Path) -> None:
    backup = fixtures["healthy"]
    before_hash = _sha256(backup)
    before_bytes = backup.read_bytes()
    completed, raw = _run_worker(backup, tmp_path, "healthy")
    assert completed.returncode == 0, completed.stderr
    evidence = WorkerEvidence.model_validate(raw)
    checks = _checks(raw)
    assert evidence.restore.status is CheckStatus.PASSED
    assert evidence.restore.source_sha256 == before_hash
    assert evidence.restore.restored_sha256 == before_hash
    assert evidence.application.startup.status is CheckStatus.PASSED
    assert len(evidence.checks) == 13
    assert all(check.status is CheckStatus.PASSED for check in evidence.checks)
    assert set(checks) >= {
        "sqlite_readonly_open",
        "sqlite_integrity_check",
        "sqlite_foreign_key_check",
        "required_tables",
        "required_columns",
        "min_row_counts",
        "data_invariant_positive_order_totals",
        "data_invariant_order_totals_match_items",
        "demo_query_orders_summary",
        "demo_query_order_references",
        "app_startup",
        "app_health_endpoint",
        "app_orders_summary_read",
    }
    assert compute_verdict(evidence.checks) is Verdict.PASS
    assert _sha256(backup) == before_hash
    assert backup.read_bytes() == before_bytes


def test_worker_corrupted_fixture_fails_with_real_sqlite_error(
    fixtures: dict[str, Path], tmp_path: Path
) -> None:
    completed, raw = _run_worker(fixtures["corrupted"], tmp_path, "corrupted")
    assert completed.returncode == 0, completed.stderr
    evidence = WorkerEvidence.model_validate(raw)
    checks = _checks(raw)
    assert checks["sqlite_readonly_open"]["status"] == "passed"
    integrity = checks["sqlite_integrity_check"]
    assert integrity["status"] == "failed"
    assert "database disk image is malformed" in integrity["observed"]
    assert "DatabaseError" in (integrity["error"] or "")
    assert checks["app_startup"]["status"] == "skipped"
    assert checks["app_orders_summary_read"]["status"] == "skipped"
    assert evidence.application.startup.status is CheckStatus.SKIPPED
    assert compute_verdict(evidence.checks) is Verdict.FAIL


def test_worker_incomplete_fixture_fails_exact_app_assertion(
    fixtures: dict[str, Path], tmp_path: Path
) -> None:
    completed, raw = _run_worker(fixtures["incomplete"], tmp_path, "incomplete")
    assert completed.returncode == 0, completed.stderr
    evidence = WorkerEvidence.model_validate(raw)
    checks = _checks(raw)
    db_checks = [check for check in raw["checks"] if check["category"] == "database"]
    assert db_checks and all(check["status"] == "passed" for check in db_checks)
    assert checks["app_startup"]["status"] == "passed"
    assert checks["app_health_endpoint"]["status"] == "passed"
    summary = checks["app_orders_summary_read"]
    assert summary["status"] == "failed"
    assert "order_count expected 3, observed 2" in summary["observed"]
    assert "total_cents expected 249700, observed 179800" in summary["observed"]
    assert compute_verdict(evidence.checks) is Verdict.FAIL


def test_worker_missing_backup_writes_incomplete_evidence(tmp_path: Path) -> None:
    completed, raw = _run_worker(tmp_path / "missing.sqlite", tmp_path, "missing")
    assert completed.returncode == 0, completed.stderr
    evidence = WorkerEvidence.model_validate(raw)
    assert evidence.restore.status is CheckStatus.FAILED
    assert evidence.restore.error
    assert all(check.status is CheckStatus.SKIPPED for check in evidence.checks)
    assert compute_verdict(evidence.checks) is Verdict.INCOMPLETE


def test_worker_rejects_unsupported_app_id(tmp_path: Path) -> None:
    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    profile["application"]["app_id"] = "evil"
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    out_path = tmp_path / "evidence.json"
    completed = subprocess.run(
        [
            sys.executable,
            str(WORKER_PATH),
            "--backup",
            str(tmp_path / "missing.sqlite"),
            "--profile",
            str(profile_path),
            "--out",
            str(out_path),
            "--work-dir",
            str(tmp_path / "work"),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 2
    assert "Unsupported demo app id" in completed.stderr
    assert not out_path.exists()
