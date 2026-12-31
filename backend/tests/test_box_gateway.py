from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.box import (
    BackupTooLargeError,
    BoxGatewayClient,
    BoxNotFoundError,
    BoxUnavailableError,
    LocalBoxClient,
)
from app.config import Settings
from tests.conftest import make_settings

CONNECTION_ID = "qW75bWBa05CXAIWqZL71iA"
GATEWAY_BASE = f"http://sprite.internal/v1/gateway/box/{CONNECTION_ID}"


def _discovery_payload(*, restricted: bool = False) -> dict[str, Any]:
    if restricted:
        return {
            "available": [],
            "restricted": [
                {
                    "id": "other",
                    "provider": "box",
                    "display_name": "Box",
                    "access_reason": "Sprite name does not match access policy",
                }
            ],
            "connections": [],
            "feedback": {},
        }
    return {
        "available": [],
        "restricted": [],
        "connections": [
            {
                "id": CONNECTION_ID,
                "provider": "box",
                "display_name": "Box (Demo Account)",
                "provider_account_name": "Box (Demo Account)",
                "scopes": "root_readwrite",
                "gateway_base_url": GATEWAY_BASE,
            }
        ],
        "feedback": {},
    }


def _gateway_client(handler: Any, settings: Settings | None = None) -> BoxGatewayClient:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return BoxGatewayClient(
        settings or make_settings(Path("/tmp/backcheck-test-unused")), client=client
    )


def _folder_item(entry_id: str, name: str, *, kind: str = "file", size: int = 10) -> dict[str, Any]:
    return {
        "id": entry_id,
        "name": name,
        "type": kind,
        "size": size,
        "modified_at": "2026-12-30T10:00:00Z",
    }


async def test_discovery_is_cached_and_never_sends_authorization() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers.get("authorization") is None
        path = request.url.path
        if path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        if path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/folders/0/items":
            return httpx.Response(
                200,
                json={"entries": [_folder_item("452696586154", "BackCheck", kind="folder")]},
            )
        if path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/folders/452696586154/items":
            return httpx.Response(
                200,
                json={
                    "entries": [
                        _folder_item("452698590809", "backups", kind="folder"),
                        _folder_item("452696569981", "receipts", kind="folder"),
                    ]
                },
            )
        if path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/folders/452698590809/items":
            return httpx.Response(200, json={"entries": [], "total_count": 0})
        raise AssertionError(f"unexpected request {request.url}")

    gateway = _gateway_client(handler)
    status = await gateway.status()
    assert status.connected is True
    assert status.account_name == "Box (Demo Account)"
    assert status.scopes == "root_readwrite"
    await gateway.list_backups()
    await gateway.list_backups()
    discovery_calls = [c for c in calls if c.url.path == "/v1/gateway/list"]
    assert len(discovery_calls) == 1
    # Workspace lookups hit the gateway base URL, not the discovery URL.
    assert all(
        str(c.url).startswith(GATEWAY_BASE) for c in calls if c.url.path != "/v1/gateway/list"
    )


async def test_concurrent_first_requests_create_one_workspace_tree() -> None:
    created: list[tuple[str, str]] = []
    next_id = 100

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal next_id
        path = request.url.path
        if path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        if path.endswith("/items"):
            return httpx.Response(200, json={"entries": [], "total_count": 0})
        if path.endswith("/2.0/folders") and request.method == "POST":
            body = json.loads(request.content)
            name = body["name"]
            parent_id = body["parent"]["id"]
            created.append((parent_id, name))
            next_id += 1
            return httpx.Response(201, json={"id": str(next_id), "name": name})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    gateway = _gateway_client(handler)
    results = await asyncio.gather(*(gateway.list_backups() for _ in range(10)))

    assert results == [[] for _ in range(10)]
    assert created == [
        ("0", "BackCheck"),
        ("101", "backups"),
        ("101", "receipts"),
    ]


async def test_restricted_sprite_reports_clear_unavailable_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload(restricted=True))
        raise AssertionError("gateway base should not be called")

    gateway = _gateway_client(handler)
    status = await gateway.status()
    assert status.connected is False
    assert status.error is not None
    assert "restricted" in status.error
    with pytest.raises(BoxUnavailableError, match="restricted"):
        await gateway.list_backups()


async def test_unreachable_discovery_reports_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    gateway = _gateway_client(handler)
    status = await gateway.status()
    assert status.connected is False
    assert "not reachable" in (status.error or "")


@pytest.mark.parametrize(
    "gateway_url",
    [
        "https://evil.example/v1/gateway/box/x",
        "http://sprite.internal/other/path",
        "http://sprite.internal/v1/gateway/box/x?redirect=http://evil.example",
    ],
)
async def test_rejects_unexpected_gateway_base_url(gateway_url: str) -> None:
    payload = _discovery_payload()
    payload["connections"][0]["gateway_base_url"] = gateway_url

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    gateway = _gateway_client(handler)
    with pytest.raises(BoxUnavailableError, match="unexpected gateway URL"):
        await gateway.list_backups()


