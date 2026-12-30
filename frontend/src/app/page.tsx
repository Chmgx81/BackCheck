"use client";

import {
  ArrowDownToLine,
  ArrowUpRight,
  Check,
  CircleAlert,
  FileCheck2,
  LoaderCircle,
  RotateCw,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

type RuntimeMode = "sprite" | "local";
type RunStatus =
  | "PENDING"
  | "FETCHING"
  | "STAGING"
  | "PROVISIONING"
  | "RESTORING"
  | "VERIFYING"
  | "COLLECTING_EVIDENCE"
  | "GENERATING_RECEIPT"
  | "UPLOADING"
  | "COMPLETED"
  | "FAILED"
  | "INCOMPLETE"
  | "UNSUPPORTED";
type Verdict = "PASS" | "FAIL" | "INCOMPLETE" | "UNSUPPORTED";

type Profile = {
  id: string;
  version: string;
  title: string;
  required_tables: string[];
};

type StatusResponse = {
  runtime_mode: RuntimeMode;
  runtime_label: string;
  connector: { connected: boolean; error: string | null };
  workspace: { workspace: string; backups: string; receipts: string };
  profiles: Profile[];
};

type Backup = {
  file_id: string;
  name: string;
  size_bytes: number | null;
  modified_at: string | null;
  supported: boolean;
  unsupported_reason: string | null;
};

type RunSummary = {
  id: string;
  status: RunStatus;
  verdict: Verdict | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  backup_name: string | null;
  runtime_mode: RuntimeMode | null;
  error: string | null;
  delivery: {
    status: "not_started" | "uploaded" | "partial" | "failed";
    receipt: { name: string; box_url: string | null } | null;
    report: { name: string; box_url: string | null } | null;
    error: string | null;
  };
  receipt_available: boolean;
  report_available: boolean;
};

type RunEvent = {
  seq: number;
  stage: string;
  level: "info" | "warning" | "error";
  message: string;
  created_at: string;
};

type CheckResult = {
  id: string;
  name: string;
  category: "database" | "application";
  required: boolean;
  status: "passed" | "failed" | "skipped";
  expected: string;
  observed: string;
  error: string | null;
  duration_ms: number;
};

type RunDetail = {
  run: RunSummary;
  events: RunEvent[];
  receipt: {
    checks?: CheckResult[];
    limitations?: string[];
    source_verification?: { unchanged: boolean | null };
    cleanup?: { status: "passed" | "failed" | "not_required" };
  } | null;
};

type DashboardData = {
  status: StatusResponse;
  backups: Backup[];
  runs: RunSummary[];
};

const ACTIVE_STATUSES = new Set<RunStatus>([
  "PENDING",
  "FETCHING",
  "STAGING",
  "PROVISIONING",
  "RESTORING",
  "VERIFYING",
  "COLLECTING_EVIDENCE",
  "GENERATING_RECEIPT",
  "UPLOADING",
]);

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    cache: "no-store",
    headers: { "Content-Type": "application/json", ...init?.headers },
  });

  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try {
      const payload: unknown = await response.json();
      if (typeof payload === "object" && payload !== null && "detail" in payload) {
        const detail = (payload as { detail?: unknown }).detail;
        if (typeof detail === "string") message = detail;
      }
    } catch {
      // Keep the short status message when the server did not return JSON.
    }
    throw new Error(message);
  }

  return (await response.json()) as T;
}

function isActive(status: RunStatus): boolean {
  return ACTIVE_STATUSES.has(status);
}

function formatBytes(bytes: number | null): string {
  if (bytes === null) return "Size unavailable";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDate(value: string | null): string {
  if (!value) return "Date unavailable";
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "Date unavailable";
  return new Intl.DateTimeFormat("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
}

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.valueOf())) return "Time unavailable";
  return new Intl.DateTimeFormat("en-GB", {
    hour: "numeric",
    minute: "2-digit",
    second: "2-digit",
  }).format(date);
}

function formatDuration(milliseconds: number | null): string {
  if (milliseconds === null) return "In progress";
  if (milliseconds < 1000) return `${milliseconds} ms`;
  return `${(milliseconds / 1000).toFixed(1)} sec`;
}

function labelForStatus(status: RunStatus): string {
  if (status === "COMPLETED") return "Completed";
  if (status === "FAILED") return "Failed";
  if (status === "INCOMPLETE") return "Incomplete";
  if (status === "UNSUPPORTED") return "Unsupported";
  return status
    .toLowerCase()
    .replaceAll("_", " ")
    .replace(/^./, (letter) => letter.toUpperCase());
}

