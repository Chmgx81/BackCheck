"""HTTP API routes for the BACKCHECK dashboard."""

from __future__ import annotations

import json
from typing import cast

from fastapi import APIRouter, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from app import __version__
from app.backup_rules import backup_unsupported_reason
from app.box import BoxError, BoxUnavailableError
from app.models import (
    BackupItem,
    BackupListResponse,
    BoxConnectionInfo,
    BoxWorkspaceInfo,
    ProfileListResponse,
    Receipt,
    RunCreateRequest,
    RunDetail,
    RunListResponse,
    RunSummary,
    RuntimeLimits,
    StatusResponse,
    validate_recovery_id,
)
from app.orchestrator import SubmitError
from app.receipt import receipt_filename, render_report, report_filename
from app.state import AppState
from app.views import run_to_detail, run_to_summary

router = APIRouter(prefix="/api", tags=["api"])


def get_state(request: Request) -> AppState:
    return cast(AppState, request.app.state.backcheck)


def _box_error(exc: BoxError) -> HTTPException:
    if isinstance(exc, BoxUnavailableError):
        return HTTPException(status_code=503, detail=str(exc))
    return HTTPException(status_code=502, detail=str(exc))


@router.get("/status", response_model=StatusResponse)
async def status(request: Request) -> StatusResponse:
    state = get_state(request)
    settings = state.settings
    try:
        box_status = await state.box.status()
        connector = BoxConnectionInfo(
            provider=box_status.provider,
            connected=box_status.connected,
            account_name=box_status.account_name,
            scopes=box_status.scopes,
            error=box_status.error,
        )
    except BoxError as exc:  # pragma: no cover - adapters return status, defensive
        connector = BoxConnectionInfo(provider="box", connected=False, error=str(exc))
    if settings.resolved_mode == "sprite":
        runtime_label = "Fly.io Sprites 2 with disposable recovery Sprites"
    else:
        runtime_label = (
            "Local development mode: local folder instead of Box and "
            "a subprocess instead of a Sprite"
        )
    return StatusResponse(
        service="backcheck",
        version=__version__,
        runtime_mode=state.runtime.mode,
        runtime_label=runtime_label,
        connector=connector,
        workspace=BoxWorkspaceInfo(
            workspace=settings.box_workspace_folder,
            backups=settings.box_backups_folder,
            receipts=settings.box_receipts_folder,
        ),
        limits=RuntimeLimits(
            max_backup_size_mb=settings.max_backup_size_mb,
            restore_timeout_seconds=settings.restore_timeout_seconds,
            health_check_timeout_seconds=settings.health_check_timeout_seconds,
        ),
        profiles=state.registry.summaries(),
    )


@router.get("/backups", response_model=BackupListResponse)
async def list_backups(request: Request) -> BackupListResponse:
    state = get_state(request)
    try:
        files = await state.box.list_backups()
    except BoxError as exc:
        raise _box_error(exc) from exc
    max_bytes = state.settings.max_backup_bytes
    items = [
        BackupItem(
            file_id=item.file_id,
            name=item.name,
            size_bytes=item.size_bytes,
            modified_at=item.modified_at,
            supported=backup_unsupported_reason(item.name, item.size_bytes, max_bytes) is None,
            unsupported_reason=backup_unsupported_reason(item.name, item.size_bytes, max_bytes),
        )
        for item in files
    ]
    return BackupListResponse(
        files=items,
        workspace=BoxWorkspaceInfo(
            workspace=state.settings.box_workspace_folder,
            backups=state.settings.box_backups_folder,
            receipts=state.settings.box_receipts_folder,
        ),
    )


@router.get("/profiles", response_model=ProfileListResponse)
async def list_profiles(request: Request) -> ProfileListResponse:
    state = get_state(request)
    return ProfileListResponse(profiles=state.registry.summaries())


@router.post("/runs", response_model=RunSummary, status_code=202)
async def create_run(payload: RunCreateRequest, request: Request, response: Response) -> RunSummary:
    state = get_state(request)
    try:
        record, reused = await state.orchestrator.submit(payload)
    except SubmitError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if reused:
        response.headers["Idempotent-Replay"] = "true"
    return run_to_summary(record)


@router.get("/runs", response_model=RunListResponse)
async def list_runs(
    request: Request, limit: int = Query(default=50, ge=1, le=200)
) -> RunListResponse:
    state = get_state(request)
    records = state.store.list_runs(limit=limit)
    return RunListResponse(runs=[run_to_summary(record) for record in records])


def _require_run(state: AppState, run_id: str):
    try:
        validate_recovery_id(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Run not found.") from exc
    record = state.store.get_run(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Run not found.")
    return record


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(run_id: str, request: Request) -> RunDetail:
    state = get_state(request)
    record = _require_run(state, run_id)
    events = state.store.list_events(record.id)
    return run_to_detail(record, events)


@router.get("/runs/{run_id}/receipt")
async def get_run_receipt(run_id: str, request: Request) -> JSONResponse:
    state = get_state(request)
    record = _require_run(state, run_id)
    if not record.receipt_json:
        raise HTTPException(status_code=404, detail="Receipt is not available for this run yet.")
    payload = json.loads(record.receipt_json)
    filename = receipt_filename(record.id)
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get("/runs/{run_id}/report")
async def get_run_report(run_id: str, request: Request) -> HTMLResponse:
    state = get_state(request)
    record = _require_run(state, run_id)
    if not record.receipt_json:
        raise HTTPException(status_code=404, detail="Report is not available for this run yet.")
    receipt = Receipt.model_validate(json.loads(record.receipt_json))
    filename = report_filename(record.id)
    return HTMLResponse(
        content=render_report(receipt),
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        },
    )
