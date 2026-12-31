"""Deterministic recovery orchestration pipeline.

One run = fetch backup -> stage inputs -> provision disposable environment ->
restore and verify with the isolated worker -> confirm source unchanged ->
destroy environment -> generate receipt/report -> deliver to Box.

Runs execute one at a time because each run needs a disposable recovery
environment and the free Sprites plan has room for one at a time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from app.backup_rules import backup_unsupported_reason
from app.box import (
    BackupTooLargeError,
    BoxClient,
    BoxError,
    BoxNotFoundError,
    BoxUnavailableError,
    BoxUploadResult,
)
from app.config import Settings
from app.models import (
    TERMINAL_STATUSES,
    CheckStatus,
    CleanupOutcome,
    CleanupStatus,
    Receipt,
    RecoveryEnvironmentInfo,
    RunCreateRequest,
    RunRecord,
    RunStatus,
    SourceArtifact,
    SourceVerification,
    TimelineEntry,
    Verdict,
    WorkerEvidence,
    duration_between_ms,
    iso_now,
    new_recovery_id,
)
from app.profiles import ProfileRegistry, VerificationProfile
from app.receipt import (
    RECEIPT_SCHEMA_VERSION,
    default_limitations,
    receipt_filename,
    render_receipt_json,
    render_report,
    report_filename,
)
from app.redaction import redact, sanitize
from app.runtime import (
    ProvisionError,
    RecoveryEnvironment,
    RecoveryRuntime,
    RuntimeFileError,
)
from app.store import DuplicateIdempotencyKey, RunStore
from app.verdict import compute_verdict, terminal_state_for

logger = logging.getLogger("backcheck.orchestrator")

MAX_EVIDENCE_BYTES = 2_000_000
WORKER_SOURCE_FILES = ("worker.py", "demo_app.py")

DeliveryState = Literal["not_started", "uploaded", "partial", "failed"]


class SubmitError(Exception):
    """A run request could not be accepted. Carries an HTTP status code."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _StopRun(Exception):
    """Internal control flow: stop the pipeline with a verdict and reason."""

    def __init__(self, verdict: Verdict, error: str, stage: RunStatus) -> None:
        super().__init__(error)
        self.verdict = verdict
        self.error = error
        self.stage = stage


@dataclass
class _RunContext:
    run_id: str
    profile: VerificationProfile
    record: RunRecord
    runtime_mode: Literal["sprite", "local"]
    started_at: str
    started_perf: float
    staging_dir: Path | None = None
    backup_bytes: bytes | None = None
    worker_files: dict[str, bytes] = field(default_factory=dict)
    profile_json: bytes = b""
    env: RecoveryEnvironment | None = None
    environment_info: RecoveryEnvironmentInfo | None = None
    source: SourceArtifact | None = None
    source_verification: SourceVerification | None = None
    evidence: WorkerEvidence | None = None
    verdict: Verdict | None = None
    verdict_stage: RunStatus = RunStatus.PENDING
    error: str | None = None
    cleanup: CleanupOutcome = field(default_factory=CleanupOutcome)