async def test_list_backups_paginates_and_skips_folders() -> None:
    pages: list[dict[str, Any]] = [
        {
            "entries": [_folder_item("111", "healthy.sqlite", size=24576)]
            + [_folder_item(f"f{i}", f"extra-{i}.db") for i in range(99)],
            "total_count": 201,
            "limit": 100,
            "offset": 0,
        },
        {
            "entries": [_folder_item("222", "incomplete.sqlite", size=24576)]
            + [_folder_item("333", "notes.txt", size=12)]
            + [_folder_item("444", "nested-folder", kind="folder")],
            "total_count": 201,
            "limit": 100,
            "offset": 100,
        },
    ]
    seen_offsets: list[str] = []

    def folder_aware_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") is None
        path = request.url.path
        if path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        if path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/folders/0/items":
            return httpx.Response(
                200,
                json={
                    "entries": [_folder_item("452696586154", "BackCheck", kind="folder")],
                    "total_count": 1,
                },
            )
        if path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/folders/452696586154/items":
            return httpx.Response(
                200,
                json={
                    "entries": [
                        _folder_item("452698590809", "backups", kind="folder"),
                        _folder_item("452696569981", "receipts", kind="folder"),
                    ],
                    "total_count": 2,
                },
            )
        if path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/folders/452698590809/items":
            offset = int(request.url.params.get("offset", "0"))
            seen_offsets.append(str(offset))
            return httpx.Response(200, json=pages[offset // 100])
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    gateway = _gateway_client(folder_aware_handler)
    files = await gateway.list_backups()
    assert seen_offsets == ["0", "100"]
    assert all(item.name != "nested-folder" for item in files)
    assert len(files) == 102
    assert {item.file_id for item in files} >= {"111", "222", "333"}
    names = [item.name for item in files]
    assert names == sorted(names, key=str.lower)


async def test_download_backup_streams_verifies_hash_and_enforces_limit(tmp_path: Path) -> None:
    content = b"SQLite format 3\x00" + b"x" * 5000
    expected_hash = hashlib.sha256(content).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        if request.url.path == f"/v1/gateway/box/{CONNECTION_ID}/2.0/files/999/content":
            return httpx.Response(
                200,
                headers={"content-length": str(len(content))},
                content=content,
            )
        raise AssertionError(f"unexpected request {request.url}")

    gateway = _gateway_client(handler)
    destination = tmp_path / "staging" / "backup.sqlite"
    downloaded = await gateway.download_backup("999", destination, max_bytes=10_000)
    assert downloaded.sha256 == expected_hash
    assert downloaded.size_bytes == len(content)
    assert destination.read_bytes() == content
    assert not destination.with_name(destination.name + ".part").exists()

    with pytest.raises(BackupTooLargeError):
        await gateway.download_backup("999", tmp_path / "too-big.sqlite", max_bytes=100)
    assert not (tmp_path / "too-big.sqlite").exists()


async def test_download_without_content_length_still_enforces_limit(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        return httpx.Response(200, content=b"a" * 5000)

    gateway = _gateway_client(handler)
    with pytest.raises(BackupTooLargeError):
        await gateway.download_backup("999", tmp_path / "big.sqlite", max_bytes=1000)


async def test_download_404_raises_not_found(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        return httpx.Response(404, json={"message": "Not Found"})

    gateway = _gateway_client(handler)
    with pytest.raises(BoxNotFoundError):
        await gateway.download_backup("999", tmp_path / "missing.sqlite", max_bytes=1000)


async def test_upload_receipt_multipart_attributes_precede_file_and_reuse_existing() -> None:
    requests: list[httpx.Request] = []
    uploads: list[dict[str, Any]] = []
    receipts_dir = "452696569981"
    state: dict[str, Any] = {"uploaded": False}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        path = request.url.path
        if path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        if path.endswith("/0/items"):
            return httpx.Response(
                200,
                json={
                    "entries": [_folder_item("452696586154", "BackCheck", kind="folder")],
                    "total_count": 1,
                },
            )
        if path.endswith("/452696586154/items"):
            return httpx.Response(
                200,
                json={
                    "entries": [
                        _folder_item("452698590809", "backups", kind="folder"),
                        _folder_item(receipts_dir, "receipts", kind="folder"),
                    ],
                    "total_count": 2,
                },
            )
        if path.endswith(f"/{receipts_dir}/items"):
            entries = []
            if state["uploaded"]:
                entries.append(_folder_item("555", "receipt-demo.json", size=21))
            return httpx.Response(200, json={"entries": entries, "total_count": len(entries)})
        if path == f"/v1/gateway/box/{CONNECTION_ID}/upload/files/content":
            assert request.method == "POST"
            content_type = request.headers.get("content-type", "")
            assert content_type.startswith("multipart/form-data; boundary=")
            body = request.content
            attr_index = body.index(b'name="attributes"')
            file_index = body.index(b'name="file"')
            assert attr_index < file_index
            assert b'filename="receipt-demo.json"' in body
            uploads.append({"body": body, "content_type": content_type})
            state["uploaded"] = True
            return httpx.Response(201, json={"entries": [_folder_item("555", "receipt-demo.json")]})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    gateway = _gateway_client(handler)
    content = b'{"schema_version": 1}'
    first = await gateway.upload_receipt(
        "receipt-demo.json", content, content_type="application/json"
    )
    assert first.file_id == "555"
    assert first.web_url == "https://app.box.com/file/555"
    assert len(uploads) == 1
    body = uploads[0]["body"]
    assert (
        json.dumps({"name": "receipt-demo.json", "parent": {"id": receipts_dir}}).encode() in body
    )

    # Retrying with the same deterministic name returns the existing file and
    # does not upload a duplicate.
    second = await gateway.upload_receipt(
        "receipt-demo.json", b"changed", content_type="application/json"
    )
    assert second.file_id == "555"
    assert len(uploads) == 1


async def test_replace_file_posts_to_file_content_endpoint() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        if request.url.path.endswith("/upload/files/555/content"):
            assert b'name="file"' in request.content
            return httpx.Response(200, json={"entries": [_folder_item("555", "report.md")]})
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    gateway = _gateway_client(handler)
    result = await gateway.replace_file(
        "555", "report.md", b"# report", content_type="text/markdown"
    )
    assert result.file_id == "555"
    assert ("POST", f"/v1/gateway/box/{CONNECTION_ID}/upload/files/555/content") in seen


async def test_gateway_401_maps_to_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/gateway/list":
            return httpx.Response(200, json=_discovery_payload())
        return httpx.Response(401, json={"message": "token expired"})

    gateway = _gateway_client(handler)
    with pytest.raises(BoxUnavailableError, match="authorization failed"):
        await gateway.list_backups()


async def test_invalid_file_id_rejected_before_network() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be made")

    gateway = _gateway_client(handler)
    with pytest.raises(ValueError, match="Invalid Box file id"):
        await gateway.get_backup("../etc/passwd")


async def test_local_box_client_roundtrip(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    client = LocalBoxClient(tmp_path / "local_box", settings)
    status = await client.status()
    assert status.connected is True
    assert status.provider == "local_box"
    backups, receipts = settings.box_backups_folder, settings.box_receipts_folder
    backups_dir = tmp_path / "local_box" / settings.box_workspace_folder / backups
    receipts_dir = tmp_path / "local_box" / settings.box_workspace_folder / receipts
    backups_dir.mkdir(parents=True, exist_ok=True)
    receipts_dir.mkdir(parents=True, exist_ok=True)
    (backups_dir / "good.sqlite").write_bytes(b"SQLite format 3\x00demo")
    (backups_dir / ".hidden.sqlite").write_bytes(b"SQLite format 3\x00hidden")
    (backups_dir / "escape.sqlite").symlink_to(tmp_path / "outside.sqlite")
    (tmp_path / "outside.sqlite").write_bytes(b"SQLite format 3\x00outside")

    files = await client.list_backups()
    assert [item.name for item in files] == ["good.sqlite"]
    file_id = files[0].file_id
    downloaded = await client.download_backup(
        file_id, tmp_path / "stage" / "good.sqlite", max_bytes=1024
    )
    assert downloaded.size_bytes == 20
    assert (tmp_path / "stage" / "good.sqlite").read_bytes() == b"SQLite format 3\x00demo"

    with pytest.raises(BackupTooLargeError):
        await client.download_backup(file_id, tmp_path / "stage" / "big.sqlite", max_bytes=4)
    with pytest.raises(BoxNotFoundError):
        await client.download_backup("local_missing", tmp_path / "x", max_bytes=10)

    uploaded = await client.upload_receipt(
        "receipt-1.json", b'{"ok": true}', content_type="application/json"
    )
    assert uploaded.name == "receipt-1.json"
    assert (receipts_dir / "receipt-1.json").read_bytes() == b'{"ok": true}'
    replaced = await client.replace_file(
        uploaded.file_id, "receipt-1.json", b'{"ok": "new"}', content_type="application/json"
    )
    assert replaced.size_bytes == 13
    with pytest.raises(BoxNotFoundError):
        await client.replace_file("local_missing", "receipt-1.json", b"", content_type="text/plain")
