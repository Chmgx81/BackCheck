"""Domain and API models for BackCheck."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

RECOVERY_ID_RE = re.compile(r"^rcv_[0-9a-f]{12}$")


def new_recovery_id() -> str:
    return f"rcv_{uuid4().hex[:12]}"


def validate_recovery_id(value: str) -> str:
    if not RECOVERY_ID_RE.match(value):
        raise ValueError("Invalid recovery id")
    return value


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_now() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


def parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp produced by BackCheck into an aware datetime."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def duration_ms(started: datetime, ended: datetime | None = None) -> int:
    end = ended or utc_now()
    return max(0, int((end - started).total_seconds() * 1000))


def duration_between_ms(started_iso: str, ended_iso: str) -> int:
    return max(0, int((parse_iso(ended_iso) - parse_iso(started_iso)).total_seconds() * 1000))


class RunStatus(StrEnum):
    # Active pipeline stages, in order.
    PENDING = "PENDING"
    FETCHING = "FETCHING"
    STAGING = "STAGING"
    PROVISIONING = "PROVISIONING"
    RESTORING = "RESTORING"
    VERIFYING = "VERIFYING"
    COLLECTING_EVIDENCE = "COLLECTING_EVIDENCE"
    GENERATING_RECEIPT = "GENERATING_RECEIPT"
    UPLOADING = "UPLOADING"
    # Terminal states.
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    INCOMPLETE = "INCOMPLETE"
    UNSUPPORTED = "UNSUPPORTED"


ACTIVE_STATUSES: tuple[RunStatus, ...] = (
    RunStatus.PENDING,
    RunStatus.FETCHING,
    RunStatus.STAGING,
    RunStatus.PROVISIONING,
    RunStatus.RESTORING,
    RunStatus.VERIFYING,
    RunStatus.COLLECTING_EVIDENCE,
    RunStatus.GENERATING_RECEIPT,
    RunStatus.UPLOADING,
)
TERMINAL_STATUSES: frozenset[RunStatus] = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.INCOMPLETE, RunStatus.UNSUPPORTED}
)
PIPELINE_STAGES: tuple[RunStatus, ...] = (
    RunStatus.FETCHING,
    RunStatus.STAGING,
    RunStatus.PROVISIONING,
    RunStatus.RESTORING,
    RunStatus.VERIFYING,
    RunStatus.COLLECTING_EVIDENCE,
    RunStatus.GENERATING_RECEIPT,
    RunStatus.UPLOADING,
)


def is_terminal(status: RunStatus) -> bool:
    return status in TERMINAL_STATUSES


class Verdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INCOMPLETE = "INCOMPLETE"
    UNSUPPORTED = "UNSUPPORTED"


class CheckStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class CleanupStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    NOT_REQUIRED = "not_required"


class CheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    category: Literal["database", "application"]
    required: bool = True
    status: CheckStatus
    expected: str
    observed: str
    error: str | None = None
    duration_ms: int = 0


class WorkerRestore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: CheckStatus
    source_sha256: str
    restored_sha256: str | None = None
    size_bytes: int
    duration_ms: int = 0
    error: str | None = None


class ApplicationStartupEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_id: str
    status: CheckStatus
    exit_code: int | None = None
    health_status: int | None = None
    duration_ms: int = 0
    error: str | None = None
    stderr_tail: str | None = None


class WorkerApplicationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    startup: ApplicationStartupEvidence
    stopped_cleanly: bool = True
    shutdown_error: str | None = None


class WorkerEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    worker_version: str
    started_at: str
    ended_at: str
    duration_ms: int
    restore: WorkerRestore
    checks: list[CheckResult]
    application: WorkerApplicationEvidence
    warnings: list[str] = Field(default_factory=list)


class SourceArtifact(BaseModel):
    file_id: str
    filename: str
    size_bytes: int
    sha256: str
    modified_at: str | None = None


class SourceVerification(BaseModel):
    sha256_before: str
    sha256_after: str | None = None
    unchanged: bool | None = None
    checked_at: str | None = None
    error: str | None = None


class RecoveryEnvironmentInfo(BaseModel):
    name: str
    sprite_id: str | None = None
    template: str
    image: str | None = None
    backend: str | None = None
    runtime_mode: Literal["sprite", "local"]


class CleanupOutcome(BaseModel):
    status: CleanupStatus = CleanupStatus.NOT_REQUIRED
    strategy: str = "destroy"
    resource_name: str | None = None
    duration_ms: int = 0
    error: str | None = None


class TimelineEntry(BaseModel):
    seq: int = 0
    stage: str
    message: str
    level: Literal["info", "warning", "error"] = "info"
    created_at: str


class Receipt(BaseModel):
    schema_version: int = 1
    recovery_id: str
    generated_at: str
    final_status: Verdict
    terminal_state: RunStatus
    verdict_stage: RunStatus
    runtime_mode: Literal["sprite", "local"]
    profile_id: str
    profile_version: str
    profile_title: str
    source: SourceArtifact | None = None
    source_verification: SourceVerification | None = None
    restore: WorkerRestore | None = None
    recovery_environment: RecoveryEnvironmentInfo | None = None
    started_at: str
    ended_at: str
    duration_ms: int
    worker_version: str | None = None
    worker_duration_ms: int | None = None
    checks: list[CheckResult] = Field(default_factory=list)
    application_startup: ApplicationStartupEvidence | None = None
    cleanup: CleanupOutcome = Field(default_factory=CleanupOutcome)
    error: str | None = None
    limitations: list[str] = Field(default_factory=list)
    timeline: list[TimelineEntry] = Field(default_factory=list)


class UploadedArtifact(BaseModel):
    name: str
    file_id: str
    size_bytes: int | None = None
    uploaded_at: str
    box_url: str | None = None


class RunDelivery(BaseModel):
    status: Literal["not_started", "uploaded", "partial", "failed"] = "not_started"
    receipt: UploadedArtifact | None = None
    report: UploadedArtifact | None = None
    error: str | None = None


class RunEvent(BaseModel):
    seq: int
    stage: str
    level: Literal["info", "warning", "error"] = "info"
    message: str
    created_at: str


class RunSummary(BaseModel):
    id: str
    status: RunStatus
    verdict: Verdict | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    file_id: str
    backup_file_id: str | None = None
    backup_name: str | None = None
    backup_size_bytes: int | None = None
    backup_sha256: str | None = None
    profile_id: str | None = None
    profile_version: str | None = None
    runtime_mode: Literal["sprite", "local"] | None = None
    recovery_sprite_name: str | None = None
    recovery_sprite_id: str | None = None
    error: str | None = None
    delivery: RunDelivery
    receipt_available: bool = False
    report_available: bool = False


class RunDetail(BaseModel):
    run: RunSummary
    events: list[RunEvent]
    receipt: dict[str, Any] | None = None


class RunRecord(BaseModel):
    """Internal persisted run row. Not returned to the browser directly."""

    id: str
    idempotency_key: str | None = None
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    status: RunStatus = RunStatus.PENDING
    verdict: Verdict | None = None
    verdict_stage: RunStatus | None = None
    file_id: str
    backup_file_id: str | None = None
    backup_name: str | None = None
    backup_size_bytes: int | None = None
    backup_sha256: str | None = None
    backup_modified_at: str | None = None
    profile_id: str | None = None
    profile_version: str | None = None
    profile_title: str | None = None
    runtime_mode: Literal["sprite", "local"] | None = None
    recovery_sprite_name: str | None = None
    recovery_sprite_id: str | None = None
    recovery_template: str | None = None
    recovery_image: str | None = None
    recovery_backend: str | None = None
    duration_ms: int | None = None
    error: str | None = None
    receipt_json: str | None = None
    receipt_file_id: str | None = None
    receipt_file_name: str | None = None
    receipt_box_url: str | None = None
    report_file_id: str | None = None
    report_file_name: str | None = None
    report_box_url: str | None = None
    uploaded_at: str | None = None
    delivery_status: Literal["not_started", "uploaded", "partial", "failed"] = "not_started"
    delivery_error: str | None = None


class BackupItem(BaseModel):
    file_id: str
    name: str
    size_bytes: int | None = None
    modified_at: str | None = None
    supported: bool
    unsupported_reason: str | None = None


class ProfileSummary(BaseModel):
    id: str
    version: str
    title: str
    description: str
    required_tables: list[str]
    app_id: str
    launch_command_id: str


class BoxConnectionInfo(BaseModel):
    provider: str
    connected: bool
    account_name: str | None = None
    scopes: str | None = None
    error: str | None = None


class BoxWorkspaceInfo(BaseModel):
    workspace: str
    backups: str
    receipts: str


class RuntimeLimits(BaseModel):
    max_backup_size_mb: int
    restore_timeout_seconds: int
    health_check_timeout_seconds: int


class StatusResponse(BaseModel):
    service: str
    version: str
    runtime_mode: Literal["sprite", "local"]
    runtime_label: str
    public_demo: bool = False
    agent_available: bool = False
    connector: BoxConnectionInfo
    workspace: BoxWorkspaceInfo
    limits: RuntimeLimits
    profiles: list[ProfileSummary]


class BackupListResponse(BaseModel):
    files: list[BackupItem]
    workspace: BoxWorkspaceInfo


class ProfileListResponse(BaseModel):
    profiles: list[ProfileSummary]


class RunListResponse(BaseModel):
    runs: list[RunSummary]


class RunCreateRequest(BaseModel):
    file_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    profile_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.-]+$")
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class AgentPlanRequest(BaseModel):
    request: str = Field(min_length=3, max_length=500)


class AgentPlanResponse(BaseModel):
    selected_file_id: str | None
    selected_fixture: Literal["healthy", "corrupted", "incomplete"] | None
    summary: str
    rationale: str
    model: str


class ErrorResponse(BaseModel):
    detail: str
