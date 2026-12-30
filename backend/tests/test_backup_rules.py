import pytest

from app.backup_rules import backup_unsupported_reason

LIMIT = 16 * 1024 * 1024


@pytest.mark.parametrize(
    "name",
    ["backup.sqlite", "backup.sqlite3", "backup.db", "UPPER.SQLITE", "orders-backup.v2.sqlite"],
)
def test_supported_backup_extensions(name: str) -> None:
    assert backup_unsupported_reason(name, 1024, LIMIT) is None


@pytest.mark.parametrize(
    ("name", "size", "expected"),
    [
        ("notes.txt", 10, "Unsupported file extension .txt"),
        ("Makefile", 10, "Unsupported file extension (no extension)"),
        ("../backup.sqlite", 10, "unsupported"),
        ("folder/backup.sqlite", 10, "unsupported"),
        ("folder\\backup.sqlite", 10, "unsupported"),
        ("bad\x00.sqlite", 10, "unsupported"),
        ("backup.sqlite", 0, "empty"),
        ("backup.sqlite", None, None),
        ("backup.sqlite", LIMIT + 1, "larger than the 16 MiB limit"),
    ],
)
def test_unsupported_backups_have_clear_reasons(
    name: str, size: int | None, expected: str | None
) -> None:
    reason = backup_unsupported_reason(name, size, LIMIT)
    if expected is None:
        assert reason is None
    else:
        assert reason is not None
        assert expected in reason


def test_exact_limit_size_is_supported() -> None:
    assert backup_unsupported_reason("at-limit.sqlite", LIMIT, LIMIT) is None
