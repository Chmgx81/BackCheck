"""Deterministic verdict calculation. Never influenced by model output."""

from __future__ import annotations

from collections.abc import Sequence

from app.models import CheckResult, CheckStatus, RunStatus, Verdict

TERMINAL_STATE_BY_VERDICT: dict[Verdict, RunStatus] = {
    Verdict.PASS: RunStatus.COMPLETED,
    Verdict.FAIL: RunStatus.FAILED,
    Verdict.INCOMPLETE: RunStatus.INCOMPLETE,
    Verdict.UNSUPPORTED: RunStatus.UNSUPPORTED,
}


def compute_verdict(checks: Sequence[CheckResult]) -> Verdict:
    """Compute the verdict from structured checks.

    Precedence:
    1. FAIL if any executed required check failed (even when later checks were
       skipped because of the failure).
    2. INCOMPLETE if there are no required checks, or any required check did
       not execute/pass and none failed.
    3. PASS only when every required check executed and passed.
    """
    required = [check for check in checks if check.required]
    if not required:
        return Verdict.INCOMPLETE
    if any(check.status == CheckStatus.FAILED for check in required):
        return Verdict.FAIL
    if any(check.status != CheckStatus.PASSED for check in required):
        return Verdict.INCOMPLETE
    return Verdict.PASS


def terminal_state_for(verdict: Verdict) -> RunStatus:
    return TERMINAL_STATE_BY_VERDICT[verdict]
