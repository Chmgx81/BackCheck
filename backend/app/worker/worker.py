#!/usr/bin/env python3
"""BackCheck recovery worker (standard library only).

Runs inside a disposable recovery environment. It copies the staged backup,
inspects the restored copy read-only, starts the repository-owned Demo Orders
application with a fixed command, performs deterministic checks, and writes a
structured evidence file. It never executes anything found inside the backup
or profile, and it never talks to Box or the Sprites control plane.

Exit code 0 means evidence was written (checks may still have failed).
Exit code 2 means the worker could not produce evidence.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

WORKER_VERSION = "1.0.0"
SUPPORTED_APP_ID = "demo_orders_app"
SUPPORTED_LAUNCH_COMMAND_ID = "demo_orders_app.v1"

CHECK_OPEN = "sqlite_readonly_open"
CHECK_INTEGRITY = "sqlite_integrity_check"
CHECK_FOREIGN_KEYS = "sqlite_foreign_key_check"
CHECK_TABLES = "required_tables"
CHECK_COLUMNS = "required_columns"
CHECK_ROW_COUNTS = "min_row_counts"
CHECK_APP_STARTUP = "app_startup"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _ms_since(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _sanitize_text(value: object, limit: int = 600) -> str:
    cleaned = " ".join(str(value).split())
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def _error_text(exc: BaseException) -> str:
    message = _sanitize_text(str(exc), 500)
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _format_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _json_value_matches(observed: object, expected: str | int | bool) -> bool:
    # bool is a subclass of int in Python, so compare exact types too.
    return type(observed) is type(expected) and observed == expected


def _check_definition(check_id: str, name: str, category: str, expected: str) -> dict[str, Any]:
    return {
        "id": check_id,
        "name": name,
        "category": category,
        "expected": expected,
    }


def build_plan(profile: dict[str, Any]) -> list[dict[str, Any]]:
    database = profile["database"]
    application = profile["application"]
    plan: list[dict[str, Any]] = [
        _check_definition(
            CHECK_OPEN,
            "SQLite database opens read-only and its schema is readable",
            "database",
            "Database opens in read-only mode and sqlite_master can be read",
        ),
        _check_definition(
            CHECK_INTEGRITY,
            "SQLite integrity check",
            "database",
            "PRAGMA integrity_check returns ok",
        ),
        _check_definition(
            CHECK_FOREIGN_KEYS,
            "SQLite foreign key check",
            "database",
            "PRAGMA foreign_key_check returns no violations",
        ),
        _check_definition(
            CHECK_TABLES,
            "Required tables exist",
            "database",
            "Tables present: " + ", ".join(database["required_tables"]),
        ),
        _check_definition(
            CHECK_COLUMNS,
            "Required columns exist",
            "database",
            "Every configured table has its required columns",
        ),
        _check_definition(
            CHECK_ROW_COUNTS,
            "Minimum row counts",
            "database",
            "Each configured minimum row count is met",
        ),
    ]
    for invariant in database["invariants"]:
        plan.append(
            _check_definition(
                f"data_invariant_{invariant['id']}",
                invariant["name"],
                "database",
                f"Result equals {invariant['expected_equals']}",
            )
        )
    for query in database["queries"]:
        plan.append(
            _check_definition(
                f"demo_query_{query['id']}",
                query["name"],
                "database",
                "Read-only query succeeds",
            )
        )
    plan.append(
        _check_definition(
            CHECK_APP_STARTUP,
            "Demo application starts and its health endpoint responds",
            "application",
            (
                "Process starts and GET "
                f"{application['health_path']} returns HTTP 200 within "
                f"{application['startup_timeout_seconds']}s"
            ),
        )
    )
    for app_check in application["checks"]:
        plan.append(
            _check_definition(
                f"app_{app_check['id']}",
                app_check["name"],
                "application",
                (
                    f"GET {app_check['path']} returns HTTP {app_check['expected_status']} "
                    f"with JSON matching {_format_json(app_check['expected_json'])}"
                ),
            )
        )
    return plan


def _initial_results(plan: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        item["id"]: {
            "id": item["id"],
            "name": item["name"],
            "category": item["category"],
            "required": True,
            "status": "skipped",
            "expected": item["expected"],
            "observed": "not run",
            "error": None,
            "duration_ms": 0,
        }
        for item in plan
    }


def _pass(results: dict[str, dict[str, Any]], check_id: str, observed: str, elapsed: int) -> None:
    results[check_id].update(
        {"status": "passed", "observed": observed, "error": None, "duration_ms": elapsed}
    )


def _fail(
    results: dict[str, dict[str, Any]],
    check_id: str,
    observed: str,
    elapsed: int,
    error: str | None = None,
) -> None:
    results[check_id].update(
        {
            "status": "failed",
            "observed": _sanitize_text(observed, 800),
            "error": _sanitize_text(error, 800) if error else None,
            "duration_ms": elapsed,
        }
    )


def _skip_unrun(
    results: dict[str, dict[str, Any]],
    *,
    categories: tuple[str, ...],
    reason: str,
    exclude: tuple[str, ...] = (),
) -> None:
    for check in results.values():
        if (
            check["category"] in categories
            and check["status"] == "skipped"
            and check["observed"] == "not run"
            and check["id"] not in exclude
        ):
            check["observed"] = reason


def _restore_copy(backup_path: Path, restored_path: Path) -> dict[str, Any]:
    started = time.perf_counter()
    source_sha256 = ""
    size_bytes = 0
    try:
        if not backup_path.is_file():
            raise FileNotFoundError("staged backup copy was not found")
        size_bytes = backup_path.stat().st_size
        source_sha256 = _sha256_file(backup_path)
        restored_path.parent.mkdir(parents=True, exist_ok=True)
        if restored_path.exists():
            restored_path.unlink()
        shutil.copyfile(backup_path, restored_path)
        restored_sha256 = _sha256_file(restored_path)
        if restored_sha256 != source_sha256:
            raise OSError("restored copy hash does not match the staged backup")
        os.chmod(restored_path, 0o444)
        return {
            "status": "passed",
            "source_sha256": source_sha256,
            "restored_sha256": restored_sha256,
            "size_bytes": size_bytes,
            "duration_ms": _ms_since(started),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - convert any restore failure to evidence
        try:
            if restored_path.exists():
                restored_path.unlink()
        except OSError:
            pass
        return {
            "status": "failed",
            "source_sha256": source_sha256,
            "restored_sha256": None,
            "size_bytes": size_bytes,
            "duration_ms": _ms_since(started),
            "error": _error_text(exc),
        }


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
    connection = sqlite3.connect(uri, uri=True, timeout=5.0)
    connection.execute("PRAGMA query_only = ON")
    return connection


def _run_database_checks(
    restored_path: Path,
    profile: dict[str, Any],
    results: dict[str, dict[str, Any]],
) -> bool:
    """Run database checks. Returns True only when every database check passed."""
    database = profile["database"]
    connection: sqlite3.Connection | None = None
    try:
        # 1. Read-only open and schema read.
        started = time.perf_counter()
        try:
            connection = _open_readonly(restored_path)
            row = connection.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
            schema_objects = int(row[0]) if row else 0
        except Exception as exc:  # noqa: BLE001
            message = _error_text(exc)
            _fail(results, CHECK_OPEN, message, _ms_since(started), message)
            _skip_unrun(
                results,
                categories=("database", "application"),
                reason="Not run: database could not be opened read-only",
                exclude=(CHECK_OPEN,),
            )
            return False
        _pass(
            results,
            CHECK_OPEN,
            f"Opened read-only; {schema_objects} schema object(s) readable",
            _ms_since(started),
        )

        # 2. integrity_check. This is the gate for structural checks.
        started = time.perf_counter()
        try:
            rows = [str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall()]
            if rows == ["ok"]:
                _pass(results, CHECK_INTEGRITY, "ok", _ms_since(started))
            else:
                observed = "; ".join(rows) if rows else "integrity_check returned no rows"
                _fail(
                    results,
                    CHECK_INTEGRITY,
                    observed,
                    _ms_since(started),
                    "integrity_check reported problems",
                )
        except Exception as exc:  # noqa: BLE001
            message = _error_text(exc)
            _fail(results, CHECK_INTEGRITY, message, _ms_since(started), message)
        if results[CHECK_INTEGRITY]["status"] != "passed":
            _skip_unrun(
                results,
                categories=("database", "application"),
                reason="Not run: sqlite_integrity_check failed",
            )
            return False

        # 3. foreign_key_check. Continue collecting structural evidence.
        started = time.perf_counter()
        try:
            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if not violations:
                _pass(results, CHECK_FOREIGN_KEYS, "No foreign key violations", _ms_since(started))
            else:
                preview = _sanitize_text(str(violations[:5]), 300)
                _fail(
                    results,
                    CHECK_FOREIGN_KEYS,
                    f"{len(violations)} violation(s): {preview}",
                    _ms_since(started),
                    "foreign_key_check reported violations",
                )
        except Exception as exc:  # noqa: BLE001
            message = _error_text(exc)
            _fail(results, CHECK_FOREIGN_KEYS, message, _ms_since(started), message)

        # 4. Required tables.
        started = time.perf_counter()
        try:
            rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            actual_tables = {str(row[0]) for row in rows}
            missing_tables = [
                name for name in database["required_tables"] if name not in actual_tables
            ]
            if missing_tables:
                _fail(
                    results,
                    CHECK_TABLES,
                    "Missing tables: " + ", ".join(missing_tables),
                    _ms_since(started),
                )
            else:
                _pass(
                    results,
                    CHECK_TABLES,
                    "All required tables present: " + ", ".join(database["required_tables"]),
                    _ms_since(started),
                )
        except Exception as exc:  # noqa: BLE001
            message = _error_text(exc)
            _fail(results, CHECK_TABLES, message, _ms_since(started), message)
        if results[CHECK_TABLES]["status"] != "passed":
            _skip_unrun(
                results,
                categories=("database", "application"),
                reason="Not run: required_tables failed",
                exclude=(CHECK_INTEGRITY, CHECK_FOREIGN_KEYS, CHECK_OPEN, CHECK_TABLES),
            )
            return False

        # 5. Required columns.
        started = time.perf_counter()
        missing_columns: list[str] = []
        try:
            for table in database["required_tables"]:
                rows = connection.execute(f'PRAGMA table_info("{table}")').fetchall()
                actual_columns = {str(row[1]) for row in rows}
                for column in database["required_columns"][table]:
                    if column not in actual_columns:
                        missing_columns.append(f"{table}.{column}")
            if missing_columns:
                _fail(
                    results,
                    CHECK_COLUMNS,
                    "Missing columns: " + ", ".join(missing_columns),
                    _ms_since(started),
                )
            else:
                _pass(
                    results,
                    CHECK_COLUMNS,
                    "All required columns present",
                    _ms_since(started),
                )
        except Exception as exc:  # noqa: BLE001
            message = _error_text(exc)
            _fail(results, CHECK_COLUMNS, message, _ms_since(started), message)
            if not missing_columns:
                missing_columns = ["<sqlite error>"]
        if results[CHECK_COLUMNS]["status"] != "passed":
            _skip_unrun(
                results,
                categories=("database", "application"),
                reason="Not run: required_columns failed",
                exclude=(
                    CHECK_INTEGRITY,
                    CHECK_FOREIGN_KEYS,
                    CHECK_OPEN,
                    CHECK_TABLES,
                    CHECK_COLUMNS,
                ),
            )
            return False

        # 6. Minimum row counts.
        started = time.perf_counter()
        count_failures: list[str] = []
        count_observations: list[str] = []
        try:
            for table, minimum in database["min_row_counts"].items():
                row = connection.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
                count = int(row[0]) if row else 0
                count_observations.append(f"{table}={count} (min {minimum})")
                if count < minimum:
                    count_failures.append(f"{table} expected >= {minimum}, observed {count}")
            if count_failures:
                _fail(
                    results,
                    CHECK_ROW_COUNTS,
                    "; ".join(count_failures),
                    _ms_since(started),
                )
            else:
                _pass(
                    results,
                    CHECK_ROW_COUNTS,
                    ", ".join(count_observations) or "No minimum row counts configured",
                    _ms_since(started),
                )
        except Exception as exc:  # noqa: BLE001
            message = _error_text(exc)
            _fail(results, CHECK_ROW_COUNTS, message, _ms_since(started), message)

        # 7. Data invariants (each is its own check).
        for invariant in database["invariants"]:
            check_id = f"data_invariant_{invariant['id']}"
            expected = int(invariant["expected_equals"])
            started = time.perf_counter()
            try:
                row = connection.execute(invariant["sql"]).fetchone()
                if row is None or len(row) != 1:
                    raise sqlite3.DatabaseError("invariant query must return one scalar value")
                value = row[0]
                if isinstance(value, bool) or not isinstance(value, int):
                    raise sqlite3.DatabaseError("invariant query must return an integer")
                if value == expected:
                    _pass(results, check_id, str(value), _ms_since(started))
                else:
                    _fail(
                        results,
                        check_id,
                        f"Expected {expected}, observed {value}",
                        _ms_since(started),
                    )
            except Exception as exc:  # noqa: BLE001
                message = _error_text(exc)
                _fail(results, check_id, message, _ms_since(started), message)

        # 8. Queries used by the demo application.
        for query in database["queries"]:
            check_id = f"demo_query_{query['id']}"
            started = time.perf_counter()
            try:
                rows = connection.execute(query["sql"]).fetchall()
                _pass(
                    results,
                    check_id,
                    f"Query succeeded; {len(rows)} row(s) returned",
                    _ms_since(started),
                )
            except Exception as exc:  # noqa: BLE001
                message = _error_text(exc)
                _fail(results, check_id, message, _ms_since(started), message)

        database_failed = any(
            check["category"] == "database" and check["status"] != "passed"
            for check in results.values()
        )
        if database_failed:
            _skip_unrun(
                results,
                categories=("application",),
                reason="Not run: database checks failed",
            )
            return False
        return True
    finally:
        if connection is not None:
            connection.close()


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_get_json(port: int, path: str, timeout: float) -> tuple[int | None, Any, str | None]:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={"Accept": "application/json", "User-Agent": "backcheck-worker/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            raw = response.read(65536)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(65536)
        except Exception:  # noqa: BLE001
            raw = b""
        status = int(exc.code)
    except Exception as exc:  # noqa: BLE001 - network errors become check evidence
        return None, None, _error_text(exc)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return status, None, f"Response was not valid JSON: {_sanitize_text(exc, 200)}"
    return status, payload, None


def _read_tail(path: Path, limit: int = 600) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    text = _sanitize_text(data.decode("utf-8", errors="replace"), limit)
    return text or None


def _run_application_checks(
    restored_path: Path,
    demo_app_path: Path,
    work_dir: Path,
    profile: dict[str, Any],
    results: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    application = profile["application"]
    app_check_ids = [f"app_{check['id']}" for check in application["checks"]]
    stderr_path = work_dir / "demo_app.stderr"
    startup: dict[str, Any] = {
        "command_id": application["launch_command_id"],
        "status": "skipped",
        "exit_code": None,
        "health_status": None,
        "duration_ms": 0,
        "error": None,
        "stderr_tail": None,
    }
    evidence: dict[str, Any] = {
        "startup": startup,
        "stopped_cleanly": True,
        "shutdown_error": None,
    }
    process: subprocess.Popen[bytes] | None = None
    stderr_handle = None
    timed_out = False

    def fail_startup_and_skip_app(reason: str) -> None:
        _skip_unrun(
            results,
            categories=("application",),
            reason=reason,
            exclude=(CHECK_APP_STARTUP,),
        )

    try:
        port = _find_free_port()
        stderr_handle = stderr_path.open("wb")
        process = subprocess.Popen(  # noqa: S603 - fixed reviewed argv, no shell
            [
                sys.executable,
                str(demo_app_path),
                "--db",
                str(restored_path),
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            cwd=str(work_dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=stderr_handle,
        )
    except Exception as exc:  # noqa: BLE001
        message = _error_text(exc)
        startup.update({"status": "failed", "error": message})
        _fail(results, CHECK_APP_STARTUP, message, 0, message)
        fail_startup_and_skip_app("Not run: application could not be started")
        if stderr_handle is not None:
            stderr_handle.close()
        return evidence

    started = time.monotonic()
    startup_seconds = float(application["startup_timeout_seconds"])
    deadline = started + startup_seconds
    health_path = application["health_path"]
    ready = False
    last_health_status: int | None = None
    last_poll_error: str | None = None
    early_exit_code: int | None = None
    try:
        while time.monotonic() < deadline:
            exit_code = process.poll()
            if exit_code is not None:
                early_exit_code = exit_code
                break
            remaining = max(0.1, deadline - time.monotonic())
            status, _payload, poll_error = _http_get_json(
                port, health_path, timeout=min(1.0, remaining)
            )
            if status is not None:
                last_health_status = status
                if status == 200:
                    ready = True
                    break
            elif poll_error:
                last_poll_error = poll_error
            time.sleep(0.1)

        startup_elapsed = int((time.monotonic() - started) * 1000)
        if not ready:
            timed_out = time.monotonic() >= deadline
            if early_exit_code is not None:
                reason = f"Application exited early with exit code {early_exit_code}"
            elif timed_out:
                reason = (
                    f"Application did not become healthy within {startup_seconds:g}s "
                    f"(last health status: {last_health_status or 'no response'})"
                )
            else:
                reason = last_poll_error or "Application did not become healthy"
            startup.update(
                {
                    "status": "failed",
                    "exit_code": early_exit_code,
                    "health_status": last_health_status,
                    "duration_ms": startup_elapsed,
                    "error": _sanitize_text(reason, 600),
                }
            )
            _fail(results, CHECK_APP_STARTUP, reason, startup_elapsed, reason)
            fail_startup_and_skip_app("Not run: application did not become healthy")
            return evidence

        startup.update(
            {
                "status": "passed",
                "exit_code": None,
                "health_status": last_health_status,
                "duration_ms": startup_elapsed,
                "error": None,
            }
        )
        _pass(
            results,
            CHECK_APP_STARTUP,
            (
                f"Process started (pid {process.pid}); GET {health_path} returned "
                f"HTTP 200 in {startup_elapsed} ms"
            ),
            startup_elapsed,
        )

        request_timeout = float(application["request_timeout_seconds"])
        for app_check in application["checks"]:
            check_id = f"app_{app_check['id']}"
            started_check = time.perf_counter()
            try:
                status, payload, request_error = _http_get_json(
                    port, app_check["path"], timeout=request_timeout
                )
                expected_status = int(app_check["expected_status"])
                expected_json: dict[str, str | int | bool] = app_check["expected_json"]
                if status is None:
                    message = request_error or "Request failed"
                    _fail(results, check_id, message, _ms_since(started_check), message)
                    continue
                if status != expected_status:
                    body = _format_json(payload) if payload is not None else "non-JSON body"
                    _fail(
                        results,
                        check_id,
                        f"HTTP {status} (expected HTTP {expected_status}); body {body}",
                        _ms_since(started_check),
                    )
                    continue
                if request_error or not isinstance(payload, dict):
                    message = request_error or "Response was not a JSON object"
                    _fail(results, check_id, message, _ms_since(started_check), message)
                    continue
                mismatches: list[str] = []
                for key, expected_value in expected_json.items():
                    if key not in payload:
                        mismatches.append(
                            f"{key} expected {_format_json(expected_value)}, observed <missing>"
                        )
                    elif not _json_value_matches(payload[key], expected_value):
                        mismatches.append(
                            f"{key} expected {_format_json(expected_value)}, "
                            f"observed {_format_json(payload[key])}"
                        )
                if mismatches:
                    _fail(
                        results,
                        check_id,
                        f"GET {app_check['path']}: " + "; ".join(mismatches),
                        _ms_since(started_check),
                    )
                else:
                    _pass(
                        results,
                        check_id,
                        f"HTTP {status}; JSON matched expected values",
                        _ms_since(started_check),
                    )
            except Exception as exc:  # noqa: BLE001
                message = _error_text(exc)
                _fail(results, check_id, message, _ms_since(started_check), message)
        return evidence
    finally:
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        evidence["shutdown_error"] = "Demo app process could not be stopped"
                    evidence["stopped_cleanly"] = False
                    if evidence["shutdown_error"] is None:
                        evidence["shutdown_error"] = (
                            "Demo app did not stop after SIGTERM and was killed"
                        )
            elif startup["status"] == "failed":
                startup["exit_code"] = process.returncode
        if stderr_handle is not None:
            stderr_handle.close()
        stderr_tail = _read_tail(stderr_path)
        startup["stderr_tail"] = stderr_tail
        if startup["status"] == "failed" and startup["exit_code"] is not None and stderr_tail:
            detail = f"{startup['error']}; stderr: {stderr_tail}"
            startup["error"] = _sanitize_text(detail, 800)
            results[CHECK_APP_STARTUP]["observed"] = _sanitize_text(detail, 800)
            results[CHECK_APP_STARTUP]["error"] = _sanitize_text(detail, 800)
        # Make sure every application check is either passed, failed or skipped.
        for check_id in app_check_ids:
            if (
                results[check_id]["status"] == "skipped"
                and results[check_id]["observed"] == "not run"
            ):
                results[check_id]["observed"] = (
                    "Not run: application checks did not execute"
                    if not timed_out
                    else "Not run: application did not become healthy"
                )


def run_worker(
    backup_path: Path, profile_path: Path, out_path: Path, work_dir: Path
) -> dict[str, Any]:
    started_iso = _utc_now()
    started_perf = time.perf_counter()
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    application = profile["application"]
    if application.get("app_id") != SUPPORTED_APP_ID:
        raise ValueError(f"Unsupported demo app id: {application.get('app_id')!r}")
    if application.get("launch_command_id") != SUPPORTED_LAUNCH_COMMAND_ID:
        raise ValueError("Unsupported launch command id")

    work_dir.mkdir(parents=True, exist_ok=True)
    plan = build_plan(profile)
    results = _initial_results(plan)
    restored_path = work_dir / "restored.sqlite"
    restore = _restore_copy(backup_path, restored_path)
    warnings: list[str] = []

    application_evidence: dict[str, Any] = {
        "startup": {
            "command_id": application["launch_command_id"],
            "status": "skipped",
            "exit_code": None,
            "health_status": None,
            "duration_ms": 0,
            "error": None,
            "stderr_tail": None,
        },
        "stopped_cleanly": True,
        "shutdown_error": None,
    }

    if restore["status"] == "passed":
        database_ok = _run_database_checks(restored_path, profile, results)
        if database_ok:
            demo_app_path = Path(__file__).resolve().with_name("demo_app.py")
            application_evidence = _run_application_checks(
                restored_path, demo_app_path, work_dir, profile, results
            )
        else:
            _skip_unrun(
                results,
                categories=("application",),
                reason="Not run: database checks failed",
            )
    else:
        warnings.append("Restore copy failed; database and application checks did not run.")
        _skip_unrun(
            results,
            categories=("database", "application"),
            reason="Not run: restore failed",
        )

    if application_evidence.get("shutdown_error"):
        warnings.append(f"Demo app shutdown: {application_evidence['shutdown_error']}")

    ended_iso = _utc_now()
    evidence = {
        "schema_version": 1,
        "worker_version": WORKER_VERSION,
        "started_at": started_iso,
        "ended_at": ended_iso,
        "duration_ms": _ms_since(started_perf),
        "restore": restore,
        "checks": list(results.values()),
        "application": application_evidence,
        "warnings": warnings,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = out_path.with_name(out_path.name + ".tmp")
    temporary.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, out_path)
    return evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BackCheck isolated recovery worker")
    parser.add_argument("--backup", required=True, type=Path)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        run_worker(args.backup, args.profile, args.out, args.work_dir)
    except Exception as exc:  # noqa: BLE001 - fatal worker setup error
        print(f"worker_error: {_error_text(exc)}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
