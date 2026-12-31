"""Synthetic SQLite fixtures and local development Box seeding.

All demo data is synthetic. These helpers never touch a real Box account or
production database. Real Box seeding goes through the connector gateway from
inside the orchestrator Sprite through the Box connector gateway.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Final

from app.config import Settings

HEALTHY_FILENAME: Final = "demo_orders_healthy.sqlite"
CORRUPTED_FILENAME: Final = "demo_orders_corrupted.sqlite"
INCOMPLETE_FILENAME: Final = "demo_orders_incomplete.sqlite"
FIXTURE_FILENAMES: Final = (HEALTHY_FILENAME, CORRUPTED_FILENAME, INCOMPLETE_FILENAME)

PAGE_SIZE: Final = 4096
CORRUPTION_OFFSET: Final = PAGE_SIZE
CORRUPTION_LENGTH: Final = 64

SCHEMA_SQL: Final = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_ref TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    total_cents INTEGER NOT NULL CHECK (total_cents > 0),
    created_at TEXT NOT NULL
);

CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    sku TEXT NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents > 0)
);
"""

CUSTOMERS: Final = (
    (1, "alice@example.test", "Alice Demo"),
    (2, "bob@example.test", "Bob Demo"),
)
ORDERS: Final = (
    (1, 1, "ORD-1001", "paid", 129900, "2026-12-01T10:00:00Z"),
    (2, 2, "ORD-1002", "paid", 49900, "2026-12-02T11:30:00Z"),
    (3, 1, "ORD-1003", "paid", 69900, "2026-12-03T09:15:00Z"),
)
ORDER_ITEMS: Final = (
    (1, 1, "SKU-DESK-01", 1, 129900),
    (2, 2, "SKU-LAMP-01", 2, 24950),
    (3, 3, "SKU-CHAIR-01", 1, 69900),
)
INCOMPLETE_ORDER_ID: Final = 3


def _write_database(path: Path, *, complete_orders: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SCHEMA_SQL)
        connection.executemany("INSERT INTO customers VALUES (?, ?, ?)", CUSTOMERS)
        orders = ORDERS if complete_orders else tuple(row for row in ORDERS if row[0] != 3)
        items = (
            ORDER_ITEMS
            if complete_orders
            else tuple(row for row in ORDER_ITEMS if row[1] != INCOMPLETE_ORDER_ID)
        )
        connection.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?)", orders)
        connection.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?)", items)
        connection.execute("PRAGMA user_version = 1")
        connection.commit()
        connection.execute("PRAGMA optimize")
        connection.execute("VACUUM")
    finally:
        connection.close()


def write_healthy_database(path: Path) -> Path:
    _write_database(path, complete_orders=True)
    return path


def write_incomplete_database(path: Path) -> Path:
    _write_database(path, complete_orders=False)
    return path


def write_corrupted_database(path: Path) -> Path:
    """Create a deterministically corrupted copy of the healthy fixture.

    sqlite_master remains readable, but the first bytes of page 2 (the
    customers table b-tree) are overwritten. Opening the database succeeds and
    PRAGMA integrity_check raises sqlite3.DatabaseError: database disk image is
    malformed. Tests assert that behavior on the runtime's SQLite version.
    """
    with tempfile.TemporaryDirectory(prefix="backcheck-fixture-") as temp_dir:
        healthy_path = Path(temp_dir) / "healthy.sqlite"
        write_healthy_database(healthy_path)
        data = bytearray(healthy_path.read_bytes())
    if len(data) < CORRUPTION_OFFSET + CORRUPTION_LENGTH:
        raise RuntimeError("Healthy fixture is unexpectedly small for corruption")
    data[CORRUPTION_OFFSET : CORRUPTION_OFFSET + CORRUPTION_LENGTH] = b"\xff" * CORRUPTION_LENGTH
    path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(path, bytes(data))
    return path


def _atomic_write(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def create_fixture_files(target_dir: Path, *, overwrite: bool = True) -> dict[str, Path]:
    """Create the three synthetic fixtures in target_dir."""
    target_dir.mkdir(parents=True, exist_ok=True)
    result: dict[str, Path] = {
        "healthy": target_dir / HEALTHY_FILENAME,
        "corrupted": target_dir / CORRUPTED_FILENAME,
        "incomplete": target_dir / INCOMPLETE_FILENAME,
    }
    if overwrite or not result["healthy"].exists():
        write_healthy_database(result["healthy"])
    if overwrite or not result["corrupted"].exists():
        write_corrupted_database(result["corrupted"])
    if overwrite or not result["incomplete"].exists():
        write_incomplete_database(result["incomplete"])
    return result


def local_workspace_paths(local_box_dir: Path, settings: Settings) -> tuple[Path, Path]:
    workspace = local_box_dir / settings.box_workspace_folder
    return workspace / settings.box_backups_folder, workspace / settings.box_receipts_folder


def seed_local_box(
    local_box_dir: Path,
    settings: Settings,
    *,
    reset: bool = False,
    overwrite_fixtures: bool = False,
) -> dict[str, Path]:
    """Create the local demo workspace and synthetic backup fixtures."""
    backups_dir, receipts_dir = local_workspace_paths(local_box_dir, settings)
    if reset and (local_box_dir / settings.box_workspace_folder).exists():
        shutil.rmtree(local_box_dir / settings.box_workspace_folder)
    backups_dir.mkdir(parents=True, exist_ok=True)
    receipts_dir.mkdir(parents=True, exist_ok=True)
    return create_fixture_files(backups_dir, overwrite=overwrite_fixtures)


def verify_public_demo_fixtures(local_box_dir: Path, settings: Settings) -> None:
    """Create missing demo fixtures and reject files that differ from source data."""
    paths = seed_local_box(local_box_dir, settings, overwrite_fixtures=False)
    with tempfile.TemporaryDirectory(prefix="backcheck-expected-fixtures-") as temp_dir:
        expected = create_fixture_files(Path(temp_dir), overwrite=True)
        for label, expected_path in expected.items():
            actual_path = paths[label]
            if actual_path.is_symlink() or not actual_path.is_file():
                raise RuntimeError(
                    f"Public demo fixture {actual_path.name} is not a regular file. "
                    "Use a clean synthetic demo data directory."
                )
            expected_hash = hashlib.sha256(expected_path.read_bytes()).digest()
            actual_hash = hashlib.sha256(actual_path.read_bytes()).digest()
            if actual_hash != expected_hash:
                raise RuntimeError(
                    f"Public demo fixture {actual_path.name} does not match the "
                    "generated synthetic fixture. Use a clean synthetic demo data directory."
                )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed the local BackCheck demo workspace")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Remove and recreate the local demo workspace (local development only)",
    )
    args = parser.parse_args(argv)
    settings = Settings()
    fixtures = seed_local_box(
        settings.backcheck_local_box_dir,
        settings,
        reset=args.reset,
        overwrite_fixtures=True,
    )
    for label, path in fixtures.items():
        print(f"{label}: {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
