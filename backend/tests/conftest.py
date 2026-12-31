from pathlib import Path
from typing import Any

import pytest

from app.config import BACKEND_ROOT, Settings


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "backcheck_mode": "local",
        "backcheck_auto_seed_local": False,
        "backcheck_state_db": tmp_path / "data" / "backcheck.db",
        "backcheck_receipts_dir": tmp_path / "data" / "receipts",
        "backcheck_staging_dir": tmp_path / "data" / "staging",
        "backcheck_local_box_dir": tmp_path / "data" / "local_box",
        "profiles_dir": BACKEND_ROOT / "profiles",
        "worker_dir": BACKEND_ROOT / "app" / "worker",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


@pytest.fixture()
def local_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)
