"""Conversions between internal run records and browser-facing models."""

from __future__ import annotations

import json
from typing import Any

from app.models import (
    RunDelivery,
    RunDetail,
    RunEvent,
    RunRecord,
    RunSummary,
    UploadedArtifact,
)


def _uploaded(
    file_id: str | None, name: str | None, url: str | None, uploaded_at: str
) -> UploadedArtifact | None:
    if not file_id or not name:
        return None
    return UploadedArtifact(
        name=name,
        file_id=file_id,
        uploaded_at=uploaded_at,
        box_url=url,
    )


def delivery_for(record: RunRecord) -> RunDelivery:
    uploaded_at = record.uploaded_at or record.finished_at or record.created_at
    receipt = _uploaded(
        record.receipt_file_id,
        record.receipt_file_name,
        record.receipt_box_url,
        uploaded_at,
    )
    report = _uploaded(
        record.report_file_id,
        record.report_file_name,
        record.report_box_url,
        uploaded_at,
    )
    return RunDelivery(
        status=record.delivery_status,
        receipt=receipt,
        report=report,
        error=record.delivery_error,
    )


def run_to_summary(record: RunRecord) -> RunSummary:
    receipt_available = bool(record.receipt_json)
    return RunSummary(
        id=record.id,
        status=record.status,
        verdict=record.verdict,
        created_at=record.created_at,
        started_at=record.started_at,
        finished_at=record.finished_at,
        duration_ms=record.duration_ms,
        file_id=record.file_id,
        backup_file_id=record.backup_file_id,
        backup_name=record.backup_name,
        backup_size_bytes=record.backup_size_bytes,
        backup_sha256=record.backup_sha256,
        profile_id=record.profile_id,
        profile_version=record.profile_version,
        runtime_mode=record.runtime_mode,
        recovery_sprite_name=record.recovery_sprite_name,
        recovery_sprite_id=record.recovery_sprite_id,
        error=record.error,
        delivery=delivery_for(record),
        receipt_available=receipt_available,
        report_available=receipt_available,
    )


def run_to_detail(record: RunRecord, events: list[RunEvent]) -> RunDetail:
    receipt: dict[str, Any] | None = None
    if record.receipt_json:
        parsed = json.loads(record.receipt_json)
        if isinstance(parsed, dict):
            receipt = parsed
    return RunDetail(run=run_to_summary(record), events=events, receipt=receipt)
