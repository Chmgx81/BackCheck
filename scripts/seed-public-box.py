#!/usr/bin/env python3
"""Seed the three synthetic demo backups into the Box workspace.

Run this from inside the orchestrator Sprite, whose connector gateway can reach
Box:

    cd /home/sprite/backcheck-release
    .venv/bin/python scripts/seed-public-box.py

The script is idempotent. It creates missing folders, uploads the canonical
fixture files, replaces same-name files whose content differs, and verifies
each uploaded file by downloading it again and comparing SHA-256 digests.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BACKEND_ROOT = ROOT / "backend" if (ROOT / "backend" / "app").is_dir() else ROOT
sys.path.insert(0, str(BACKEND_ROOT))

import httpx  # noqa: E402

from app.config import Settings  # noqa: E402
from app.fixtures import FIXTURE_FILENAMES, create_fixture_files  # noqa: E402

LIST_LIMIT = 100
FIELDS = "id,name,type,size,modified_at"


def _expected_fixtures() -> dict[str, bytes]:
    with tempfile.TemporaryDirectory(prefix="backcheck-seed-") as temp_dir:
        paths = create_fixture_files(Path(temp_dir))
        return {
            "healthy": paths["healthy"].read_bytes(),
            "corrupted": paths["corrupted"].read_bytes(),
            "incomplete": paths["incomplete"].read_bytes(),
        }


def _entry_from_payload(payload: object, fallback_name: str) -> dict[str, Any]:
    entry: object = payload
    if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
        entries = payload["entries"]
        entry = entries[0] if entries else None
    if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
        raise RuntimeError(f"Box upload for {fallback_name} returned an unexpected response")
    return entry


async def seed(settings: Settings) -> dict[str, Any]:
    fixtures = _expected_fixtures()
    fixture_names = dict(zip(("healthy", "corrupted", "incomplete"), FIXTURE_FILENAMES))

    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        discovery = (await client.get(settings.box_gateway_discovery_url)).raise_for_status().json()
        connections = discovery.get("connections") if isinstance(discovery, dict) else None
        connection = next(
            (
                item
                for item in connections or []
                if isinstance(item, dict) and item.get("provider") == settings.box_connector_name
            ),
            None,
        )
        if connection is None:
            raise RuntimeError(
                f"Box connector {settings.box_connector_name!r} is not authorized for this Sprite"
            )
        base = str(connection["gateway_base_url"]).rstrip("/")

        async def list_folder(folder_id: str) -> list[dict[str, Any]]:
            entries: list[dict[str, Any]] = []
            offset = 0
            while True:
                response = await client.get(
                    f"{base}/2.0/folders/{folder_id}/items",
                    params={"fields": FIELDS, "limit": LIST_LIMIT, "offset": offset},
                )
                response.raise_for_status()
                payload = response.json()
                page = payload.get("entries", [])
                entries.extend(item for item in page if isinstance(item, dict))
                offset += len(page)
                if not page or len(page) < LIST_LIMIT:
                    return entries

        async def ensure_folder(parent_id: str, name: str) -> str:
            for entry in await list_folder(parent_id):
                if entry.get("type") == "folder" and entry.get("name") == name:
                    return str(entry["id"])
            response = await client.post(
                f"{base}/2.0/folders",
                json={"name": name, "parent": {"id": parent_id}},
            )
            response.raise_for_status()
            created = response.json()
            if not isinstance(created, dict) or not isinstance(created.get("id"), str):
                raise RuntimeError(f"Box folder creation for {name} returned an unexpected response")
            return str(created["id"])

        workspace_id = await ensure_folder("0", settings.box_workspace_folder)
        backups_id = await ensure_folder(workspace_id, settings.box_backups_folder)
        receipts_id = await ensure_folder(workspace_id, settings.box_receipts_folder)

        existing = {
            str(entry["name"]): entry
            for entry in await list_folder(backups_id)
            if entry.get("type") == "file" and isinstance(entry.get("name"), str)
        }

        results: list[dict[str, Any]] = []
        for scenario, name in fixture_names.items():
            data = fixtures[scenario]
            digest = hashlib.sha256(data).hexdigest()
            entry = existing.get(name)
            action = "unchanged"

            if entry is None:
                attributes = json.dumps({"name": name, "parent": {"id": backups_id}})
                response = await client.post(
                    f"{base}/upload/files/content",
                    files=[
                        ("attributes", (None, attributes)),
                        ("file", (name, data, "application/octet-stream")),
                    ],
                )
                response.raise_for_status()
                entry = _entry_from_payload(response.json(), name)
                action = "created"
            else:
                current = await client.get(f"{base}/2.0/files/{entry['id']}/content")
                current.raise_for_status()
                if hashlib.sha256(current.content).hexdigest() != digest:
                    response = await client.post(
                        f"{base}/upload/files/{entry['id']}/content",
                        files=[("file", (name, data, "application/octet-stream"))],
                    )
                    response.raise_for_status()
                    entry = _entry_from_payload(response.json(), name)
                    action = "replaced"

            verify = await client.get(f"{base}/2.0/files/{entry['id']}/content")
            verify.raise_for_status()
            actual_digest = hashlib.sha256(verify.content).hexdigest()
            if actual_digest != digest:
                raise RuntimeError(f"Uploaded Box file {name} failed SHA-256 verification")
            results.append(
                {
                    "scenario": scenario,
                    "name": name,
                    "file_id": str(entry["id"]),
                    "size_bytes": len(data),
                    "sha256": digest,
                    "action": action,
                }
            )

        return {
            "workspace": settings.box_workspace_folder,
            "backups_folder": settings.box_backups_folder,
            "receipts_folder": settings.box_receipts_folder,
            "workspace_id": workspace_id,
            "backups_id": backups_id,
            "receipts_id": receipts_id,
            "fixtures": results,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspace",
        default=None,
        help="Override BOX_WORKSPACE_FOLDER for this run (default: environment or BackCheck)",
    )
    args = parser.parse_args()
    settings = Settings()
    if args.workspace:
        settings = settings.model_copy(update={"box_workspace_folder": args.workspace})
    result = asyncio.run(seed(settings))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
