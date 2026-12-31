"""HTTP API routes for the BackCheck dashboard."""

from __future__ import annotations

import hashlib
import json
from typing import cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from app import __version__
from app.agent import FIXTURE_TARGETS, AgentModelError, plan_recovery
from app.backup_rules import backup_unsupported_reason
from app.box import BoxError, BoxUnavailableError
from app.models import (
    AgentPlanRequest,
    AgentPlanResponse,
    BackupItem,
    BackupListResponse,
    BoxConnectionInfo,
    BoxWorkspaceInfo,
    ProfileListResponse,
    Receipt,
    RunCreateRequest,
    RunDetail,
    RunListResponse,
    RunRecord,
    RunSummary,
    RuntimeLimits,
    StatusResponse,
    validate_recovery_id,
)
from app.orchestrator import SubmitError
from app.receipt import receipt_filename, render_report, report_filename
from app.security import PublicDemoRateLimiter, require_api_access
from app.state import AppState
from app.views import run_to_detail, run_to_summary

router = APIRouter(prefix="/api", tags=["api"], dependencies=[Depends(require_api_access)])


def _is_public_demo_record(record: RunRecord, state: AppState) -> bool:
    """Only expose records for the three generated synthetic fixtures."""
    from app.fixtures import FIXTURE_FILENAMES

    if record.runtime_mode != state.runtime.mode or record.backup_name not in FIXTURE_FILENAMES:
        return False
    if state.runtime.mode == "local":
        expected_id = f"local_{hashlib.sha256(record.backup_name.encode()).hexdigest()[:12]}"
        return record.file_id == expected_id and record.backup_file_id == expected_id
    return bool(record.file_id) and record.file_id == record.backup_file_id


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
            account_name=None if settings.backcheck_public_demo else box_status.account_name,
            scopes=None if settings.backcheck_public_demo else box_status.scopes,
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
        public_demo=settings.backcheck_public_demo,
        agent_available=bool(
            settings.backcheck_public_demo
            and settings.openrouter_api_key
            and settings.openrouter_api_key.get_secret_value().strip()
        ),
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


@router.post("/agent/plan", response_model=AgentPlanResponse)
async def plan_agent_recovery(payload: AgentPlanRequest, request: Request) -> AgentPlanResponse:
    state = get_state(request)
    settings = state.settings
    if not settings.backcheck_public_demo:
        raise HTTPException(status_code=404, detail="The recovery planner is unavailable.")
    api_key = (
        settings.openrouter_api_key.get_secret_value().strip()
        if settings.openrouter_api_key is not None
        else ""
    )
    if not api_key:
        raise HTTPException(status_code=503, detail="The recovery planner is not configured.")
    limiter: PublicDemoRateLimiter | None = request.app.state.public_demo_limiter
    if limiter is not None:
        retry_after = await limiter.check(request, agent_submission=True, count_request=False)
        if retry_after is not None:
            raise HTTPException(
                status_code=429,
                detail="The agent planning limit was reached. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )
    try:
        files = await state.box.list_backups()
    except BoxError as exc:
        raise _box_error(exc) from exc
    names = [item.name for item in files if item.name in FIXTURE_TARGETS]
    try:
        plan = await plan_recovery(
            payload.request,
            names,
            api_key=api_key,
            model=settings.openrouter_agent_model,
        )
    except AgentModelError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    selected_fixture = plan.target if plan.target != "clarify" else None
    selected_file_id = None
    if selected_fixture is not None:
        selected_name = next(
            (name for name in names if FIXTURE_TARGETS.get(name) == selected_fixture), None
        )
        selected_file_id = next(
            (item.file_id for item in files if item.name == selected_name), None
        )
        if selected_file_id is None:
            raise HTTPException(
                status_code=409,
                detail="That sample is no longer available. Refresh backups and try again.",
            )
    return AgentPlanResponse(
        selected_file_id=selected_file_id,
        selected_fixture=selected_fixture,
        summary=plan.summary,
        rationale=plan.rationale,
        model=plan.model,
    )


@router.get("/backups", response_model=BackupListResponse)
async def list_backups(request: Request) -> BackupListResponse:
    state = get_state(request)
    try:
        files = await state.box.list_backups()
    except BoxError as exc:
        raise _box_error(exc) from exc
    max_bytes = state.settings.max_backup_bytes
    if state.settings.backcheck_public_demo:
        from app.fixtures import FIXTURE_FILENAMES

        files = [item for item in files if item.name in FIXTURE_FILENAMES]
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
    if payload.idempotency_key:
        existing = state.store.find_by_idempotency_key(payload.idempotency_key)
        if existing is not None:
            if state.settings.backcheck_public_demo and not _is_public_demo_record(existing, state):
                raise HTTPException(status_code=404, detail="Recovery run was not found.")
            response.headers["Idempotent-Replay"] = "true"
            return run_to_summary(existing)

    if state.settings.backcheck_public_demo:
        from app.fixtures import FIXTURE_FILENAMES

        if payload.profile_id != "demo_orders":
            raise HTTPException(status_code=404, detail="Verification profile was not found.")
        try:
            backup = await state.box.get_backup(payload.file_id)
        except BoxError as exc:
            raise _box_error(exc) from exc
        if backup.name not in FIXTURE_FILENAMES:
            raise HTTPException(status_code=404, detail="Backup file was not found.")

        limiter: PublicDemoRateLimiter | None = request.app.state.public_demo_limiter
        if limiter is not None:
            retry_after = await limiter.check(request, run_submission=True, count_request=False)
            if retry_after is not None:
                raise HTTPException(
                    status_code=429,
                    detail="The demo run limit was reached. Try again later.",
                    headers={"Retry-After": str(retry_after)},
                )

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
    records = state.store.list_runs(limit=200 if state.settings.backcheck_public_demo else limit)
    if state.settings.backcheck_public_demo:
        records = [record for record in records if _is_public_demo_record(record, state)][:limit]
    return RunListResponse(runs=[run_to_summary(record) for record in records])


def _require_run(state: AppState, run_id: str):
    try:
        validate_recovery_id(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Run not found.") from exc
    record = state.store.get_run(run_id)
    if record is None or (
        state.settings.backcheck_public_demo and not _is_public_demo_record(record, state)
    ):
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