function displayFileName(name: string): string {
  return name.replaceAll("_", " ").replace(/\.sqlite$/i, "");
}

export default function Home() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [backupError, setBackupError] = useState<string | null>(null);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [runDetail, setRunDetail] = useState<RunDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [startingFileId, setStartingFileId] = useState<string | null>(null);

  const refreshDashboard = useCallback(async () => {
    setRefreshing(true);
    setLoadError(null);
    setBackupError(null);
    setHistoryError(null);

    const [statusResult, backupsResult, runsResult] = await Promise.allSettled([
      apiRequest<StatusResponse>("/api/status"),
      apiRequest<{ files: Backup[] }>("/api/backups"),
      apiRequest<{ runs: RunSummary[] }>("/api/runs?limit=30"),
    ]);

    if (statusResult.status === "rejected") {
      setLoadError(
        statusResult.reason instanceof Error
          ? statusResult.reason.message
          : "Could not reach the BACKCHECK API.",
      );
    }
    if (backupsResult.status === "rejected") {
      setBackupError(
        backupsResult.reason instanceof Error
          ? backupsResult.reason.message
          : "Could not load backups from the workspace.",
      );
    }
    if (runsResult.status === "rejected") {
      setHistoryError(
        runsResult.reason instanceof Error
          ? runsResult.reason.message
          : "Could not load recent recovery runs.",
      );
    }

    setData((current) => {
      const status = statusResult.status === "fulfilled" ? statusResult.value : current?.status;
      const backups =
        backupsResult.status === "fulfilled" ? backupsResult.value.files : current?.backups;
      const runs = runsResult.status === "fulfilled" ? runsResult.value.runs : current?.runs ?? [];
      if (!status || !backups) return null;
      return { status, backups, runs };
    });

    if (runsResult.status === "fulfilled") {
      setSelectedRunId((current) => {
        if (current && runsResult.value.runs.some((run) => run.id === current)) return current;
        const active = runsResult.value.runs.find((run) => isActive(run.status));
        return active?.id ?? runsResult.value.runs[0]?.id ?? null;
      });
    }

    setLoading(false);
    setRefreshing(false);
  }, []);

  useEffect(() => {
    const task = window.setTimeout(() => void refreshDashboard(), 0);
    return () => window.clearTimeout(task);
  }, [refreshDashboard]);

  useEffect(() => {
    if (!selectedRunId) return;

    let mounted = true;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        const detail = await apiRequest<RunDetail>(`/api/runs/${selectedRunId}`);
        if (!mounted) return;
        setRunDetail(detail);
        setDetailError(null);
        setData((current) => {
          if (!current) return current;
          return {
            ...current,
            runs: current.runs.map((run) => (run.id === detail.run.id ? detail.run : run)),
          };
        });
        if (isActive(detail.run.status)) timer = setTimeout(poll, 900);
      } catch (error) {
        if (!mounted) return;
        setDetailError(
          error instanceof Error ? error.message : "Could not load this recovery run.",
        );
      }
    };

    void poll();
    return () => {
      mounted = false;
      if (timer) clearTimeout(timer);
    };
  }, [selectedRunId]);

  const selectedProfile = data?.status.profiles[0];
  const activeRun = useMemo(
    () => data?.runs.find((run) => isActive(run.status)) ?? null,
    [data?.runs],
  );
  const recentRuns = data?.runs.slice(0, 6) ?? [];
  const canStartRun = Boolean(selectedProfile) && !activeRun && !startingFileId;
  const isLocal = data?.status.runtime_mode === "local";
  const workspace = data?.status.workspace;

  async function startRecovery(file: Backup) {
    if (!selectedProfile || !file.supported || !canStartRun) return;
    setStartingFileId(file.file_id);
    setDetailError(null);

    try {
      const result = await apiRequest<RunSummary>("/api/runs", {
        method: "POST",
        body: JSON.stringify({ file_id: file.file_id, profile_id: selectedProfile.id }),
      });
      setSelectedRunId(result.id);
      setRunDetail({ run: result, events: [], receipt: null });
      setData((current) =>
        current ? { ...current, runs: [result, ...current.runs] } : current,
      );
      void refreshDashboard();
    } catch (error) {
      setDetailError(
        error instanceof Error ? error.message : "The recovery run could not be started.",
      );
    } finally {
      setStartingFileId(null);
    }
  }

  function showRun(runId: string) {
    if (runId === selectedRunId) return;
    setSelectedRunId(runId);
    setRunDetail(null);
    setDetailError(null);
  }

  return (
    <main className="app-shell">
      <header className="masthead">
        <a className="brand" href="#top" aria-label="BACKCHECK home">
          <span className="brand-mark" aria-hidden="true">B</span>
          <span className="brand-name">BACKCHECK</span>
          <span className="brand-purpose">RECOVERY TEST</span>
        </a>
        <div className="masthead-actions">
          <span className={`runtime-state ${isLocal ? "is-local" : "is-live"}`} role="status">
            <span className="runtime-dot" />
            {data ? (isLocal ? "Local preview" : data.status.runtime_label || "Box / Sprites 2") : "Connecting"}
          </span>
          <button
            className="refresh-button"
            type="button"
            onClick={() => void refreshDashboard()}
            disabled={refreshing}
            aria-label="Refresh backup list and recent runs"
          >
            <RotateCw size={15} className={refreshing ? "spin" : ""} />
            <span>Refresh</span>
          </button>
        </div>
      </header>

      <div className="main-content" id="top">
        <section className="page-intro" aria-labelledby="page-title">
          <div className="intro-copy">
            <p className="eyebrow">BACKUP RECOVERY / SQLITE</p>
            <h1 id="page-title">Will this backup restore?</h1>
            <p className="intro-description">
              Choose a file. BACKCHECK tests a copy, checks whether the app can read it, and saves the evidence.
            </p>
          </div>
          <span className="intro-rule" aria-hidden="true" />
        </section>

        {isLocal && (
          <div className="mode-notice" role="status">
            <strong>Local preview.</strong>
            <span>Runs use a local folder and process. This does not prove Sprite isolation or Box delivery.</span>
          </div>
        )}

        {loadError && (
          <div className="error-banner" role="alert">
            <CircleAlert size={17} />
            <p><strong>BACKCHECK API is unavailable.</strong> {loadError}</p>
            <button type="button" onClick={() => void refreshDashboard()}>Retry</button>
          </div>
        )}

        <dl className="context-line" aria-label="Current workspace and check profile">
          <div>
            <dt>Workspace</dt>
            <dd>{workspace ? `${workspace.workspace} / ${workspace.backups}` : "Loading…"}</dd>
          </div>
          <div>
            <dt>Connector</dt>
            <dd>
              {data
                ? data.status.connector.connected
                  ? isLocal ? "Local demo files" : "Box connected"
                  : "Not connected"
                : "Checking…"}
            </dd>
            {data?.status.connector.error && <small>{data.status.connector.error}</small>}
          </div>
          <div>
            <dt>Check profile</dt>
            <dd>{selectedProfile ? `${selectedProfile.title} · v${selectedProfile.version}` : "Loading…"}</dd>
          </div>
        </dl>

        <div className="workbench">
          <section className="backup-section" id="backups" aria-labelledby="backups-title">
            <div className="section-heading">
              <div>
                <p className="eyebrow">FILES</p>
                <h2 id="backups-title">Available backups</h2>
              </div>
              {!loading && <span className="item-count">{data?.backups.length ?? 0}</span>}
            </div>

            {backupError && data?.backups.length ? (
              <p className="inline-warning" role="status">Could not refresh the list. Showing the last loaded files.</p>
            ) : null}

            {loading && !data ? (
              <div className="backup-loading" aria-busy="true" aria-label="Loading backups">
                <span /><span /><span />
              </div>
            ) : backupError && !data?.backups.length ? (
              <div className="list-message" role="alert">
                <strong>Backups did not load.</strong>
                <span>{backupError}</span>
                <button type="button" onClick={() => void refreshDashboard()}>Try again</button>
              </div>
            ) : data?.backups.length ? (
              <ul className="backup-list">
                {data.backups.map((file) => {
                  const pending = startingFileId === file.file_id;
                  return (
                    <li className={`backup-row ${file.supported ? "" : "is-unsupported"}`} key={file.file_id}>
                      <div className="backup-copy">
                        <div className="backup-name-line">
                          <h3 title={file.name}>{displayFileName(file.name)}</h3>
                          {file.name.startsWith("demo_orders_") && <span className="sample-label">SAMPLE</span>}
                        </div>
                        <p>{formatBytes(file.size_bytes)} <span aria-hidden="true">·</span> {formatDate(file.modified_at)}</p>
                        {!file.supported && <small>{file.unsupported_reason ?? "This file is not supported by the active profile."}</small>}
                      </div>
                      {file.supported ? (
                        <button
                          className="verify-button"
                          type="button"
                          onClick={() => void startRecovery(file)}
                          disabled={!canStartRun}
                          aria-label={`Test recovery from ${file.name}`}
                        >
                          {pending ? <LoaderCircle size={15} className="spin" /> : activeRun ? null : <span className="button-arrow" aria-hidden="true">↗</span>}
                          {pending ? "Starting" : activeRun ? "Run in progress" : "Test recovery"}
                        </button>
                      ) : (
                        <span className="unsupported-label">Not supported</span>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : (
              <div className="list-message">
                <strong>No backups in this folder.</strong>
                <span>Add a SQLite file to <code>{workspace?.backups ?? "the backup folder"}</code>, then refresh.</span>
                <button type="button" onClick={() => void refreshDashboard()}>Refresh list</button>
              </div>
            )}

            <p className="source-note"><Check size={14} /> The source file is never changed. BACKCHECK tests a copy.</p>
          </section>

          <section className="result-section" id="latest-result" aria-labelledby="result-title">
            <div className="section-heading">
              <div>
                <p className="eyebrow">RESULT</p>
                <h2 id="result-title">Recovery report</h2>
              </div>
              {runDetail && <time className="result-date" dateTime={runDetail.run.finished_at ?? runDetail.run.created_at}>{formatDate(runDetail.run.finished_at ?? runDetail.run.created_at)}</time>}
            </div>

            {runDetail ? (
              <RunResult detail={runDetail} detailError={detailError} />
            ) : selectedRunId ? (
              <div className="result-loading" role="status"><LoaderCircle size={16} className="spin" /> Loading run evidence…</div>
            ) : detailError ? (
              <div className="list-message" role="alert"><strong>Run did not start.</strong><span>{detailError}</span></div>
            ) : (
              <div className="result-empty">
                <p>Choose a backup and run the test.</p>
                <span>The verdict, checks, and receipt will appear here.</span>
              </div>
            )}
          </section>
        </div>

        <section className="history-section" id="history" aria-labelledby="history-title">
          <div className="section-heading">
            <div>
              <p className="eyebrow">PAST TESTS</p>
              <h2 id="history-title">Recent runs</h2>
            </div>
            {historyError && <span className="history-error" role="status">History could not refresh.</span>}
          </div>
          {recentRuns.length ? (
            <ul className="history-list">
              {recentRuns.map((run) => (
                <li key={run.id}>
                  <button
                    className={`history-row ${selectedRunId === run.id ? "is-selected" : ""}`}
                    type="button"
                    onClick={() => showRun(run.id)}
                    aria-pressed={selectedRunId === run.id}
                  >
                    <span className="history-name">{displayFileName(run.backup_name ?? "Unknown backup")}</span>
                    <span className="history-time">{formatDate(run.started_at ?? run.created_at)}</span>
                    <span className="history-duration">{formatDuration(run.duration_ms)}</span>
                    <span className={`history-verdict verdict-${(run.verdict ?? "running").toLowerCase()}`}>
                      {run.verdict ?? labelForStatus(run.status)}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="history-empty">No runs yet. A recovery record will appear here after the first test.</p>
          )}
        </section>

        <footer className="page-footer">
          <span>BACKCHECK / RECOVERY TEST</span>
          <span>Database checks and application checks are shown separately in each report.</span>
        </footer>
      </div>
    </main>
  );
}

function RunResult({ detail, detailError }: { detail: RunDetail; detailError: string | null }) {
  const { run, events, receipt } = detail;
  const checks = receipt?.checks ?? [];
  const active = isActive(run.status);
  const passed = checks.filter((check) => check.status === "passed").length;
  const result = run.verdict ?? labelForStatus(run.status);
  const sourceUnchanged = receipt?.source_verification?.unchanged;
  const cleanup = receipt?.cleanup?.status;
  const delivery = run.delivery.status;
  const className = run.verdict ? `result-${run.verdict.toLowerCase()}` : "result-active";

  const proof = [
    {
      label: "Source backup",
      value:
        sourceUnchanged === true
          ? "Hash unchanged"
          : sourceUnchanged === false
            ? "Hash changed"
            : active
              ? "Final hash check pending"
              : "No final hash check recorded",
      state: sourceUnchanged === true ? "pass" : sourceUnchanged === false ? "fail" : "pending",
    },
    {
      label: run.runtime_mode === "sprite" ? "Recovery Sprite" : "Local process",
      value:
        cleanup === "passed"
          ? run.runtime_mode === "sprite"
            ? "Destroyed after the test"
            : "Closed after the test"
          : cleanup === "failed"
            ? "Cleanup needs attention"
            : active
              ? "Cleanup is still pending"
              : "No cleanup result recorded",
      state: cleanup === "passed" ? "pass" : cleanup === "failed" ? "fail" : "pending",
    },
    {
      label: "Receipt",
      value:
        delivery === "uploaded"
          ? run.runtime_mode === "local"
            ? "Saved to the local demo folder"
            : "Saved to Box"
          : delivery === "failed"
            ? "Delivery failed"
            : delivery === "partial"
              ? "Partly delivered"
              : active
                ? "Being prepared"
                : "Not delivered",
      state: delivery === "uploaded" ? "pass" : delivery === "failed" ? "fail" : "pending",
    },
  ];

  return (
    <div className={`run-detail ${className}`} aria-live="polite">
      <div className="result-summary">
        <strong className="result-word">{result}</strong>
        <div className="result-copy">
          <h3 title={run.backup_name ?? undefined}>{displayFileName(run.backup_name ?? "Backup file")}</h3>
          <p>
            {checks.length
              ? `${passed} of ${checks.length} checks passed`
              : active
                ? `${labelForStatus(run.status)} is in progress`
                : "No check results were recorded"}
            <span aria-hidden="true"> · </span>{formatDuration(run.duration_ms)}
          </p>
        </div>
      </div>

      {active && <p className="active-stage"><LoaderCircle size={14} className="spin" /> {labelForStatus(run.status)}. Keep this page open to follow the test.</p>}
      {detailError && <p className="run-error" role="status"><CircleAlert size={15} /> {detailError}</p>}
      {run.error && <p className="run-error" role="alert"><CircleAlert size={15} /> {run.error}</p>}

      <dl className="proof-lines" aria-label="Run guarantees">
        {proof.map((item) => (
          <div key={item.label} className={`proof-line proof-${item.state}`}>
            <dt>{item.label}</dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>

      <div className="checks-section">
        <div className="checks-heading">
          <h3>Checks</h3>
          {checks.length > 0 && <span>{passed} / {checks.length} passed</span>}
        </div>
        {checks.length > 0 ? (
          <ul className="check-list">
            {checks.map((check) => (
              <li className={`check-row check-${check.status}`} key={check.id}>
                <div className="check-main">
                  <strong>{check.name}</strong>
                  <span>{check.category === "database" ? "Database" : "Application"} · {check.required ? "required" : "optional"}</span>
                </div>
                <p title={check.error ?? check.observed}>{check.error ?? check.observed}</p>
                <span className="check-status">{check.status === "passed" ? "PASS" : check.status === "failed" ? "FAIL" : "SKIPPED"}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="checks-empty">{active ? "Checks will appear after the backup is restored." : "This run has no recorded checks."}</p>
        )}
      </div>

      {events.length > 0 && (
        <details className="trace-details" open={active}>
          <summary>
            <span>Restore trace</span>
            <span>{events.length} events</span>
          </summary>
          <ol className="trace-list">
            {events.slice(-6).map((event) => (
              <li key={`${event.seq}-${event.created_at}`} className={`trace-row trace-${event.level}`}>
                <time dateTime={event.created_at}>{formatTime(event.created_at)}</time>
                <span>{labelForStatus(event.stage as RunStatus)}</span>
                <p>{event.message}</p>
              </li>
            ))}
          </ol>
        </details>
      )}

      {(run.receipt_available || run.report_available) && (
        <div className="receipt-line">
          <span className="receipt-label">Evidence</span>
          <div className="receipt-links">
            {run.receipt_available && (
              <a href={`/api/runs/${run.id}/receipt`} target="_blank" rel="noreferrer">
                <ArrowDownToLine size={14} /> Receipt <ArrowUpRight size={12} />
              </a>
            )}
            {run.report_available && (
              <a href={`/api/runs/${run.id}/report`} target="_blank" rel="noreferrer">
                <FileCheck2 size={14} /> Report <ArrowUpRight size={12} />
              </a>
            )}
          </div>
          <span className={`delivery-state delivery-${delivery}`}>
            {delivery === "uploaded"
              ? run.runtime_mode === "local" ? "Saved locally" : "Saved to Box"
              : delivery === "failed" ? "Delivery failed" : delivery === "partial" ? "Partly delivered" : "Preparing"}
          </span>
        </div>
      )}

      {receipt?.limitations && receipt.limitations.length > 0 && (
        <details className="limits-details">
          <summary>What this result cannot prove</summary>
          <ul>{receipt.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul>
        </details>
      )}

      <p className="run-id">Run {run.id} <span>·</span> {run.runtime_mode === "local" ? "Local process" : run.runtime_mode === "sprite" ? "Disposable Sprite" : "Runtime unavailable"}</p>
    </div>
  );
}