class Orchestrator:
    def __init__(
        self,
        *,
        settings: Settings,
        store: RunStore,
        box: BoxClient,
        runtime: RecoveryRuntime,
        registry: ProfileRegistry,
    ) -> None:
        self.settings = settings
        self.store = store
        self.box = box
        self.runtime = runtime
        self.registry = registry
        self._tasks: set[asyncio.Task[None]] = set()
        self._closing = False
        # Serialises runs: one disposable recovery environment at a time.
        self._run_lock = asyncio.Lock()

    # ------------------------------------------------------------------ public

    async def submit(self, request: RunCreateRequest) -> tuple[RunRecord, bool]:
        """Validate and queue a run. Returns (run, reused_idempotency_key)."""
        if self._closing:
            raise SubmitError(503, "BackCheck is shutting down; try again shortly.")
        if request.idempotency_key:
            existing = self.store.find_by_idempotency_key(request.idempotency_key)
            if existing is not None:
                return existing, True
        profile = self.registry.get(request.profile_id)
        if profile is None:
            raise SubmitError(404, f"Verification profile '{request.profile_id}' was not found.")
        try:
            backup = await self.box.get_backup(request.file_id)
        except BoxNotFoundError as exc:
            raise SubmitError(404, str(exc)) from exc
        except BoxUnavailableError as exc:
            raise SubmitError(503, str(exc)) from exc
        except BoxError as exc:  # pragma: no cover - defensive boundary
            raise SubmitError(502, str(exc)) from exc

        if self.settings.backcheck_public_demo:
            midnight = datetime.now(UTC).date().isoformat() + "T00:00:00Z"
            if (
                self.store.count_runs_created_since(midnight)
                >= self.settings.backcheck_public_demo_max_runs_per_day
            ):
                raise SubmitError(429, "The daily demo run limit was reached. Try again tomorrow.")
            if (
                self.store.count_active_runs()
                >= self.settings.backcheck_public_demo_max_pending_runs
            ):
                raise SubmitError(429, "The demo queue is full. Try again shortly.")

        record = RunRecord(
            id=new_recovery_id(),
            idempotency_key=request.idempotency_key,
            created_at=iso_now(),
            status=RunStatus.PENDING,
            file_id=backup.file_id,
            backup_file_id=backup.file_id,
            backup_name=backup.name,
            backup_size_bytes=backup.size_bytes,
            backup_modified_at=backup.modified_at,
            profile_id=profile.id,
            profile_version=profile.version,
            profile_title=profile.title,
            runtime_mode=self.runtime.mode,
            delivery_status="not_started",
        )
        try:
            created = self.store.create_run(record)
        except DuplicateIdempotencyKey:
            existing = (
                self.store.find_by_idempotency_key(request.idempotency_key)
                if request.idempotency_key
                else None
            )
            if existing is not None:
                return existing, True
            raise
        self.store.add_event(
            created.id,
            RunStatus.PENDING.value,
            f"Queued {backup.name} for verification with profile {profile.id} v{profile.version}",
        )
        self._schedule(created.id)
        return created, False

    async def wait_for_idle(self) -> None:
        """Wait for all scheduled runs to finish (used by tests and shutdown)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def aclose(self) -> None:
        if self._tasks:
            _, pending = await asyncio.wait(set(self._tasks), timeout=10.0)
            if pending:
                # Let cancelled runs finalize honestly without network delivery.
                self._closing = True
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
        else:
            self._closing = True
        self.store.recover_interrupted_runs()

    # --------------------------------------------------------------- scheduling

    def _schedule(self, run_id: str) -> None:
        task = asyncio.create_task(self._run(run_id), name=f"backcheck-run-{run_id}")
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Run task failed unexpectedly: %s", sanitize(exc, 300))

    # ---------------------------------------------------------------- top level

    async def _run(self, run_id: str) -> None:
        async with self._run_lock:
            await self._run_locked(run_id)

    async def _run_locked(self, run_id: str) -> None:
        record = self.store.get_run(run_id)
        if record is None:  # pragma: no cover - defensive
            return
        started_at = iso_now()
        profile = self.registry.get(record.profile_id or "")
        if profile is None:
            message = "Verification profile is not available in this deployment."
            self.store.update_run(
                run_id,
                started_at=started_at,
                finished_at=iso_now(),
                runtime_mode=self.runtime.mode,
                status=RunStatus.UNSUPPORTED,
                verdict=Verdict.UNSUPPORTED,
                verdict_stage=RunStatus.PENDING,
                error=message,
                delivery_status="not_started",
            )
            self.store.add_event(run_id, RunStatus.UNSUPPORTED.value, message, level="error")
            return

        record = self.store.update_run(
            run_id,
            started_at=started_at,
            runtime_mode=self.runtime.mode,
            profile_version=profile.version,
            profile_title=profile.title,
        )
        ctx = _RunContext(
            run_id=run_id,
            profile=profile,
            record=record,
            runtime_mode=self.runtime.mode,
            started_at=started_at,
            started_perf=time.perf_counter(),
        )
        try:
            await self._execute(ctx)
        except _StopRun as stop:
            ctx.verdict = stop.verdict
            ctx.error = stop.error
            ctx.verdict_stage = stop.stage
            level = "warning" if stop.verdict is Verdict.UNSUPPORTED else "error"
            self.store.add_event(run_id, stop.stage.value, stop.error, level=level)
        except asyncio.CancelledError:
            stage = self._current_stage(run_id)
            ctx.verdict = Verdict.INCOMPLETE
            ctx.verdict_stage = stage
            ctx.error = "BackCheck shut down before this run finished; the verdict is unknown."
            self.store.add_event(run_id, stage.value, ctx.error, level="error")
        except Exception as exc:  # noqa: BLE001 - a run must never stay active
            logger.error("Unexpected orchestrator error for %s: %s", run_id, sanitize(exc, 300))
            stage = self._current_stage(run_id)
            ctx.verdict = Verdict.INCOMPLETE
            ctx.verdict_stage = stage
            ctx.error = (
                f"Unexpected orchestrator error ({type(exc).__name__}): {sanitize(exc, 300)}"
            )
            self.store.add_event(run_id, stage.value, ctx.error, level="error")
        finally:
            await self._cleanup_environment(ctx)
            self._remove_staging(ctx.staging_dir)
            try:
                await self._finalize(ctx)
            except Exception as exc:  # noqa: BLE001 - last-resort bookkeeping
                logger.error("Finalization failed for %s: %s", run_id, sanitize(exc, 300))
                self._mark_finalization_failure(ctx, exc)

    async def _cleanup_environment(self, ctx: _RunContext) -> None:
        env = ctx.env
        if env is None:
            return
        ctx.env = None
        try:
            ctx.cleanup = await self.runtime.destroy(env)
        except Exception as exc:  # noqa: BLE001 - adapters return outcomes, be safe anyway
            ctx.cleanup = CleanupOutcome(
                status=CleanupStatus.FAILED,
                strategy="destroy",
                resource_name=env.name,
                error=sanitize(f"{type(exc).__name__}: {exc}", 400),
            )
        if ctx.cleanup.status is CleanupStatus.FAILED:
            cleanup_error = ctx.cleanup.error or "unknown error"
            event_level = "warning"
            if ctx.verdict is Verdict.PASS:
                ctx.verdict = Verdict.INCOMPLETE
                ctx.verdict_stage = self._current_stage(ctx.run_id)
                ctx.error = (
                    f"Recovery checks passed, but cleanup could not be verified: {cleanup_error}"
                )
                event_level = "error"
            self.store.add_event(
                ctx.run_id,
                self._current_stage(ctx.run_id).value,
                f"Recovery environment cleanup failed: {cleanup_error}",
                level=event_level,
            )
        else:
            self.store.add_event(
                ctx.run_id,
                self._current_stage(ctx.run_id).value,
                f"Recovery environment destroyed: {env.name}",
            )

    # ----------------------------------------------------------------- pipeline

    async def _execute(self, ctx: _RunContext) -> None:
        await self._fetch(ctx)
        await self._stage(ctx)
        await self._provision(ctx)
        await self._restore(ctx)
        await self._collect(ctx)

    async def _enter(self, ctx: _RunContext, status: RunStatus, message: str) -> None:
        self.store.update_run(ctx.run_id, status=status)
        self.store.add_event(ctx.run_id, status.value, message)

    async def _fetch(self, ctx: _RunContext) -> None:
        record = ctx.record
        name = record.backup_name or record.file_id
        await self._enter(
            ctx, RunStatus.FETCHING, f'Fetching backup "{name}" from the Box backups folder'
        )
        if self._closing:
            raise _StopRun(
                Verdict.INCOMPLETE,
                "BackCheck shut down before the backup could be fetched.",
                RunStatus.FETCHING,
            )
        try:
            backup = await self.box.get_backup(record.file_id)
        except BoxNotFoundError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                "The backup was removed from Box before it could be fetched.",
                RunStatus.FETCHING,
            ) from exc
        except BoxError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE, f"Could not read the backup from Box: {exc}", RunStatus.FETCHING
            ) from exc

        self.store.update_run(
            ctx.run_id,
            backup_name=backup.name,
            backup_size_bytes=backup.size_bytes,
            backup_modified_at=backup.modified_at,
        )
        unsupported = backup_unsupported_reason(
            backup.name, backup.size_bytes, self.settings.max_backup_bytes
        )
        if unsupported is not None:
            raise _StopRun(Verdict.UNSUPPORTED, unsupported, RunStatus.FETCHING)

        ctx.staging_dir = self.settings.backcheck_staging_dir / ctx.run_id
        destination = ctx.staging_dir / "backup.sqlite"
        try:
            artifact = await self.box.download_backup(
                backup.file_id, destination, max_bytes=self.settings.max_backup_bytes
            )
        except BackupTooLargeError as exc:
            raise _StopRun(Verdict.UNSUPPORTED, str(exc), RunStatus.FETCHING) from exc
        except BoxNotFoundError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                "The backup disappeared from Box during download.",
                RunStatus.FETCHING,
            ) from exc
        except BoxError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Could not download the backup from Box: {exc}",
                RunStatus.FETCHING,
            ) from exc
        try:
            ctx.backup_bytes = destination.read_bytes()
        except OSError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                "Could not read the downloaded backup from local staging.",
                RunStatus.FETCHING,
            ) from exc
        if artifact.size_bytes != len(ctx.backup_bytes):
            raise _StopRun(
                Verdict.INCOMPLETE,
                "Downloaded backup size did not match the bytes staged locally.",
                RunStatus.FETCHING,
            )
        if not ctx.backup_bytes:
            raise _StopRun(Verdict.UNSUPPORTED, "Backup file is empty.", RunStatus.FETCHING)

        ctx.source = SourceArtifact(
            file_id=backup.file_id,
            filename=backup.name,
            size_bytes=artifact.size_bytes,
            sha256=artifact.sha256,
            modified_at=backup.modified_at,
        )
        self.store.update_run(
            ctx.run_id, backup_sha256=artifact.sha256, backup_size_bytes=artifact.size_bytes
        )
        self.store.add_event(
            ctx.run_id,
            RunStatus.FETCHING.value,
            f"Downloaded {artifact.size_bytes} bytes; SHA-256 {artifact.sha256}",
        )

    async def _stage(self, ctx: _RunContext) -> None:
        await self._enter(
            ctx,
            RunStatus.STAGING,
            "Preparing recovery worker files and a snapshot of the verified profile",
        )
        worker_files: dict[str, bytes] = {}
        for name in WORKER_SOURCE_FILES:
            try:
                worker_files[name] = (self.settings.worker_dir / name).read_bytes()
            except OSError as exc:
                raise _StopRun(
                    Verdict.INCOMPLETE,
                    f"Recovery worker source {name} is missing from this deployment.",
                    RunStatus.STAGING,
                ) from exc
        ctx.worker_files = worker_files
        ctx.profile_json = (
            json.dumps(ctx.profile.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        self.store.add_event(
            ctx.run_id,
            RunStatus.STAGING.value,
            (
                f"Staged {len(worker_files)} worker files "
                f"({sum(len(content) for content in worker_files.values())} bytes) and profile "
                f"{ctx.profile.id} v{ctx.profile.version}"
            ),
        )

    async def _provision(self, ctx: _RunContext) -> None:
        await self._enter(
            ctx,
            RunStatus.PROVISIONING,
            f"Provisioning disposable recovery environment for {ctx.run_id}",
        )
        try:
            env = await self.runtime.provision(ctx.run_id)
        except ProvisionError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Could not provision a disposable recovery environment: {exc}",
                RunStatus.PROVISIONING,
            ) from exc
        ctx.env = env
        ctx.environment_info = RecoveryEnvironmentInfo(
            name=env.name,
            sprite_id=env.sprite_id,
            template=env.template,
            image=env.image,
            backend=env.backend,
            runtime_mode=ctx.runtime_mode,
        )
        self.store.update_run(
            ctx.run_id,
            recovery_sprite_name=env.name,
            recovery_sprite_id=env.sprite_id,
            recovery_template=env.template,
            recovery_image=env.image,
            recovery_backend=env.backend,
        )
        suffix = f" ({env.backend})" if env.backend else ""
        self.store.add_event(
            ctx.run_id,
            RunStatus.PROVISIONING.value,
            f"Recovery environment ready: {env.name}{suffix}",
        )

    async def _restore(self, ctx: _RunContext) -> None:
        env = ctx.env
        source = ctx.source
        if env is None or source is None or ctx.backup_bytes is None:  # pragma: no cover
            raise _StopRun(
                Verdict.INCOMPLETE, "Recovery pipeline lost its staged inputs.", RunStatus.RESTORING
            )
        await self._enter(
            ctx,
            RunStatus.RESTORING,
            f"Transferring worker, profile and backup to {env.name}",
        )
        root = env.root.rstrip("/")
        # Sprites fs/write uses a privileged file service. Create the working
        # root through Sprite exec first so the recovery worker owns it and can
        # create its evidence/work directories there.
        prepared = await self.runtime.execute(env, ["mkdir", "-p", root], timeout_seconds=30)
        if not prepared.ok:
            detail = prepared.error or sanitize(prepared.stderr, 200) or "mkdir failed"
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Could not prepare the recovery workspace: {detail}",
                RunStatus.RESTORING,
            )
        try:
            for name, content in ctx.worker_files.items():
                await self.runtime.write_file(env, f"worker/{name}", content, mode="0644")
            await self.runtime.write_file(env, "profile.json", ctx.profile_json, mode="0644")
            # Recovery Sprites are private, single-purpose and disposable; the
            # worker runs as a separate account from fs/write and must read the
            # backup. No Box or Sprites credentials enter this environment.
            await self.runtime.write_file(env, "backup.sqlite", ctx.backup_bytes, mode="0644")
        except RuntimeFileError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Could not transfer inputs to the recovery environment: {exc}",
                RunStatus.RESTORING,
            ) from exc

        argv = [
            self.runtime.python_executable,
            f"{root}/worker/worker.py",
            "--backup",
            f"{root}/backup.sqlite",
            "--profile",
            f"{root}/profile.json",
            "--out",
            f"{root}/evidence.json",
            "--work-dir",
            f"{root}/work",
        ]
        self.store.add_event(
            ctx.run_id,
            RunStatus.RESTORING.value,
            (
                "Running isolated recovery worker "
                f"(timeout {self.settings.restore_timeout_seconds}s)"
            ),
        )
        result = await self.runtime.execute(
            env, argv, timeout_seconds=self.settings.restore_timeout_seconds
        )
        if result.timed_out:
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Recovery worker timed out after {self.settings.restore_timeout_seconds}s.",
                RunStatus.RESTORING,
            )
        if result.error:
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Recovery worker execution failed: {sanitize(result.error, 400)}",
                RunStatus.RESTORING,
            )
        if result.exit_code != 0:
            tail = sanitize(result.stderr, 400)
            detail = f"Recovery worker exited with code {result.exit_code}"
            if tail:
                detail += f": {tail}"
            raise _StopRun(Verdict.INCOMPLETE, detail, RunStatus.RESTORING)

        try:
            raw_evidence = await self.runtime.read_text(
                env, "evidence.json", max_bytes=MAX_EVIDENCE_BYTES
            )
        except RuntimeFileError as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                "Recovery worker did not produce a readable evidence file.",
                RunStatus.RESTORING,
            ) from exc
        try:
            evidence = WorkerEvidence.model_validate(json.loads(raw_evidence))
        except (ValueError, ValidationError) as exc:
            raise _StopRun(
                Verdict.INCOMPLETE,
                f"Recovery worker evidence was invalid: {sanitize(exc, 300)}",
                RunStatus.RESTORING,
            ) from exc

        await self._enter(
            ctx,
            RunStatus.VERIFYING,
            f"Evaluating {len(evidence.checks)} worker checks (worker v{evidence.worker_version})",
        )
        if evidence.restore.source_sha256 != source.sha256:
            # The checks do not describe the artifact we fetched, so discard them.
            ctx.evidence = None
            raise _StopRun(
                Verdict.INCOMPLETE,
                "The worker hashed a different backup copy than the one fetched from Box; "
                "its evidence was discarded.",
                RunStatus.VERIFYING,
            )
        if (
            evidence.restore.status is CheckStatus.PASSED
            and evidence.restore.restored_sha256 != source.sha256
        ):
            ctx.evidence = None
            raise _StopRun(
                Verdict.INCOMPLETE,
                "The restored copy hash did not match the fetched backup; evidence was discarded.",
                RunStatus.VERIFYING,
            )

        ctx.evidence = evidence
        verdict = compute_verdict(evidence.checks)
        ctx.verdict = verdict
        ctx.verdict_stage = RunStatus.VERIFYING
        if verdict is Verdict.INCOMPLETE:
            if evidence.restore.status is CheckStatus.FAILED:
                ctx.error = f"Restore failed: {evidence.restore.error or 'unknown restore error'}"
            else:
                ctx.error = "Not every required check ran to completion."

        passed = sum(1 for check in evidence.checks if check.status is CheckStatus.PASSED)
        failed = [check for check in evidence.checks if check.status is CheckStatus.FAILED]
        skipped = sum(1 for check in evidence.checks if check.status is CheckStatus.SKIPPED)
        level = (
            "info" if verdict is Verdict.PASS else "error" if verdict is Verdict.FAIL else "warning"
        )
        self.store.add_event(
            ctx.run_id,
            RunStatus.VERIFYING.value,
            f"Verdict {verdict.value}: {passed} passed, {len(failed)} failed, {skipped} skipped",
            level=level,
        )
        if verdict is Verdict.FAIL and failed:
            first = failed[0]
            self.store.add_event(
                ctx.run_id,
                RunStatus.VERIFYING.value,
                f"First failed check: {first.id} — {first.observed}",
                level="error",
            )
        if ctx.error:
            self.store.add_event(ctx.run_id, RunStatus.VERIFYING.value, ctx.error, level="error")

    async def _collect(self, ctx: _RunContext) -> None:
        source = ctx.source
        staging_dir = ctx.staging_dir
        if source is None or staging_dir is None:  # pragma: no cover
            raise _StopRun(
                Verdict.INCOMPLETE,
                "Recovery pipeline lost its source artifact.",
                RunStatus.COLLECTING_EVIDENCE,
            )
        await self._enter(
            ctx,
            RunStatus.COLLECTING_EVIDENCE,
            "Re-reading the source backup from Box to confirm it is unchanged",
        )
        checked_at = iso_now()
        verify_path = staging_dir / "source-verification.sqlite"
        try:
            again = await self.box.download_backup(
                source.file_id, verify_path, max_bytes=self.settings.max_backup_bytes
            )
        except (BoxError, OSError) as exc:
            error_text = (
                str(exc)
                if isinstance(exc, BoxError)
                else "Could not store the verification download locally."
            )
            ctx.source_verification = SourceVerification(
                sha256_before=source.sha256,
                sha256_after=None,
                unchanged=None,
                checked_at=checked_at,
                error=sanitize(error_text, 400),
            )
        else:
            ctx.source_verification = SourceVerification(
                sha256_before=source.sha256,
                sha256_after=again.sha256,
                unchanged=again.sha256 == source.sha256,
                checked_at=checked_at,
                error=None,
            )

        verification = ctx.source_verification
        if verification.unchanged is True:
            self.store.add_event(
                ctx.run_id,
                RunStatus.COLLECTING_EVIDENCE.value,
                "Source backup hash unchanged after verification",
            )
        elif verification.unchanged is False:
            self.store.add_event(
                ctx.run_id,
                RunStatus.COLLECTING_EVIDENCE.value,
                "Source backup changed during verification; the result cannot be trusted.",
                level="error",
            )
        else:
            self.store.add_event(
                ctx.run_id,
                RunStatus.COLLECTING_EVIDENCE.value,
                "Could not confirm the source backup is unchanged: "
                f"{verification.error or 'unknown error'}",
                level="warning",
            )

        if ctx.verdict in {Verdict.PASS, Verdict.FAIL} and verification.unchanged is not True:
            if verification.unchanged is False:
                ctx.error = (
                    "The source backup changed while verification was running, so the evidence "
                    "is stale."
                )
            else:
                ctx.error = (
                    "The source backup could not be re-read to confirm it was unchanged: "
                    f"{verification.error or 'unknown error'}"
                )
            ctx.verdict = Verdict.INCOMPLETE
            ctx.verdict_stage = RunStatus.COLLECTING_EVIDENCE
            self.store.add_event(
                ctx.run_id, RunStatus.COLLECTING_EVIDENCE.value, ctx.error, level="error"
            )

    # ---------------------------------------------------------------- finalize

    def _build_receipt(
        self, ctx: _RunContext, verdict: Verdict, terminal: RunStatus, error: str | None
    ) -> Receipt:
        now_iso = iso_now()
        events = self.store.list_events(ctx.run_id)
        return Receipt(
            schema_version=RECEIPT_SCHEMA_VERSION,
            recovery_id=ctx.run_id,
            generated_at=now_iso,
            final_status=verdict,
            terminal_state=terminal,
            verdict_stage=ctx.verdict_stage,
            runtime_mode=ctx.runtime_mode,
            profile_id=ctx.profile.id,
            profile_version=ctx.profile.version,
            profile_title=ctx.profile.title,
            source=ctx.source,
            source_verification=ctx.source_verification,
            restore=ctx.evidence.restore if ctx.evidence else None,
            recovery_environment=ctx.environment_info,
            started_at=ctx.started_at,
            ended_at=now_iso,
            duration_ms=max(0, int((time.perf_counter() - ctx.started_perf) * 1000)),
            worker_version=ctx.evidence.worker_version if ctx.evidence else None,
            worker_duration_ms=ctx.evidence.duration_ms if ctx.evidence else None,
            checks=list(ctx.evidence.checks) if ctx.evidence else [],
            application_startup=ctx.evidence.application.startup if ctx.evidence else None,
            cleanup=ctx.cleanup,
            error=error,
            limitations=default_limitations(ctx.runtime_mode),
            timeline=[
                TimelineEntry(
                    seq=event.seq,
                    stage=event.stage,
                    message=event.message,
                    level=event.level,
                    created_at=event.created_at,
                )
                for event in events
            ],
        )

    def _store_receipt(self, ctx: _RunContext, receipt_json: str) -> None:
        self.store.update_run(ctx.run_id, receipt_json=receipt_json)
        try:
            receipts_dir = self.settings.backcheck_receipts_dir
            receipts_dir.mkdir(parents=True, exist_ok=True)
            target = receipts_dir / receipt_filename(ctx.run_id)
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_text(receipt_json, encoding="utf-8")
            os.replace(temporary, target)
        except OSError:
            logger.warning("Could not write local receipt copy for %s", ctx.run_id)

    async def _finalize(self, ctx: _RunContext) -> None:
        verdict = ctx.verdict or Verdict.INCOMPLETE
        if ctx.verdict is None and ctx.error is None:
            ctx.error = "Verification did not complete."
        final_verdict = verdict
        final_error = redact(ctx.error) if ctx.error else None
        terminal = terminal_state_for(final_verdict)

        receipt_name = receipt_filename(ctx.run_id)
        report_name = report_filename(ctx.run_id)
        delivery_status: DeliveryState = "not_started"
        delivery_error: str | None = None
        uploaded_at: str | None = None
        report_result: BoxUploadResult | None = None
        receipt_result: BoxUploadResult | None = None

        self.store.update_run(ctx.run_id, status=RunStatus.GENERATING_RECEIPT)
        self.store.add_event(
            ctx.run_id, RunStatus.GENERATING_RECEIPT.value, "Generating recovery receipt and report"
        )

        if self._closing:
            delivery_status = "failed"
            delivery_error = "Orchestrator shut down before delivery to Box."
            self.store.add_event(
                ctx.run_id,
                RunStatus.GENERATING_RECEIPT.value,
                "Box delivery skipped because BackCheck is shutting down.",
                level="warning",
            )
            if final_verdict is Verdict.PASS:
                final_verdict = Verdict.INCOMPLETE
                terminal = RunStatus.INCOMPLETE
                ctx.verdict_stage = RunStatus.GENERATING_RECEIPT
                final_error = (
                    "Receipt and report delivery to Box did not complete: orchestrator shut down."
                )
            receipt = self._build_receipt(ctx, final_verdict, terminal, final_error)
            receipt_json = render_receipt_json(receipt)
            self._store_receipt(ctx, receipt_json)
        else:
            receipt = self._build_receipt(ctx, final_verdict, terminal, final_error)
            receipt_json = render_receipt_json(receipt)
            report_html = render_report(receipt)
            self._store_receipt(ctx, receipt_json)

            self.store.update_run(ctx.run_id, status=RunStatus.UPLOADING)
            destination = "Box" if self.runtime.mode == "sprite" else "the local demo folder"
            self.store.add_event(
                ctx.run_id,
                RunStatus.UPLOADING.value,
                f"Uploading receipt and report to {destination}",
            )
            upload_errors: list[str] = []
            try:
                report_result = await self.box.upload_receipt(
                    report_name,
                    report_html.encode("utf-8"),
                    content_type="text/html; charset=utf-8",
                )
            except BoxError as exc:
                upload_errors.append(f"report: {sanitize(exc, 300)}")
            try:
                receipt_result = await self.box.upload_receipt(
                    receipt_name,
                    receipt_json.encode("utf-8"),
                    content_type="application/json",
                )
            except BoxError as exc:
                upload_errors.append(f"receipt: {sanitize(exc, 300)}")
            uploaded_count = int(report_result is not None) + int(receipt_result is not None)
            delivery_status = (
                "uploaded"
                if uploaded_count == 2
                else "partial"
                if uploaded_count == 1
                else "failed"
            )
            delivery_error = "; ".join(upload_errors) if upload_errors else None
            uploaded_at = iso_now() if uploaded_count > 0 else None

            if final_verdict is Verdict.PASS and delivery_status != "uploaded":
                final_verdict = Verdict.INCOMPLETE
                terminal = RunStatus.INCOMPLETE
                ctx.verdict_stage = RunStatus.UPLOADING
                detail = f": {delivery_error}" if delivery_error else "."
                final_error = f"Receipt and report delivery to Box did not complete{detail}"
                self.store.add_event(
                    ctx.run_id, RunStatus.UPLOADING.value, final_error, level="error"
                )
                receipt = self._build_receipt(ctx, final_verdict, terminal, final_error)
                receipt_json = render_receipt_json(receipt)
                self._store_receipt(ctx, receipt_json)
                if report_result is not None:
                    try:
                        report_html = render_report(receipt)
                        report_result = await self.box.replace_file(
                            report_result.file_id,
                            report_name,
                            report_html.encode("utf-8"),
                            content_type="text/html; charset=utf-8",
                        )
                    except BoxError as exc:
                        note = (
                            "Could not update the uploaded report to the final verdict: "
                            f"{sanitize(exc, 200)}"
                        )
                        delivery_error = f"{delivery_error}; {note}" if delivery_error else note
                        self.store.add_event(
                            ctx.run_id, RunStatus.UPLOADING.value, note, level="warning"
                        )
                if receipt_result is not None:
                    try:
                        receipt_result = await self.box.replace_file(
                            receipt_result.file_id,
                            receipt_name,
                            receipt_json.encode("utf-8"),
                            content_type="application/json",
                        )
                    except BoxError as exc:
                        note = (
                            "Could not update the uploaded receipt to the final verdict: "
                            f"{sanitize(exc, 200)}"
                        )
                        delivery_error = f"{delivery_error}; {note}" if delivery_error else note
                        self.store.add_event(
                            ctx.run_id, RunStatus.UPLOADING.value, note, level="warning"
                        )
                if uploaded_count > 0:
                    uploaded_at = iso_now()
            elif delivery_status != "uploaded" and delivery_error:
                self.store.add_event(
                    ctx.run_id,
                    RunStatus.UPLOADING.value,
                    f"Delivery to Box was {delivery_status}: {delivery_error}",
                    level="warning",
                )

        finished_at = iso_now()
        fields: dict[str, Any] = {
            "status": terminal,
            "verdict": final_verdict,
            "verdict_stage": ctx.verdict_stage,
            "finished_at": finished_at,
            "duration_ms": max(0, int((time.perf_counter() - ctx.started_perf) * 1000)),
            "error": final_error,
            "receipt_json": receipt_json,
            "delivery_status": delivery_status,
            "delivery_error": delivery_error,
            "uploaded_at": uploaded_at,
        }
        if receipt_result is not None:
            fields.update(
                receipt_file_id=receipt_result.file_id,
                receipt_file_name=receipt_result.name,
                receipt_box_url=receipt_result.web_url,
            )
        if report_result is not None:
            fields.update(
                report_file_id=report_result.file_id,
                report_file_name=report_result.name,
                report_box_url=report_result.web_url,
            )
        self.store.update_run(ctx.run_id, **fields)
        level = (
            "info"
            if final_verdict is Verdict.PASS
            else "error"
            if final_verdict is Verdict.FAIL
            else "warning"
        )
        self.store.add_event(
            ctx.run_id,
            terminal.value,
            f"Run finished: {final_verdict.value} (delivery {delivery_status})",
            level=level,
        )
        ctx.verdict = final_verdict
        ctx.error = final_error

    def _mark_finalization_failure(self, ctx: _RunContext, exc: Exception) -> None:
        message = redact(
            "BackCheck could not finish recording this run: "
            f"{type(exc).__name__}: {sanitize(exc, 300)}"
        )
        try:
            record = self.store.get_run(ctx.run_id)
            if record is None or record.status in TERMINAL_STATUSES:
                return
            finished_at = iso_now()
            try:
                duration = duration_between_ms(record.started_at or record.created_at, finished_at)
            except ValueError:
                duration = None
            stage = record.status.value
            self.store.update_run(
                ctx.run_id,
                status=RunStatus.INCOMPLETE,
                verdict=Verdict.INCOMPLETE,
                verdict_stage=stage,
                finished_at=finished_at,
                duration_ms=duration,
                error=message,
                delivery_status="failed"
                if record.delivery_status == "not_started"
                else record.delivery_status,
                delivery_error=(
                    "Finalization failed before delivery completed."
                    if record.delivery_status == "not_started"
                    else record.delivery_error
                ),
            )
            self.store.add_event(ctx.run_id, RunStatus.INCOMPLETE.value, message, level="error")
        except Exception as inner:  # noqa: BLE001 - nothing else can be done here
            logger.error(
                "Could not record finalization failure for %s: %s",
                ctx.run_id,
                sanitize(inner, 200),
            )

    # ------------------------------------------------------------------ helpers

    def _current_stage(self, run_id: str) -> RunStatus:
        record = self.store.get_run(run_id)
        if record is None:
            return RunStatus.PENDING
        return record.status

    def _remove_staging(self, staging_dir: Path | None) -> None:
        if staging_dir is None or not staging_dir.exists():
            return
        try:
            root = self.settings.backcheck_staging_dir.resolve()
            target = staging_dir.resolve()
            if target == root or root not in target.parents:
                return
            shutil.rmtree(target, ignore_errors=True)
        except OSError:  # pragma: no cover - best effort cleanup
            logger.warning("Could not remove staging directory")
