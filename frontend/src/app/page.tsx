"use client";

import {
  ArrowDownToLine,
  ArrowUpRight,
  Check,
  ChevronDown,
  CircleAlert,
  FileCheck2,
  Database,
  FileText,
  History,
  Info,
  LayoutDashboard,
  LoaderCircle,
  RotateCw,
  Sparkles,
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

type FixtureExpectation = {
  fileName: string;
  label: string;
  kind: string;
  order: number;
  verdict: "PASS" | "FAIL";
  explanation: string;
};

const DEMO_FIXTURES: FixtureExpectation[] = [
  {
    fileName: "demo_orders_healthy.sqlite",
    label: "Healthy backup",
    kind: "Complete orders",
    order: 0,
    verdict: "PASS",
    explanation: "The required order data is present. All 13 database and app checks should pass.",
  },
  {
    fileName: "demo_orders_corrupted.sqlite",
    label: "Corrupted backup",
    kind: "Damaged SQLite file",
    order: 1,
    verdict: "FAIL",
    explanation: "The SQLite file is damaged. The integrity check should stop the run.",
  },
  {
    fileName: "demo_orders_incomplete.sqlite",
    label: "Incomplete backup",
    kind: "One order is missing",
    order: 2,
    verdict: "FAIL",
    explanation: "SQLite opens, but an order is missing. The app check should catch it.",
  },
];

type Profile = {
  id: string;
  version: string;
  title: string;
  required_tables: string[];
};

type StatusResponse = {
  runtime_mode: RuntimeMode;
  runtime_label: string;
  public_demo: boolean;
  agent_available: boolean;
  connector: { connected: boolean; error: string | null };
  workspace: { workspace: string; backups: string; receipts: string };
  profiles: Profile[];
};

type AgentPlan = {
  selected_file_id: string | null;
  selected_fixture: "healthy" | "corrupted" | "incomplete" | null;
  summary: string;
  rationale: string;
  model: string;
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

const NAV_ITEMS = [
  { section: "overview", href: "#overview", label: "Overview", Icon: LayoutDashboard },
  { section: "backups", href: "#backups", label: "Backups", Icon: Database },
  { section: "history", href: "#history", label: "Runs", Icon: History },
  { section: "latest-result", href: "#latest-result", label: "Reports", Icon: FileText },
] as const;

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

function explanationForVerdict(verdict: Verdict | null): string | null {
  if (verdict === "PASS") return "All required recovery checks passed.";
  if (verdict === "FAIL") return "Checks completed and found a problem.";
  if (verdict === "INCOMPLETE") {
    return "The final outcome, delivery, or cleanup could not be verified.";
  }
  if (verdict === "UNSUPPORTED") {
    return "This file or profile was rejected before verification.";
  }
  return null;
}

function displayFileName(name: string): string {
  return name.replaceAll("_", " ").replace(/\.sqlite$/i, "");
}

function fixtureExpectationFor(name: string | null | undefined): FixtureExpectation | null {
  if (!name) return null;
  const fileName = name.split("/").at(-1)?.toLowerCase();
  return DEMO_FIXTURES.find((fixture) => fixture.fileName === fileName) ?? null;
}

function BackcheckMark() {
  return (
    <svg className="brand-symbol" viewBox="0 0 48 48" aria-hidden="true">
      <path className="brand-loop" d="M33 9H17.5A8.5 8.5 0 0 0 9 17.5v13a8.5 8.5 0 0 0 8.5 8.5h13a8.5 8.5 0 0 0 8.5-8.5V14" />
      <path className="brand-arrow" d="m33.5 21 5.5-7 5.5 7" />
      <path className="brand-check" d="m15 23.5 6.5 6.5L32 18" />
    </svg>
  );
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
  const [detailRetry, setDetailRetry] = useState(0);
  const [startingFileId, setStartingFileId] = useState<string | null>(null);
  const [selectedFileId, setSelectedFileId] = useState("");
  const [agentRequest, setAgentRequest] = useState("");
  const [agentBusy, setAgentBusy] = useState(false);
  const [agentPlan, setAgentPlan] = useState<AgentPlan | null>(null);
  const [agentError, setAgentError] = useState<string | null>(null);
  const [activeSection, setActiveSection] = useState("overview");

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
          : "Could not reach the BackCheck API.",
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
    const syncActiveSection = () => {
      const section = window.location.hash.slice(1);
      setActiveSection(section || "overview");
    };
    syncActiveSection();
    window.addEventListener("hashchange", syncActiveSection);
    return () => window.removeEventListener("hashchange", syncActiveSection);
  }, []);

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
  }, [selectedRunId, detailRetry]);

  const selectedProfile = data?.status.profiles[0];
  const availableBackups = useMemo(
    () =>
      [...(data?.backups ?? [])].sort(
        (left, right) =>
          (fixtureExpectationFor(left.name)?.order ?? DEMO_FIXTURES.length) -
          (fixtureExpectationFor(right.name)?.order ?? DEMO_FIXTURES.length),
      ),
    [data?.backups],
  );
  const activeRun = useMemo(
    () => data?.runs.find((run) => isActive(run.status)) ?? null,
    [data?.runs],
  );
  const recentRuns = data?.runs.slice(0, 6) ?? [];
  const supportedBackups = availableBackups.filter((file) => file.supported);
  const selectedBackup = supportedBackups.find((file) => file.file_id === selectedFileId);
  const selectedExpectation = fixtureExpectationFor(selectedBackup?.name);
  const hasCompleteFixtureSet = DEMO_FIXTURES.every((fixture) =>
    availableBackups.some((file) => fixtureExpectationFor(file.name)?.fileName === fixture.fileName),
  );
  const canStartRun = Boolean(selectedProfile) && !activeRun && !startingFileId;
  const isLocal = data?.status.runtime_mode === "local";
  const liveConnectorReady = Boolean(data?.status.connector.connected && !isLocal);
  const workspace = data?.status.workspace;

  function selectBackup(fileId: string) {
    setSelectedFileId(fileId);
    setAgentPlan(null);
    setAgentError(null);
  }

  async function askAgent() {
    const request = agentRequest.trim();
    if (request.length < 3 || agentBusy || !data?.status.agent_available) return;
    setAgentBusy(true);
    setAgentPlan(null);
    setAgentError(null);
    try {
      const plan = await apiRequest<AgentPlan>("/api/agent/plan", {
        method: "POST",
        body: JSON.stringify({ request }),
      });
      setAgentPlan(plan);
      if (plan.selected_file_id) setSelectedFileId(plan.selected_file_id);
    } catch (error) {
      setAgentError(error instanceof Error ? error.message : "BackCheck could not make a plan.");
    } finally {
      setAgentBusy(false);
    }
  }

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

  function retryRunDetail() {
    setDetailError(null);
    setDetailRetry((attempt) => attempt + 1);
  }

  return (
    <div className="app-frame">
      <aside className="sidebar" aria-label="Primary navigation">
        <a className="sidebar-brand" href="#overview" aria-label="BackCheck overview">
          <BackcheckMark />
          <span>BackCheck</span>
        </a>

        <nav className="side-nav">
          {NAV_ITEMS.map(({ section, href, label, Icon }) => (
            <a
              className={`nav-link ${activeSection === section ? "is-current" : ""}`}
              href={href}
              key={section}
              onClick={() => setActiveSection(section)}
              aria-current={activeSection === section ? "location" : undefined}
            >
              <Icon size={16} aria-hidden="true" />
              {label}
            </a>
          ))}
        </nav>

        <div className="sidebar-footer">
          <span className={`sidebar-status-dot ${liveConnectorReady ? "is-connected" : ""}`} />
          <span>{data ? (data.status.connector.connected ? (isLocal ? "Local files ready" : "Box connected") : "Connector unavailable") : "Checking connection"}</span>
          <small>{isLocal ? "Local process · preview" : data?.status.runtime_label ?? "Checking runtime"}</small>
        </div>
      </aside>

      <main className="workspace-main" id="overview">
        <header className="topbar">
          <div className="topbar-context">
            <span>Workspace</span>
            <span aria-hidden="true">/</span>
            <strong>Recovery checks</strong>
          </div>
          <div className="topbar-actions">
            {!isLocal && (
              <span className={`connection-status ${liveConnectorReady ? "is-connected" : ""}`} role="status">
                <span className="connection-dot" />
                {data ? (data.status.connector.connected ? "Box connected" : "Connector unavailable") : "Connecting"}
              </span>
            )}
            <button
              className="refresh-button"
              type="button"
              onClick={() => void refreshDashboard()}
              disabled={refreshing}
              aria-label="Refresh backups and recovery runs"
            >
              <RotateCw size={15} className={refreshing ? "spin" : ""} />
              <span>Refresh</span>
            </button>
          </div>
        </header>

        <div className="dashboard-content">
          {loadError && (
            <div className="error-banner" role="alert">
              <CircleAlert size={17} />
              <p><strong>BackCheck API is unavailable.</strong> {loadError}</p>
              <button type="button" onClick={() => void refreshDashboard()}>Retry</button>
            </div>
          )}

          <section className="page-intro" aria-labelledby="page-title">
            <div>
              <h1 id="page-title">Prove the restore.</h1>
              <p className="intro-description">Choose a SQLite backup. BackCheck restores a copy, runs checks, and records the evidence.</p>
            </div>
            <p className="intro-meta"><span>Profile</span>{selectedProfile ? `${selectedProfile.title} · v${selectedProfile.version}` : "Loading profile…"}</p>
          </section>

          {isLocal ? (
            <div className="mode-notice" role="status">
              <Info size={16} aria-hidden="true" />
              <strong>{data?.status.public_demo ? "Public local demo" : "Local preview"}</strong>
              <span>{data?.status.public_demo
                ? "Synthetic fixtures only. Runs are limited and use a local process, not Sprites."
                : "This uses a local folder and process. It does not prove Sprite isolation or Box delivery."}</span>
            </div>
          ) : data?.status.public_demo ? (
            <div className="mode-notice" role="status">
              <Info size={16} aria-hidden="true" />
              <strong>Public demo</strong>
              <span>Synthetic fixtures only. Each run uses a disposable Fly.io Sprite and the Box connector; runs are capped.</span>
            </div>
          ) : null}

          <div className="dashboard-grid">
            <section className="panel start-panel" id="start-test" aria-labelledby="start-title">
              <div className="panel-heading">
                <div>
                  <h2 id="start-title">Test a backup</h2>
                </div>
                <span className="runtime-mode">
                  {isLocal ? "Local preview" : data ? "Isolated test" : loadError ? "Runtime unavailable" : "Checking runtime"}
                </span>
              </div>
              <p className="panel-description">
                {isLocal
                  ? "Choose a local sample backup. BackCheck checks a temporary copy, so the sample stays unchanged."
                  : "Choose a sample backup from Box. BackCheck checks a temporary copy, so the source stays unchanged."}
              </p>
              {data?.status.agent_available && (
                <form
                  className="agent-planner"
                  onSubmit={(event) => {
                    event.preventDefault();
                    void askAgent();
                  }}
                >
                  <label htmlFor="agent-request">Ask BackCheck what to test</label>
                  <div className="agent-planner-row">
                    <input
                      id="agent-request"
                      value={agentRequest}
                      onChange={(event) => {
                        setAgentRequest(event.target.value);
                        setAgentPlan(null);
                        setAgentError(null);
                      }}
                      maxLength={500}
                      placeholder="Test the incomplete backup"
                      disabled={agentBusy || Boolean(activeRun)}
                    />
                    <button type="submit" disabled={agentBusy || agentRequest.trim().length < 3 || Boolean(activeRun)}>
                      {agentBusy ? <LoaderCircle size={15} className="spin" /> : <Sparkles size={15} />}
                      {agentBusy ? "Planning…" : "Make a plan"}
                    </button>
                  </div>
                  <p>Your request and synthetic sample descriptions go to OpenRouter’s free model. Don’t include secrets or customer details. Review the plan, then start the run yourself.</p>
                  {agentPlan && (
                    <div className="agent-plan-result" role="status">
                      <strong>{agentPlan.summary}</strong>
                      <span>{agentPlan.rationale}</span>
                      <small>Planned with {agentPlan.model}</small>
                      {agentPlan.selected_fixture === null && <span>Choose a sample below to continue.</span>}
                    </div>
                  )}
                  {agentError && <p className="agent-plan-error" role="alert">{agentError}</p>}
                </form>
              )}
              <form
                className="start-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (selectedBackup) void startRecovery(selectedBackup);
                }}
              >
                <label className="select-field">
                  <span>Choose a sample backup</span>
                  <select
                    aria-label="Backup file to test"
                    value={selectedBackup?.file_id ?? ""}
                    disabled={supportedBackups.length === 0 || Boolean(activeRun) || Boolean(startingFileId)}
                    onChange={(event) => selectBackup(event.target.value)}
                  >
                    {supportedBackups.length > 0 ? (
                      <option value="">Choose a backup to test</option>
                    ) : (
                      <option value="">No supported backups available</option>
                    )}
                    {supportedBackups.map((file) => (
                      <option key={file.file_id} value={file.file_id}>
                        {fixtureExpectationFor(file.name)?.label ?? displayFileName(file.name)} · {formatBytes(file.size_bytes)}
                      </option>
                    ))}
                  </select>
                </label>
                <button className="primary-action" type="submit" disabled={!selectedBackup || !canStartRun}>
                  {startingFileId ? <LoaderCircle size={15} className="spin" /> : null}
                  {startingFileId ? "Starting test…" : activeRun ? "A recovery test is running" : "Start recovery test"}
                  {!startingFileId && !activeRun && <ArrowUpRight size={15} aria-hidden="true" />}
                </button>
              </form>
              <p className="selection-expectation" role="status">
                {selectedBackup && selectedExpectation ? (
                  <><strong>Expected {selectedExpectation.verdict}.</strong> {selectedExpectation.explanation}</>
                ) : selectedBackup ? (
                  "No preset outcome for this backup. The report will show the checks that ran."
                ) : hasCompleteFixtureSet ? (
                  "Start with the healthy backup. The damaged file tests SQLite integrity; the incomplete one tests for missing order data."
                ) : (
                  "Choose a backup to see its checks and recovery result."
                )}
              </p>
              <p className="source-note"><Check size={14} /> Your source backup is never changed. BackCheck tests a copy.</p>
              {backupError && <p className="inline-warning" role="status">Could not refresh backups. The last loaded list is shown below.</p>}
              {detailError && !runDetail && <p className="run-error" role="alert"><CircleAlert size={15} /> {detailError}</p>}
            </section>

            <section className="panel checks-panel" aria-labelledby="checks-summary-title">
              <div className="panel-heading panel-heading-compact">
                <div>
                  <h2 id="checks-summary-title">What the test proves</h2>
                </div>
              </div>
              <ol className="checkpoints-list">
                <li><div><strong>Database integrity</strong><small>Can SQLite open the restored copy?</small></div></li>
                <li><div><strong>Required data</strong><small>Are the expected records still there?</small></div></li>
                <li><div><strong>Application health</strong><small>Can the app start and read its data?</small></div></li>
                <li><div><strong>Evidence captured</strong><small>Are the result and source hash recorded?</small></div></li>
              </ol>
            </section>

            <section className="panel history-panel" id="history" aria-labelledby="history-title">
              <div className="panel-heading">
                <div>
                  <h2 id="history-title">Recent recovery runs</h2>
                  <p className="panel-subtitle">A record of what was tested and what happened.</p>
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
                        <span className="history-run-copy">
                          <strong className="history-name">{displayFileName(run.backup_name ?? "Unknown backup")}</strong>
                          <small>{run.id} · {formatDate(run.started_at ?? run.created_at)}</small>
                        </span>
                        <span className="history-duration">{formatDuration(run.duration_ms)}</span>
                        <span
                          className={`status-label status-${(run.verdict ?? "running").toLowerCase()}`}
                          title={explanationForVerdict(run.verdict) ?? undefined}
                        >
                          {run.verdict ? run.verdict.charAt(0) + run.verdict.slice(1).toLowerCase() : labelForStatus(run.status)}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <div className="empty-state">
                  <strong>No recovery runs yet.</strong>
                  <p>Your first test will appear here with its result and evidence.</p>
                </div>
              )}
            </section>

            <section className="panel report-panel" id="latest-result" aria-labelledby="result-title">
              <div className="panel-heading report-heading">
                <div>
                  <h2 id="result-title">Recovery report</h2>
                </div>
                {runDetail && <time dateTime={runDetail.run.finished_at ?? runDetail.run.created_at}>{formatDate(runDetail.run.finished_at ?? runDetail.run.created_at)}</time>}
              </div>
              {runDetail ? (
                <RunResult detail={runDetail} detailError={detailError} onRetry={retryRunDetail} />
              ) : detailError ? (
                <div className="empty-state" role="alert">
                  <strong>Report did not load.</strong>
                  <p>{detailError}</p>
                  <button type="button" onClick={retryRunDetail}>Try again</button>
                </div>
              ) : selectedRunId ? (
                <div className="result-loading" role="status"><LoaderCircle size={16} className="spin" /> Loading run evidence…</div>
              ) : (
                <div className="empty-state report-empty"><strong>No report selected.</strong><p>Start a recovery test to see the checks, cleanup result, and receipt.</p></div>
              )}
            </section>

            <section className="panel sources-panel" id="connections" aria-labelledby="sources-title">
              <div className="panel-heading panel-heading-compact">
                <div>
                  <h2 id="sources-title">Workspace connections</h2>
                </div>
              </div>
              <dl className="source-status-list">
                <div><dt>Backup source</dt><dd>{data ? (data.status.connector.connected ? (isLocal ? "Local demo files" : "Box connector") : "Unavailable") : "Checking…"}</dd></div>
                <div><dt>Recovery environment</dt><dd>{data ? (isLocal ? "Local process" : data.status.runtime_label || "Sprites runtime") : "Checking…"}</dd></div>
                <div><dt>Workspace folder</dt><dd>{workspace ? `${workspace.workspace} / ${workspace.backups}` : "Loading…"}</dd></div>
              </dl>
              {data?.status.connector.error && <p className="connector-error" role="status">{data.status.connector.error}</p>}
            </section>

            <section className="panel backups-panel" id="backups" aria-labelledby="backups-title">
              <div className="panel-heading">
                <div>
                  <h2 id="backups-title">Sample backups</h2>
                  <p className="panel-subtitle">
                    {hasCompleteFixtureSet
                      ? "Each row is a different SQLite file: complete data, a damaged file, or one missing order."
                      : "SQLite files in this workspace. Choose a supported file above to start a test."}
                  </p>
                </div>
                <span className="panel-count">{loading ? "—" : data?.backups.length ?? 0}</span>
              </div>
              {loading && !data ? (
                <div className="backup-loading" aria-busy="true" aria-label="Loading backups"><span /><span /><span /></div>
              ) : backupError && !data?.backups.length ? (
                <div className="empty-state" role="alert"><strong>Backups did not load.</strong><p>{backupError}</p><button type="button" onClick={() => void refreshDashboard()}>Try again</button></div>
              ) : data?.backups.length ? (
                <ul className="backup-list">
                  {availableBackups.map((file) => {
                    const selected = selectedBackup?.file_id === file.file_id;
                    const expectation = fixtureExpectationFor(file.name);
                    return (
                      <li className={`backup-row ${selected ? "is-selected" : ""} ${file.supported ? "" : "is-unsupported"}`} key={file.file_id}>
                        <div className="backup-copy">
                          <div className="backup-name-line">
                            <h3 title={file.name}>{expectation?.label ?? displayFileName(file.name)}</h3>
                            {expectation && <span className="sample-label">Demo sample</span>}
                          </div>
                          <p>
                            {expectation ? `${expectation.kind} · ` : ""}
                            {formatBytes(file.size_bytes)} <span aria-hidden="true">·</span> {formatDate(file.modified_at)}
                          </p>
                          {expectation && <small className="backup-expectation">{expectation.explanation} Expected {expectation.verdict}.</small>}
                          {!file.supported && <small>{file.unsupported_reason ?? "This file is not supported by the active profile."}</small>}
                        </div>
                        {file.supported ? (
                          <button
                            className="select-backup-button"
                            type="button"
                            onClick={() => selectBackup(file.file_id)}
                            aria-label={`Select ${expectation?.label ?? displayFileName(file.name)}`}
                            aria-pressed={selected}
                          >
                            {selected ? "Selected" : "Select"}
                          </button>
                        ) : <span className="unsupported-label">Not supported</span>}
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <div className="empty-state"><strong>No backups in this folder.</strong><p>Add a SQLite file to <code>{workspace?.backups ?? "the backup folder"}</code>, then refresh.</p><button type="button" onClick={() => void refreshDashboard()}>Refresh list</button></div>
              )}
            </section>

          </div>

          <footer className="page-footer">
            <span>BackCheck</span>
            <span>Recovery verification workspace</span>
          </footer>
        </div>
      </main>
    </div>
  );
}

function RunResult({ detail, detailError, onRetry }: { detail: RunDetail; detailError: string | null; onRetry: () => void }) {
  const { run, events, receipt } = detail;
  const checks = receipt?.checks ?? [];
  const active = isActive(run.status);
  const passed = checks.filter((check) => check.status === "passed").length;
  const result = run.verdict
    ? run.verdict.charAt(0) + run.verdict.slice(1).toLowerCase()
    : labelForStatus(run.status);
  const sourceUnchanged = receipt?.source_verification?.unchanged;
  const cleanup = receipt?.cleanup?.status;
  const delivery = run.delivery.status;
  const fixtureExpectation = fixtureExpectationFor(run.backup_name);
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
        <strong
          className="result-word"
          title={explanationForVerdict(run.verdict) ?? undefined}
        >
          {result}
        </strong>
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
          {run.verdict && <p className="result-explanation">{explanationForVerdict(run.verdict)}</p>}
        </div>
      </div>

      {active && <p className="active-stage"><LoaderCircle size={14} className="spin" /> {labelForStatus(run.status)}. Keep this page open to follow the test.</p>}
      {detailError && (
        <div className="run-error" role="status">
          <CircleAlert size={15} />
          <span>{detailError}</span>
          <button type="button" onClick={onRetry}>Try again</button>
        </div>
      )}
      {run.error && <p className="run-error" role="alert"><CircleAlert size={15} /> {run.error}</p>}

      {fixtureExpectation && (
        <div className="fixture-expectation">
          <span>Sample expectation</span>
          <p><strong>{fixtureExpectation.verdict}</strong> · {fixtureExpectation.explanation}</p>
        </div>
      )}

      <dl className="proof-lines" aria-label="Run guarantees">
        {proof.map((item) => (
          <div key={item.label} className={`proof-line proof-${item.state}`}>
            <dt>{item.label}</dt>
            <dd>{item.value}</dd>
          </div>
        ))}
      </dl>

      <div className="checks-section">
        {checks.length > 0 ? (
          <details
            className="checks-details"
            open={active || run.verdict === "FAIL" || run.verdict === "INCOMPLETE"}
          >
            <summary>
              <span>Checks</span>
              <span className="checks-summary-count">{passed} of {checks.length} passed</span>
              <ChevronDown className="checks-chevron" size={15} aria-hidden="true" />
            </summary>
            <ul className="check-list">
              {checks.map((check) => (
                <li className={`check-row check-${check.status}`} key={check.id}>
                  <div className="check-main">
                    <strong>{check.name}</strong>
                    <span>{check.category === "database" ? "Database" : "Application"} · {check.required ? "required" : "optional"}</span>
                  </div>
                  <p title={check.error ?? check.observed}>{check.error ?? check.observed}</p>
                  <span className="check-status">{check.status === "passed" ? "Pass" : check.status === "failed" ? "Fail" : "Skipped"}</span>
                </li>
              ))}
            </ul>
          </details>
        ) : (
          <div className="checks-heading">
            <h3>Checks</h3>
            {active ? <span>Waiting for restore</span> : <span>No checks recorded</span>}
          </div>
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
