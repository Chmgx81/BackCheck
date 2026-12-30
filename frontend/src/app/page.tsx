"use client";

import {
  Activity,
  ArrowDownToLine,
  ArrowUpRight,
  Check,
  CheckCircle2,
  ChevronRight,
  CircleAlert,
  CircleHelp,
  Clock3,
  Database,
  FileCheck2,
  FileWarning,
  FolderOpen,
  HardDrive,
  LoaderCircle,
  RotateCw,
  ShieldCheck,
  Sparkles,
  XCircle,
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
  description: string;
  required_tables: string[];
  app_id: string;
  launch_command_id: string;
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
  return new Intl.DateTimeFormat("en", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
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
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [runDetail, setRunDetail] = useState<RunDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [startingFileId, setStartingFileId] = useState<string | null>(null);

  const refreshDashboard = useCallback(async () => {
    setRefreshing(true);
    setLoadError(null);
    setBackupError(null);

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

    setData((current) => {
      const status = statusResult.status === "fulfilled" ? statusResult.value : current?.status;
      const backups =
        backupsResult.status === "fulfilled" ? backupsResult.value.files : current?.backups;
      const runs = runsResult.status === "fulfilled" ? runsResult.value.runs : current?.runs ?? [];
      if (!status || !backups || !runs) return null;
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

  async function startRecovery(file: Backup) {
    if (!selectedProfile || !file.supported || !canStartRun) return;
    setStartingFileId(file.file_id);
    setDetailError(null);
    try {
      const result = await apiRequest<RunSummary>("/api/runs", {
        method: "POST",
        body: JSON.stringify({
          file_id: file.file_id,
          profile_id: selectedProfile.id,
        }),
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

  const workspace = data?.status.workspace;
  const isLocal = data?.status.runtime_mode === "local";

  return (
    <main className="app-shell">
      <aside className="sidebar" aria-label="Main navigation">
        <a className="brand" href="#top" aria-label="BACKCHECK home">
          <span className="brand-mark"><ShieldCheck size={19} strokeWidth={2.1} /></span>
          <span className="brand-word">BACKCHECK<span>RECOVERY DESK</span></span>
        </a>

        <div className="sidebar-section-label">WORKSPACE</div>
        <nav className="primary-nav">
          <a className="nav-link is-current" href="#backups" aria-current="page">
            <HardDrive size={17} /> <span>Recovery</span>
            <span className="nav-dot" />
          </a>
          <a className="nav-link" href="#history">
            <Activity size={17} /> <span>Run history</span>
            {recentRuns.length > 0 && <span className="nav-count">{recentRuns.length}</span>}
          </a>
        </nav>

        <div className="sidebar-spacer" />

        <section className="sidebar-connection" aria-label="Box connector">
          <div className="connection-topline">
            <span className="connector-icon"><FolderOpen size={16} /></span>
            <span>{isLocal ? "DEMO WORKSPACE" : "BOX CONNECTOR"}</span>
            <span className={`connection-dot ${data?.status.connector.connected ? "is-on" : ""}`} />
          </div>
          <strong>{data ? (data.status.connector.connected ? (isLocal ? "Demo files ready" : "Connected") : "Not connected") : "Checking…"}</strong>
          <p>{workspace ? `${workspace.workspace} / ${workspace.backups}` : "Waiting for workspace status"}</p>
          {data && !data.status.connector.connected && data.status.connector.error && (
            <p className="sidebar-error">{data.status.connector.error}</p>
          )}
        </section>

        <div className="sidebar-footnote">
          <span className="footnote-mark"><ShieldCheck size={14} /></span>
          Every verdict is based on checks you can inspect.
        </div>
      </aside>

      <div className="main-column" id="top">
        <header className="topbar">
          <div className="breadcrumb"><span>Workspace</span><ChevronRight size={14} /><strong>Recovery</strong></div>
          <div className="topbar-actions">
            <span className={`runtime-pill ${isLocal ? "is-local" : "is-live"}`}>
              <span className="pill-dot" />
              {data ? (isLocal ? "LOCAL PREVIEW" : "SPRITES 2") : "CONNECTING"}
            </span>
            <button className="icon-button refresh-button" onClick={() => void refreshDashboard()} disabled={refreshing} aria-label="Refresh dashboard">
              <RotateCw size={16} className={refreshing ? "spin" : ""} />
            </button>
          </div>
        </header>

        <div className="main-content">
          <section className="page-heading" aria-labelledby="page-title">
            <div className="heading-copy">
              <div className="eyebrow"><span className="eyebrow-rule" /> BACKUP RECOVERY / SQLITE</div>
              <h1 id="page-title">Make recovery<br className="desktop-break" /> a fact.</h1>
              <p>Your backup says it ran. Now ask it to prove the restore.</p>
            </div>
            <div className="heading-seal" aria-hidden="true">
              <span className="seal-orbit orbit-one" />
              <span className="seal-orbit orbit-two" />
              <span className="seal-core"><Check size={24} strokeWidth={2.4} /></span>
              <span className="seal-label">NO GUESSWORK<br />JUST EVIDENCE</span>
            </div>
          </section>

          {isLocal && (
            <div className="mode-notice" role="status">
              <span className="notice-icon"><CircleHelp size={17} /></span>
              <div><strong>Local preview is on.</strong> Files use a local demo folder and recovery runs use a local process. This mode is for trying the flow, not an isolation boundary.</div>
              <span className="notice-tag">DEVELOPMENT MODE</span>
            </div>
          )}

          {loadError && (
            <div className="error-banner" role="alert">
              <CircleAlert size={18} />
              <div><strong>Could not reach the dashboard API.</strong><span>{loadError} Check that the backend is running, then retry.</span></div>
              <button className="text-button" onClick={() => void refreshDashboard()}>Retry</button>
            </div>
          )}

          <section className="workspace-strip" aria-label="Workspace and verification profile">
            <div className="workspace-path">
              <span className="strip-icon"><FolderOpen size={16} /></span>
              <div><span className="strip-label">BACKUP WORKSPACE</span><strong>{workspace ? `${workspace.workspace} / ${workspace.backups}` : "Loading workspace…"}</strong></div>
            </div>
            <span className="strip-divider" />
            <div className="profile-summary">
              <span className="strip-icon profile-icon"><FileCheck2 size={16} /></span>
              <div><span className="strip-label">ACTIVE CHECK PROFILE</span><strong>{selectedProfile ? `${selectedProfile.title} · v${selectedProfile.version}` : "Loading profile…"}</strong></div>
            </div>
            <span className="profile-tables">{selectedProfile ? `${selectedProfile.required_tables.length} required tables` : ""}</span>
          </section>

          <div className="content-grid">
            <div className="library-column">
              <section className="panel backup-panel" id="backups" aria-labelledby="backups-title">
              <div className="panel-heading">
                <div>
                  <div className="section-kicker">01 / SELECT A BACKUP</div>
                  <h2 id="backups-title">Backup library</h2>
                </div>
                <div className="file-count"><span>{loading ? "—" : data?.backups.length ?? 0}</span> FILES</div>
              </div>

              <div className="library-toolbar">
                <div className="library-location"><FolderOpen size={14} /><span>{workspace?.backups ?? "Box backup folder"}</span></div>
                <div className="supported-label"><span /> SQLite profile</div>
              </div>

              {loading && !data ? (
                <div className="backup-list" aria-label="Loading backups" aria-busy="true">
                  {[0, 1, 2].map((item) => <div className="backup-skeleton" key={item}><span /><span /><span /></div>)}
                </div>
              ) : backupError && !data?.backups.length ? (
                <div className="empty-state error-state">
                  <span className="empty-icon"><FileWarning size={21} /></span>
                  <strong>Backups did not load</strong>
                  <p>{backupError}</p>
                  <button className="outline-button" onClick={() => void refreshDashboard()}><RotateCw size={15} /> Try again</button>
                </div>
              ) : data?.backups.length ? (
                <div className="backup-list">
                  {data.backups.map((file) => {
                    const isDemo = file.name.startsWith("demo_orders_");
                    const pending = startingFileId === file.file_id;
                    return (
                      <article className={`backup-row ${!file.supported ? "is-unsupported" : ""}`} key={file.file_id}>
                        <div className="file-type-icon"><Database size={18} /></div>
                        <div className="file-main">
                          <div className="file-title-line">
                            <h3 title={file.name}>{displayFileName(file.name)}</h3>
                            {isDemo && <span className="demo-tag"><Sparkles size={11} /> DEMO DATA</span>}
                          </div>
                          <div className="file-meta"><span>{formatBytes(file.size_bytes)}</span><span>{formatDate(file.modified_at)}</span></div>
                          {!file.supported && <p className="unsupported-reason">{file.unsupported_reason ?? "This file is not supported by the active profile."}</p>}
                        </div>
                        <div className="file-action">
                          {file.supported ? (
                            <button className="run-button" onClick={() => void startRecovery(file)} disabled={!canStartRun} aria-label={`Verify ${file.name}`}>
                              {pending ? <LoaderCircle size={15} className="spin" /> : activeRun ? <Clock3 size={15} /> : <ShieldCheck size={15} />}
                              <span>{pending ? "Starting" : activeRun ? "Run in progress" : "Verify backup"}</span>
                              {!pending && !activeRun && <ArrowUpRight size={14} className="button-arrow" />}
                            </button>
                          ) : <span className="unsupported-tag">NOT SUPPORTED</span>}
                        </div>
                      </article>
                    );
                  })}
                </div>
              ) : (
                <div className="empty-state">
                  <span className="empty-icon"><FolderOpen size={21} /></span>
                  <strong>No backups here yet</strong>
                  <p>Add a SQLite backup to <code>{workspace?.backups ?? "the backup folder"}</code>, then refresh this list.</p>
                  <button className="outline-button" onClick={() => void refreshDashboard()}><RotateCw size={15} /> Refresh files</button>
                </div>
              )}

              <div className="panel-footnote"><ShieldCheck size={15} /><span>Runs inspect a copy. The source backup stays unchanged.</span></div>
              </section>
              {runDetail && <ProofSummary detail={runDetail} />}
            </div>

            <section className="panel run-panel" aria-labelledby="run-title">
              <div className="panel-heading run-heading">
                <div><div className="section-kicker">02 / RECOVERY TRACE</div><h2 id="run-title">Run detail</h2></div>
                {runDetail && <span className={`run-state ${runDetail.run.verdict ? `verdict-${runDetail.run.verdict.toLowerCase()}` : "state-active"}`} aria-live="polite">
                  {isActive(runDetail.run.status) && <LoaderCircle size={13} className="spin" />}
                  {runDetail.run.verdict ?? labelForStatus(runDetail.run.status)}
                </span>}
              </div>

              {runDetail ? (
                <RunResult detail={runDetail} detailError={detailError} />
              ) : (
                <div className="run-empty">
                  <div className="empty-art"><span className="empty-art-ring ring-a" /><span className="empty-art-ring ring-b" /><span className="empty-art-center"><ShieldCheck size={23} /></span><span className="empty-art-spark spark-a" /><span className="empty-art-spark spark-b" /></div>
                  <span className="empty-overline">READY WHEN YOU ARE</span>
                  <h3>Pick a backup<br />to begin.</h3>
                  <p>Choose a file from your library. BACKCHECK restores it, runs the profile checks, then builds a receipt.</p>
                  {loadError && <span className="run-inline-error">{loadError}</span>}
                </div>
              )}
            </section>
          </div>

          <section className="history-section" id="history" aria-labelledby="history-title">
            <div className="history-heading">
              <div><div className="section-kicker">03 / AUDIT TRAIL</div><h2 id="history-title">Recent runs</h2></div>
              <span className="history-caption">Receipts are generated from the run evidence.</span>
            </div>
            {recentRuns.length ? (
              <div className="history-table-wrap">
                <table className="history-table">
                  <thead><tr><th scope="col">BACKUP</th><th scope="col">STARTED</th><th scope="col">RUNTIME</th><th scope="col">RESULT</th><th scope="col"><span className="visually-hidden">Open run</span></th></tr></thead>
                  <tbody>
                    {recentRuns.map((run) => <tr key={run.id} className={selectedRunId === run.id ? "is-selected" : ""}>
                      <td><button className="history-file" onClick={() => setSelectedRunId(run.id)}><span className="history-file-icon"><Database size={14} /></span><span><strong>{displayFileName(run.backup_name ?? "Unknown backup")}</strong><small>{run.id}</small></span></button></td>
                      <td className="history-date" data-label="STARTED">{formatDate(run.started_at ?? run.created_at)}</td>
                      <td className="history-duration" data-label="RUNTIME">{formatDuration(run.duration_ms)}</td>
                      <td data-label="RESULT"><VerdictBadge run={run} /></td>
                      <td className="history-open"><button className="row-open-button" onClick={() => setSelectedRunId(run.id)} aria-label={`View run ${run.id}`}><ChevronRight size={16} /></button></td>
                    </tr>)}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="history-empty"><span><Activity size={18} /></span><p>Your recovery runs will appear here, with their verdict and receipt status.</p></div>
            )}
          </section>

          <footer className="page-footer"><span>BACKCHECK <i>·</i> RECOVERY, VERIFIED</span><span>Evidence first. Verdict second.</span></footer>
        </div>
      </div>
    </main>
  );
}

function VerdictBadge({ run }: { run: RunSummary }) {
  if (run.verdict) {
    const Icon = run.verdict === "PASS" ? CheckCircle2 : run.verdict === "FAIL" ? XCircle : CircleAlert;
    return <span className={`verdict-badge verdict-${run.verdict.toLowerCase()}`}><Icon size={14} /> {run.verdict}</span>;
  }
  return <span className="verdict-badge verdict-running"><LoaderCircle size={13} className="spin" /> {labelForStatus(run.status)}</span>;
}

function ProofSummary({ detail }: { detail: RunDetail }) {
  const { run, receipt } = detail;
  const unchanged = receipt?.source_verification?.unchanged;
  const cleanup = receipt?.cleanup?.status;
  const delivered = run.delivery.status === "uploaded";

  const rows = [
    {
      icon: unchanged === true ? CheckCircle2 : unchanged === false ? XCircle : CircleAlert,
      label: "Source backup",
      value:
        unchanged === true
          ? "Hash unchanged after verification"
          : unchanged === false
            ? "Hash changed during verification"
            : isActive(run.status)
              ? "Final hash check is pending"
              : "No final hash check recorded",
      tone: unchanged === true ? "good" : unchanged === false ? "bad" : "pending",
    },
    {
      icon: cleanup === "passed" ? CheckCircle2 : cleanup === "failed" ? XCircle : CircleHelp,
      label: run.runtime_mode === "sprite" ? "Recovery Sprite" : "Local process",
      value:
        cleanup === "passed"
          ? run.runtime_mode === "sprite"
            ? "Destroyed after verification"
            : "Closed after verification"
          : cleanup === "failed"
            ? "Cleanup needs attention"
            : isActive(run.status)
              ? "Cleanup happens before receipt"
              : "Cleanup status not recorded",
      tone: cleanup === "passed" ? "good" : cleanup === "failed" ? "bad" : "pending",
    },
    {
      icon: delivered ? CheckCircle2 : run.delivery.status === "failed" ? XCircle : FileCheck2,
      label: "Evidence receipt",
      value:
        delivered
          ? run.runtime_mode === "local"
            ? "Saved to demo folder"
            : "Saved to Box"
          : run.delivery.status === "failed"
            ? "Delivery failed"
            : isActive(run.status)
              ? "Receipt is being prepared"
              : "No receipt delivered",
      tone: delivered ? "good" : run.delivery.status === "failed" ? "bad" : "pending",
    },
  ];

  return (
    <section className="panel proof-panel" aria-labelledby="proof-title">
      <div className="proof-heading">
        <div><div className="section-kicker">EVIDENCE / RUN GUARANTEES</div><h2 id="proof-title">What this run leaves behind</h2></div>
        <ShieldCheck size={17} />
      </div>
      <ul className="proof-list">
        {rows.map(({ icon: Icon, label, value, tone }) => (
          <li className={`proof-row proof-${tone}`} key={label}>
            <span className="proof-row-icon"><Icon size={15} /></span>
            <span className="proof-row-copy"><strong>{label}</strong><span>{value}</span></span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function RunResult({ detail, detailError }: { detail: RunDetail; detailError: string | null }) {
  const { run, events, receipt } = detail;
  const checks = receipt?.checks ?? [];
  const active = isActive(run.status);
  const resultClass = run.verdict ? `result-${run.verdict.toLowerCase()}` : "result-active";

  return (
    <div className={`run-result ${resultClass}`}>
      <div className="run-summary-card">
        <span className="summary-icon">
          {run.verdict === "PASS" ? <CheckCircle2 size={21} /> : run.verdict === "FAIL" ? <XCircle size={21} /> : active ? <LoaderCircle size={21} className="spin" /> : <CircleAlert size={21} />}
        </span>
        <div className="summary-copy">
          <span className="summary-overline">{run.verdict ? "RECOVERY VERDICT" : active ? "RECOVERY IN PROGRESS" : "RECOVERY STATUS"}</span>
          <strong>{run.verdict ?? labelForStatus(run.status)}</strong>
          <span className="summary-file" title={run.backup_name ?? undefined}>{run.backup_name ?? "Backup file"}</span>
        </div>
        <div className="summary-time"><Clock3 size={14} /><span>{formatDuration(run.duration_ms)}</span></div>
      </div>

      {active && (
        <div className="progress-track" aria-label={`Recovery is ${labelForStatus(run.status).toLowerCase()}`}>
          <span className="progress-fill" />
        </div>
      )}

      <div className="trace-heading"><span>RECOVERY TRACE</span><span>{events.length ? `${events.length} EVENTS` : "WAITING FOR EVENTS"}</span></div>
      {events.length ? (
        <ol className="event-list">
          {events.slice(-5).map((event, index, list) => (
            <li className={`event-row event-${event.level} ${index === list.length - 1 && active ? "is-current" : ""}`} key={`${event.seq}-${event.created_at}`}>
              <span className="event-marker">{event.level === "error" ? <XCircle size={13} /> : event.level === "warning" ? <CircleAlert size={13} /> : index === list.length - 1 && active ? <LoaderCircle size={13} className="spin" /> : <Check size={12} />}</span>
              <span className="event-copy"><strong>{labelForStatus(event.stage as RunStatus)}</strong><span>{event.message}</span></span>
              <time dateTime={event.created_at}>{new Intl.DateTimeFormat("en", { hour: "numeric", minute: "2-digit", second: "2-digit" }).format(new Date(event.created_at))}</time>
            </li>
          ))}
        </ol>
      ) : (
        <div className="trace-placeholder"><span className="trace-placeholder-dot" /><span>{active ? "Preparing isolated recovery…" : "No stage events were recorded."}</span></div>
      )}

      {detailError && <div className="detail-error" role="status"><CircleAlert size={15} /> {detailError}</div>}
      {run.error && <div className="run-error-copy"><CircleAlert size={15} /><span>{run.error}</span></div>}

      {checks.length > 0 && (
        <div className="checks-block">
          <div className="trace-heading checks-heading"><span>VERIFICATION CHECKS</span><span>{checks.filter((check) => check.status === "passed").length}/{checks.length} PASSED</span></div>
          <ul className="check-list">
            {checks.map((check) => <li className={`check-row check-${check.status}`} key={check.id}>
              <span className="check-status-icon">{check.status === "passed" ? <CheckCircle2 size={15} /> : check.status === "failed" ? <XCircle size={15} /> : <CircleHelp size={15} />}</span>
              <span className="check-name"><strong>{check.name}</strong><small>{check.category} {check.required ? "· required" : "· optional"}</small></span>
              <span className="check-observed" title={check.error ?? check.observed}>{check.error ?? check.observed}</span>
            </li>)}
          </ul>
        </div>
      )}

      {(run.receipt_available || run.report_available) && (
        <div className="artifact-actions">
          {run.receipt_available && <a className="artifact-link" href={`/api/runs/${run.id}/receipt`} target="_blank" rel="noreferrer"><ArrowDownToLine size={15} /> Open receipt <ArrowUpRight size={12} /></a>}
          {run.report_available && <a className="artifact-link" href={`/api/runs/${run.id}/report`} target="_blank" rel="noreferrer"><FileCheck2 size={15} /> Open report <ArrowUpRight size={12} /></a>}
          <span className={`delivery-state delivery-${run.delivery.status}`}><span />{run.runtime_mode === "local" ? (run.delivery.status === "uploaded" ? "Saved to demo folder" : "Local receipt pending") : run.delivery.status === "uploaded" ? "Saved to Box" : run.delivery.status === "partial" ? "Partly saved" : run.delivery.status === "failed" ? "Delivery failed" : "Receipt pending"}</span>
        </div>
      )}

      {receipt?.limitations && receipt.limitations.length > 0 && (
        <details className="limitations"><summary>What this result cannot prove <ChevronRight size={14} /></summary><ul>{receipt.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul></details>
      )}

      <div className="run-footer"><span>RUN ID <code>{run.id}</code></span><span>{run.runtime_mode === "local" ? "LOCAL PROCESS" : run.runtime_mode === "sprite" ? "DISPOSABLE SPRITE" : "RUNTIME PENDING"}</span></div>
    </div>
  );
}
