"""Deterministic receipt and report rendering.

Nothing in this module calls a model or guesses. Every line is derived from
the structured Receipt model built out of measured evidence.
"""

from __future__ import annotations

import html
import json

from app.models import CheckStatus, CleanupStatus, Receipt, Verdict

RECEIPT_SCHEMA_VERSION = 1


def receipt_filename(recovery_id: str) -> str:
    return f"receipt-{recovery_id}.json"


def report_filename(recovery_id: str) -> str:
    return f"report-{recovery_id}.html"


def default_limitations(runtime_mode: str) -> list[str]:
    items = [
        "Backups larger than 16 MiB are rejected because a file transferred to a recovery "
        "Sprite must fit the Sprites fs/write limit.",
        "BackCheck verifies that this backup can be restored and passes the configured checks; "
        "it does not verify backup freshness, schedule, or storage redundancy.",
        "Database and application checks inspect a read-only restored copy inside a disposable "
        "recovery environment. The source backup in Box is never modified.",
        "Checks use the repository-owned verification profile and demo application; they do not "
        "reproduce the production host, network, or full application surface.",
    ]
    if runtime_mode == "local":
        items.append(
            "Local development mode runs the recovery worker in a subprocess on the "
            "orchestrator host. It is not an isolation boundary and is not the hackathon runtime."
        )
    if runtime_mode == "sprite":
        items.append(
            "Each run uses a fresh disposable Sprite on the Sprites 2 base image with no Box "
            "access, created only for this recovery and destroyed when the run finishes."
        )
    return items


def render_receipt_json(receipt: Receipt) -> str:
    """Canonical, deterministic JSON representation of a receipt."""
    return json.dumps(receipt.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def _esc(value: object, *, limit: int | None = None) -> str:
    text = " ".join(str(value).split())
    if limit is not None and len(text) > limit:
        text = text[: limit - 3] + "..."
    return html.escape(text, quote=True)


def _code(value: object) -> str:
    return f"<code>{_esc(value)}</code>"


def _status_word(status: CheckStatus) -> str:
    return {
        CheckStatus.PASSED: "passed",
        CheckStatus.FAILED: "failed",
        CheckStatus.SKIPPED: "skipped",
    }[status]


def _status_pill(label: str, kind: str) -> str:
    return f'<span class="pill pill-{kind}">{_esc(label)}</span>'


def _check_pill(status: CheckStatus) -> str:
    return _status_pill(_status_word(status), status.value)


def _verdict_summary(receipt: Receipt) -> str:
    required = [check for check in receipt.checks if check.required]
    failed = [check for check in required if check.status is CheckStatus.FAILED]
    if receipt.final_status is Verdict.PASS:
        return (
            f"All {len(required)} required checks passed and the source backup hash was "
            "unchanged after verification."
        )
    if receipt.final_status is Verdict.FAIL:
        first = failed[0] if failed else None
        detail = (
            f" First failure: <code>{_esc(first.id)}</code> — {_esc(first.observed)}."
            if first
            else ""
        )
        return f"{len(failed)} of {len(required)} required checks failed.{detail}"
    if receipt.final_status is Verdict.INCOMPLETE:
        reason = receipt.error or "not every required check ran to completion."
        return f"Verification did not complete: {_esc(reason, limit=400)}"
    reason = receipt.error or "the artifact does not match the supported backup format."
    return f"This input is unsupported: {_esc(reason, limit=400)}"


def _table(rows: list[tuple[str, str]]) -> str:
    body = "".join(
        f'<tr><th scope="row">{_esc(label)}</th><td>{value}</td></tr>' for label, value in rows
    )
    return f'<table class="kv">{body}</table>'


def _bool_word(value: bool | None) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "unknown"


_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; background: #0b0f17; color: #e5e7eb;
  font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }
