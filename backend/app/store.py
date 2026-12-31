"""SQLite-backed run store.

Run metadata and redacted receipts live in a local SQLite database. No backup
contents, worker stderr, tokens or Box credentials are stored here.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import ValidationError

from app.models import (
    ACTIVE_STATUSES,
    RunEvent,
    RunRecord,
    RunStatus,
    Verdict,
    duration_between_ms,
    iso_now,
)
from app.redaction import sanitize

RUN_COLUMNS: tuple[str, ...] = tuple(RunRecord.model_fields)
_UPDATABLE_COLUMNS: frozenset[str] = frozenset(RUN_COLUMNS) - {
    "id",
    "idempotency_key",
    "created_at",
}
_ACTIVE_VALUES: tuple[str, ...] = tuple(status.value for status in ACTIVE_STATUSES)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    status TEXT NOT NULL,
    verdict TEXT,
    verdict_stage TEXT,
    file_id TEXT NOT NULL,
    backup_file_id TEXT,
    backup_name TEXT,
    backup_size_bytes INTEGER,
    backup_sha256 TEXT,
    backup_modified_at TEXT,
    profile_id TEXT,
    profile_version TEXT,
    profile_title TEXT,
    runtime_mode TEXT,
    recovery_sprite_name TEXT,
    recovery_sprite_id TEXT,
    recovery_template TEXT,
    recovery_image TEXT,
    recovery_backend TEXT,
    duration_ms INTEGER,
    error TEXT,
    receipt_json TEXT,
    receipt_file_id TEXT,
    receipt_file_name TEXT,
    receipt_box_url TEXT,
    report_file_id TEXT,
    report_file_name TEXT,
    report_box_url TEXT,
    uploaded_at TEXT,
    delivery_status TEXT NOT NULL DEFAULT 'not_started',
    delivery_error TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_idempotency
    ON runs(idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC);

CREATE TABLE IF NOT EXISTS run_events (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    stage TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE IF NOT EXISTS app_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class DuplicateIdempotencyKey(RuntimeError):
    """An idempotency key was already used by another run."""


class RunStore:
    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_SCHEMA_SQL)
            connection.commit()
        finally:
            connection.close()

    def activate_public_demo(self) -> None:
        """Mark an empty state DB as public-demo-only or reject a reused private DB."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT value FROM app_metadata WHERE key = ?", ("deployment_mode",)
            ).fetchone()
            if row is not None:
                if row["value"] != "public_demo":
                    raise RuntimeError(
                        "This state database belongs to another BackCheck mode. "
                        "Configure a dedicated public-demo state database."
                    )
                connection.commit()
                return
            existing_runs = connection.execute("SELECT COUNT(*) AS total FROM runs").fetchone()
            if existing_runs is not None and int(existing_runs["total"]) > 0:
                raise RuntimeError(
                    "The public demo cannot reuse a state database with existing runs. "
                    "Configure a dedicated empty public-demo state database."
                )
            connection.execute(
                "INSERT INTO app_metadata (key, value) VALUES (?, ?)",
                ("deployment_mode", "public_demo"),
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _row_to_record(self, row: sqlite3.Row) -> RunRecord:
        return RunRecord.model_validate(dict(row))

    def create_run(self, record: RunRecord) -> RunRecord:
        values = record.model_dump()
        columns = ", ".join(RUN_COLUMNS)
        placeholders = ", ".join(f":{column}" for column in RUN_COLUMNS)
        connection = self._connect()
        try:
            connection.execute(
                f"INSERT INTO runs ({columns}) VALUES ({placeholders})",
                {column: values[column] for column in RUN_COLUMNS},
            )
            connection.commit()
        except sqlite3.IntegrityError as exc:
            if "idempotency" in str(exc).lower() or "unique" in str(exc).lower():
                raise DuplicateIdempotencyKey(record.idempotency_key or "") from exc
            raise
        finally:
            connection.close()
        return record

    def get_run(self, run_id: str) -> RunRecord | None:
        connection = self._connect()
        try:
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        finally:
            connection.close()
        return self._row_to_record(row) if row is not None else None

    def find_by_idempotency_key(self, key: str) -> RunRecord | None:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT * FROM runs WHERE idempotency_key = ?", (key,)
            ).fetchone()
        finally:
            connection.close()
        return self._row_to_record(row) if row is not None else None

    def update_run(self, run_id: str, **fields: Any) -> RunRecord:
        unknown = set(fields) - _UPDATABLE_COLUMNS
        if unknown:
            raise ValueError(f"Cannot update run fields: {sorted(unknown)}")
        record = self.get_run(run_id)
        if record is None:
            raise KeyError(f"Run {run_id} was not found")
        if not fields:
            return record
        clean_fields = dict(fields)
        for column in ("error", "delivery_error"):
            value = clean_fields.get(column)
            if isinstance(value, str):
                clean_fields[column] = sanitize(value, 800)
        # Validate the full merged row before writing so an invalid enum or
        # type can never poison the SQLite row.
        try:
            validated = RunRecord.model_validate({**record.model_dump(), **clean_fields})
        except ValidationError as exc:
            bad = ", ".join(str(error["loc"][0]) for error in exc.errors())
            raise ValueError(f"Cannot update run fields: invalid value for {bad}") from exc
        values = validated.model_dump()
        assignments = ", ".join(f"{column} = :{column}" for column in clean_fields)
        connection = self._connect()
        try:
            connection.execute(
                f"UPDATE runs SET {assignments} WHERE id = :run_id",
                {**{column: values[column] for column in clean_fields}, "run_id": run_id},
            )
            connection.commit()
        finally:
            connection.close()
        updated = self.get_run(run_id)
        if updated is None:  # pragma: no cover - row cannot vanish without another writer
            raise KeyError(f"Run {run_id} was not found")
        return updated

    def list_runs(self, *, limit: int = 50) -> list[RunRecord]:
        safe_limit = max(1, min(int(limit), 200))
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT * FROM runs ORDER BY created_at DESC, id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        finally:
            connection.close()
        return [self._row_to_record(row) for row in rows]

    def count_runs_created_since(self, timestamp: str) -> int:
        """Count runs created on or after an ISO-8601 UTC timestamp."""
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM runs WHERE created_at >= ?", (timestamp,)
            ).fetchone()
        finally:
            connection.close()
        return int(row["total"]) if row is not None else 0

    def count_active_runs(self) -> int:
        """Count runs that are pending or currently using recovery resources."""
        placeholders = ", ".join("?" for _ in _ACTIVE_VALUES)
        connection = self._connect()
        try:
            row = connection.execute(
                f"SELECT COUNT(*) AS total FROM runs WHERE status IN ({placeholders})",
                _ACTIVE_VALUES,
            ).fetchone()
        finally:
            connection.close()
        return int(row["total"]) if row is not None else 0

    def add_event(self, run_id: str, stage: str, message: str, *, level: str = "info") -> RunEvent:
        clean_level = cast(
            Literal["info", "warning", "error"],
            level if level in {"info", "warning", "error"} else "info",
        )
        created_at = iso_now()
        cleaned = sanitize(message, 1000)
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM run_events WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            seq = int(row["next_seq"]) if row is not None else 1
            connection.execute(
                "INSERT INTO run_events (run_id, seq, stage, level, message, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (run_id, seq, stage, clean_level, cleaned, created_at),
            )
            connection.commit()
        finally:
            connection.close()
        return RunEvent(
            seq=seq, stage=stage, level=clean_level, message=cleaned, created_at=created_at
        )

    def list_events(self, run_id: str) -> list[RunEvent]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT seq, stage, level, message, created_at FROM run_events "
                "WHERE run_id = ? ORDER BY seq ASC",
                (run_id,),
            ).fetchall()
        finally:
            connection.close()
        return [RunEvent.model_validate(dict(row)) for row in rows]

    def recover_interrupted_runs(self) -> list[str]:
        """Mark runs left active by a previous process as INCOMPLETE.

        A crash or restart means the orchestrator cannot know whether the
        worker finished or whether its disposable environment was destroyed,
        so the run must never remain active or claim a verdict.
        """
        connection = self._connect()
        placeholders = ", ".join("?" for _ in _ACTIVE_VALUES)
        try:
            rows = connection.execute(
                f"SELECT * FROM runs WHERE status IN ({placeholders})", _ACTIVE_VALUES
            ).fetchall()
        finally:
            connection.close()
        recovered: list[str] = []
        for row in rows:
            record = self._row_to_record(row)
            ended_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
            base_time = record.started_at or record.created_at
            resource = record.recovery_sprite_name or "none recorded"
            message = sanitize(
                "BackCheck restarted while this run was in progress. The outcome is unknown "
                f"and cleanup of recovery environment {resource} was not verified.",
                800,
            )
            stage = record.status.value
            duration = None
            try:
                duration = duration_between_ms(base_time, ended_at)
            except ValueError:
                duration = None
            connection = self._connect()
            try:
                connection.execute(
                    "UPDATE runs SET status = ?, verdict = ?, verdict_stage = ?, finished_at = ?, "
                    "duration_ms = ?, error = ? WHERE id = ?",
                    (
                        RunStatus.INCOMPLETE.value,
                        Verdict.INCOMPLETE.value,
                        stage,
                        ended_at,
                        duration,
                        message,
                        record.id,
                    ),
                )
                connection.commit()
            finally:
                connection.close()
            self.add_event(record.id, RunStatus.INCOMPLETE.value, message, level="error")
            recovered.append(record.id)
        return recovered
