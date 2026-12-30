from app.models import CheckResult, CheckStatus, RunStatus, Verdict
from app.verdict import compute_verdict, terminal_state_for


def _check(
    check_id: str,
    status: CheckStatus,
    *,
    required: bool = True,
    category: str = "database",
) -> CheckResult:
    return CheckResult(
        id=check_id,
        name=check_id,
        category=category,  # type: ignore[arg-type]
        required=required,
        status=status,
        expected="expected",
        observed="observed",
    )


def test_all_required_checks_pass_is_pass() -> None:
    checks = [
        _check("open", CheckStatus.PASSED),
        _check("integrity", CheckStatus.PASSED),
        _check("app", CheckStatus.PASSED, category="application"),
    ]
    assert compute_verdict(checks) is Verdict.PASS


def test_failed_check_wins_even_when_later_checks_are_skipped() -> None:
    checks = [
        _check("integrity", CheckStatus.FAILED),
        _check("tables", CheckStatus.SKIPPED),
        _check("app", CheckStatus.SKIPPED, category="application"),
    ]
    assert compute_verdict(checks) is Verdict.FAIL


def test_failed_check_wins_even_if_another_check_is_skipped() -> None:
    checks = [
        _check("tables", CheckStatus.PASSED),
        _check("invariant", CheckStatus.SKIPPED),
        _check("app", CheckStatus.FAILED, category="application"),
    ]
    assert compute_verdict(checks) is Verdict.FAIL


def test_skipped_required_check_without_failure_is_incomplete() -> None:
    checks = [
        _check("open", CheckStatus.PASSED),
        _check("app", CheckStatus.SKIPPED, category="application"),
    ]
    assert compute_verdict(checks) is Verdict.INCOMPLETE


def test_no_checks_is_incomplete_not_pass() -> None:
    assert compute_verdict([]) is Verdict.INCOMPLETE


def test_only_optional_checks_is_incomplete() -> None:
    checks = [_check("optional", CheckStatus.PASSED, required=False)]
    assert compute_verdict(checks) is Verdict.INCOMPLETE


def test_optional_failure_does_not_override_required_pass() -> None:
    checks = [
        _check("open", CheckStatus.PASSED),
        _check("optional", CheckStatus.FAILED, required=False),
    ]
    assert compute_verdict(checks) is Verdict.PASS


def test_terminal_state_mapping() -> None:
    assert terminal_state_for(Verdict.PASS) is RunStatus.COMPLETED
    assert terminal_state_for(Verdict.FAIL) is RunStatus.FAILED
    assert terminal_state_for(Verdict.INCOMPLETE) is RunStatus.INCOMPLETE
    assert terminal_state_for(Verdict.UNSUPPORTED) is RunStatus.UNSUPPORTED