main { max-width: 980px; margin: 0 auto; padding: 32px 20px 56px; }
h1, h2 { line-height: 1.2; }
h1 { margin: 4px 0 10px; font-size: 44px; letter-spacing: -0.02em; }
h2 { margin: 0 0 12px; font-size: 18px; }
p { margin: 0 0 10px; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.92em;
  color: #d1fae5; word-break: break-word; }
.eyebrow { margin: 0; color: #a3e635; font-size: 12px; font-weight: 700;
  letter-spacing: 0.12em; text-transform: uppercase; }
.hero { border: 1px solid #273244; border-radius: 16px; padding: 24px; margin-bottom: 18px;
  background: #111827; }
.hero-pass { border-color: #3f6212; }
.hero-fail { border-color: #7f1d1d; }
.hero-incomplete { border-color: #78350f; }
.hero-unsupported { border-color: #374151; }
.summary { font-size: 17px; color: #f3f4f6; max-width: 74ch; }
.meta { display: flex; flex-wrap: wrap; gap: 8px 20px; margin-top: 16px; color: #9ca3af;
  font-size: 13px; }
.card { border: 1px solid #273244; border-radius: 14px; padding: 20px; margin: 14px 0;
  background: #111827; }
.card-error { border-color: #7f1d1d; background: #1a1114; }
.card-note { border-left: 3px solid #a3e635; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
.kv th { width: 210px; text-align: left; vertical-align: top; color: #9ca3af; font-weight: 600;
  padding: 7px 12px 7px 0; border-top: 1px solid #1f2937; }
.kv td { padding: 7px 0; border-top: 1px solid #1f2937; vertical-align: top; }
.checks th { text-align: left; color: #9ca3af; font-size: 12px; text-transform: uppercase;
  letter-spacing: 0.06em; padding: 8px 10px; border-bottom: 1px solid #374151; }
.checks td { padding: 9px 10px; border-bottom: 1px solid #1f2937; vertical-align: top; }
.checks .check-name { min-width: 170px; }
.check-id { display: block; margin-top: 2px; color: #9ca3af; font-size: 12px; }
.expected { color: #cbd5e1; }
.observed { color: #f3f4f6; }
.error-text { display: block; margin-top: 4px; color: #fca5a5; }
.pill { display: inline-block; border-radius: 999px; padding: 2px 9px; font-size: 12px;
  font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; white-space: nowrap; }
.pill-passed { background: #14532d; color: #dcfce7; }
.pill-failed { background: #7f1d1d; color: #fee2e2; }
.pill-skipped { background: #374151; color: #e5e7eb; }
ul { margin: 0; padding-left: 20px; }
li { margin-bottom: 6px; }
.timeline td, .timeline th { text-align: left; padding: 7px 10px; border-bottom: 1px solid #1f2937;
  vertical-align: top; }
.timeline th { color: #9ca3af; font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; }
.level-error { color: #fca5a5; }
.level-warning { color: #fcd34d; }
.level-info { color: #d1d5db; }
footer { margin-top: 22px; color: #9ca3af; font-size: 13px; }
@media (max-width: 640px) {
  main { padding: 20px 12px 40px; }
  h1 { font-size: 34px; }
  .hero, .card { padding: 16px; }
  .kv th { width: 120px; }
  .table-wrap { overflow-x: auto; }
}
""".strip()


def _section(title: str, body: str, *, css_class: str = "card") -> str:
    return f'<section class="{css_class}"><h2>{_esc(title)}</h2>{body}</section>'


def _source_section(receipt: Receipt) -> str:
    if receipt.source is None:
        return _section("Source backup", "<p>No supported backup artifact was fetched.</p>")
    source = receipt.source
    return _section(
        "Source backup",
        _table(
            [
                ("Filename", _esc(source.filename)),
                ("Box file ID", _code(source.file_id)),
                ("Size", f"{source.size_bytes} bytes"),
                ("SHA-256", _code(source.sha256)),
                ("Modified (Box)", _esc(source.modified_at or "not reported")),
            ]
        ),
    )


def _verification_section(receipt: Receipt) -> str:
    verification = receipt.source_verification
    if verification is None:
        return _section(
            "Source verification",
            (
                "<p>Source was not re-read after verification "
                "(verification did not reach that stage).</p>"
            ),
        )
    rows = [
        ("SHA-256 before", _code(verification.sha256_before)),
        (
            "SHA-256 after",
            _code(verification.sha256_after) if verification.sha256_after else "not available",
        ),
        ("Unchanged", _bool_word(verification.unchanged)),
        ("Checked at", _esc(verification.checked_at or "not checked")),
    ]
    if verification.error:
        rows.append(("Error", _esc(verification.error, limit=400)))
    return _section("Source verification", _table(rows))


def _environment_section(receipt: Receipt) -> str:
    environment = receipt.recovery_environment
    if environment is None:
        return _section(
            "Recovery environment", "<p>No recovery environment was provisioned for this run.</p>"
        )
    return _section(
        "Recovery environment",
        _table(
            [
                ("Runtime mode", _esc(environment.runtime_mode)),
                ("Name", _code(environment.name)),
                ("Sprite ID", _code(environment.sprite_id or "not reported")),
                ("Template", _esc(environment.template)),
                ("Image", _esc(environment.image or "not reported")),
                ("Backend", _esc(environment.backend or "not reported")),
            ]
        ),
    )


def _restore_section(receipt: Receipt) -> str:
    restore = receipt.restore
    if restore is None:
        return _section("Restore", "<p>The worker did not run a restore.</p>")
    rows = [
        ("Status", _check_pill(restore.status)),
        ("Size", f"{restore.size_bytes} bytes"),
        ("Source SHA-256", _code(restore.source_sha256)),
        (
            "Restored SHA-256",
            _code(restore.restored_sha256) if restore.restored_sha256 else "not computed",
        ),
        ("Duration", f"{restore.duration_ms} ms"),
    ]
    if restore.error:
        rows.append(("Error", _esc(restore.error, limit=400)))
    return _section("Restore", _table(rows))


def _checks_section(receipt: Receipt) -> str:
    if not receipt.checks:
        return _section("Checks", "<p>No checks were executed.</p>")
    rows: list[str] = []
    for check in receipt.checks:
        error = ""
        if check.error and check.error not in check.observed:
            error = f'<span class="error-text">{_esc(check.error, limit=400)}</span>'
        required_label = "required" if check.required else "optional"
        rows.append(
            "<tr>"
            f"<td>{_check_pill(check.status)}</td>"
            f'<td class="check-name">{_esc(check.name)}'
            f'<span class="check-id">{_code(check.id)} · {_esc(check.category)} · '
            f"{required_label}</span></td>"
            f'<td class="expected">{_esc(check.expected, limit=260)}</td>'
            f'<td class="observed">{_esc(check.observed, limit=260)}{error}</td>'
            f"<td>{check.duration_ms} ms</td>"
            "</tr>"
        )
    body = (
        '<div class="table-wrap"><table class="checks">'
        "<thead><tr><th>Status</th><th>Check</th><th>Expected</th><th>Observed</th>"
        "<th>Duration</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )
    return _section("Checks", body)


def _application_section(receipt: Receipt) -> str:
    startup = receipt.application_startup
    if startup is None:
        return _section("Application startup", "<p>The demo application was not started.</p>")
    rows = [
        ("Launch command", _code(startup.command_id)),
        ("Status", _check_pill(startup.status)),
        ("Exit code", str(startup.exit_code) if startup.exit_code is not None else "not recorded"),
        (
            "Health status",
            str(startup.health_status) if startup.health_status is not None else "not recorded",
        ),
        ("Duration", f"{startup.duration_ms} ms"),
    ]
    if startup.error:
        rows.append(("Error", _esc(startup.error, limit=400)))
    if startup.stderr_tail:
        rows.append(("stderr tail", _esc(startup.stderr_tail, limit=400)))
    return _section("Application startup", _table(rows))


def _cleanup_section(receipt: Receipt) -> str:
    cleanup = receipt.cleanup
    pill_kind = "passed" if cleanup.status is CleanupStatus.PASSED else "failed"
    if cleanup.status is CleanupStatus.NOT_REQUIRED:
        pill_kind = "skipped"
    rows = [
        ("Status", _status_pill(cleanup.status.value, pill_kind)),
        ("Strategy", _esc(cleanup.strategy)),
        ("Resource", _code(cleanup.resource_name or "none")),
        ("Duration", f"{cleanup.duration_ms} ms"),
    ]
    if cleanup.error:
        rows.append(("Error", _esc(cleanup.error, limit=400)))
    return _section("Cleanup", _table(rows))


def _timeline_section(receipt: Receipt) -> str:
    if not receipt.timeline:
        return _section("Timeline", "<p>No timeline events were recorded.</p>")
    rows = "".join(
        "<tr>"
        f"<td>{entry.seq}</td>"
        f"<td>{_esc(entry.created_at)}</td>"
        f"<td>{_esc(entry.stage)}</td>"
        f'<td class="level-{_esc(entry.level)}">{_esc(entry.message, limit=400)}</td>'
        "</tr>"
        for entry in receipt.timeline
    )
    return _section(
        "Timeline",
        '<div class="table-wrap"><table class="timeline">'
        "<thead><tr><th>#</th><th>Time (UTC)</th><th>Stage</th><th>Message</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>",
    )


def render_report(receipt: Receipt) -> str:
    """Render a deterministic, self-contained HTML report from a receipt."""
    verdict = receipt.final_status.value
    hero_class = f"hero hero-{verdict.lower()}"
    meta = [
        f"<span>Recovery <code>{_esc(receipt.recovery_id)}</code></span>",
        (
            f"<span>Profile <code>{_esc(receipt.profile_id)}</code> "
            f"v{_esc(receipt.profile_version)}</span>"
        ),
        f"<span>Runtime {_esc(receipt.runtime_mode)}</span>",
        f"<span>Generated {_esc(receipt.generated_at)}</span>",
        f"<span>Duration {receipt.duration_ms} ms</span>",
    ]
    hero = (
        f'<header class="{hero_class}">'
        '<p class="eyebrow">BackCheck recovery report</p>'
        f"<h1>{_esc(verdict)}</h1>"
        f'<p class="summary">{_verdict_summary(receipt)}</p>'
        f'<div class="meta">{"".join(meta)}</div>'
        "</header>"
    )

    error_card = ""
    if receipt.error:
        error_card = _section(
            "Error",
            f"<p>{_esc(receipt.error, limit=1000)}</p>",
            css_class="card card-error",
        )

    identity_rows = [
        ("Terminal state", _code(receipt.terminal_state.value)),
        ("Verdict stage", _code(receipt.verdict_stage.value)),
        (
            "Profile",
            (
                f"{_code(receipt.profile_id)} v{_esc(receipt.profile_version)} — "
                f"{_esc(receipt.profile_title)}"
            ),
        ),
        ("Started", _esc(receipt.started_at)),
        ("Ended", _esc(receipt.ended_at)),
        ("Duration", f"{receipt.duration_ms} ms"),
    ]
    if receipt.worker_version:
        identity_rows.append(("Worker version", _esc(receipt.worker_version)))
    if receipt.worker_duration_ms is not None:
        identity_rows.append(("Worker duration", f"{receipt.worker_duration_ms} ms"))

    limitation_items = "".join(f"<li>{_esc(item)}</li>" for item in receipt.limitations)
    limitations = _section(
        "Limitations",
        f"<ul>{limitation_items}</ul>" if limitation_items else "<p>None recorded.</p>",
        css_class="card card-note",
    )

    sections = [
        hero,
        error_card,
        _section("Run identity", _table(identity_rows)),
        _source_section(receipt),
        _verification_section(receipt),
        _environment_section(receipt),
        _restore_section(receipt),
        _checks_section(receipt),
        _application_section(receipt),
        _cleanup_section(receipt),
        limitations,
        _timeline_section(receipt),
    ]
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>BackCheck report — {_esc(receipt.recovery_id)} — {_esc(verdict)}</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n<main>\n"
        + "\n".join(section for section in sections if section)
        + "\n<footer>Generated deterministically by BackCheck from structured evidence. "
        "No AI model influenced the verdict.</footer>\n</main>\n</body>\n</html>\n"
    )
