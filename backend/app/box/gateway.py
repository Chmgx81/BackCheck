"""Live Box access through the Sprites connector gateway.

The gateway base URL and request shape come from the discovery response
(`GET /v1/gateway/list` inside a Sprite). No Box token is ever handled here and
gateway calls never send an Authorization header: the gateway attaches the
credential for the calling Sprite.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.box.base import (
    BackupTooLargeError,
    BoxClient,
    BoxConnectionStatus,
    BoxError,
    BoxFile,
    BoxNotFoundError,
    BoxUnavailableError,
    BoxUploadResult,
    DownloadedArtifact,
    validate_artifact_name,
    validate_file_id,
)
from app.config import Settings

GATEWAY_HOST = "sprite.internal"
GATEWAY_PATH_PREFIX = "/v1/gateway/"
BOX_WEB_FILE_URL = "https://app.box.com/file/{file_id}"
FOLDER_ITEMS_FIELDS = "id,name,type,size,modified_at"
LIST_LIMIT = 100


def _sanitize(value: object, limit: int = 240) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


@dataclass(frozen=True)
class GatewayConnection:
    provider: str
    connection_id: str
    base_url: str
    scopes: str | None
    account_name: str | None


@dataclass(frozen=True)
class Workspace:
    workspace_id: str
    backups_id: str
    receipts_id: str


@dataclass(frozen=True)
class _Entry:
    entry_id: str
    name: str
    entry_type: str
    size_bytes: int | None
    modified_at: str | None


def _validate_gateway_url(value: object) -> str:
    if not isinstance(value, str):
        raise BoxUnavailableError("Box connector discovery did not return a gateway URL")
    parsed = urlsplit(value)
    invalid = (
        parsed.scheme != "http"
        or parsed.hostname != GATEWAY_HOST
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or bool(parsed.query)
        or bool(parsed.fragment)
        or not parsed.path.startswith(GATEWAY_PATH_PREFIX)
        or parsed.path.rstrip("/") in {"/v1/gateway", "/v1/gateway/list"}
        or ".." in parsed.path.split("/")
        or "//" in parsed.path
    )
    if invalid:
        raise BoxUnavailableError("Box connector discovery returned an unexpected gateway URL")
    return value.rstrip("/")


class BoxGatewayClient(BoxClient):
    provider = "box"

    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None) -> None:
        self._settings = settings
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.box_http_timeout_seconds, connect=10.0),
            follow_redirects=False,
        )
        self._connection: GatewayConnection | None = None
        self._workspace: Workspace | None = None
        self._workspace_lock = asyncio.Lock()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _discover(self) -> GatewayConnection:
        if self._connection is not None:
            return self._connection
        provider = self._settings.box_connector_name
        try:
            response = await self._client.get(self._settings.box_gateway_discovery_url)
        except httpx.HTTPError as exc:
            raise BoxUnavailableError(
                "Box connector gateway is not reachable. BackCheck must run inside its "
                "Fly.io Sprite with the Box connector authorized."
            ) from exc
        if response.status_code != 200:
            raise BoxUnavailableError(
                f"Box connector discovery failed (HTTP {response.status_code})."
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise BoxUnavailableError("Box connector discovery returned invalid JSON.") from exc
        if not isinstance(payload, dict):
            raise BoxUnavailableError("Box connector discovery returned an unexpected response.")

        connections = payload.get("connections")
        if isinstance(connections, list):
            for item in connections:
                if isinstance(item, dict) and item.get("provider") == provider:
                    connection_id = item.get("id")
                    if not isinstance(connection_id, str):
                        raise BoxUnavailableError(
                            "Box connector discovery omitted the connection id."
                        )
                    validate_file_id(connection_id)
                    scopes = item.get("scopes") if isinstance(item.get("scopes"), str) else None
                    account_name = item.get("provider_account_name") or item.get("display_name")
                    self._connection = GatewayConnection(
                        provider=provider,
                        connection_id=connection_id,
                        base_url=_validate_gateway_url(item.get("gateway_base_url")),
                        scopes=str(scopes) if scopes else None,
                        account_name=str(account_name) if account_name else None,
                    )
                    return self._connection

        restricted = payload.get("restricted")
        if isinstance(restricted, list):
            for item in restricted:
                if isinstance(item, dict) and item.get("provider") == provider:
                    reason = item.get("access_reason") or item.get("reason") or "no access policy"
                    raise BoxUnavailableError(
                        f"Box connector is restricted for this Sprite: {_sanitize(reason)}"
                    )

        raise BoxUnavailableError(
            "Box connector is not authorized yet. Add Box in the Fly dashboard and grant "
            "access to the backcheck Sprite."
        )

    async def status(self) -> BoxConnectionStatus:
        try:
            connection = await self._discover()
        except BoxError as exc:
            return BoxConnectionStatus(connected=False, provider=self.provider, error=str(exc))
        return BoxConnectionStatus(
            connected=True,
            provider=connection.provider,
            account_name=connection.account_name,
            scopes=connection.scopes,
        )

    def _error_for_status(self, status_code: int, *, action: str) -> BoxError:
        if status_code == 404:
            return BoxNotFoundError(f"Box {action} target was not found (HTTP 404).")
        if status_code in {401, 403}:
            return BoxUnavailableError(
                f"Box connector authorization failed (HTTP {status_code}). "
                "Re-authorize the Box connector in the Fly dashboard."
            )
        return BoxUnavailableError(f"Box {action} failed (HTTP {status_code}).")

    async def _request_json(self, method: str, path: str, **kwargs: Any) -> Any:
        connection = await self._discover()
        try:
            response = await self._client.request(method, connection.base_url + path, **kwargs)
        except httpx.HTTPError as exc:
            raise BoxUnavailableError(
                "Box connector gateway request failed due to a network error."
            ) from exc
        if response.status_code >= 400:
            raise self._error_for_status(response.status_code, action="gateway request")
        try:
            return response.json()
        except ValueError as exc:
            raise BoxUnavailableError("Box connector gateway returned invalid JSON.") from exc

    def _parse_entry(self, raw: object) -> _Entry:
        if not isinstance(raw, dict):
            raise BoxUnavailableError("Box folder listing contained an invalid entry.")
        entry_type = raw.get("type")
        entry_id = raw.get("id")
        name = raw.get("name")
        if entry_type not in {"file", "folder"} or not isinstance(entry_id, str):
            raise BoxUnavailableError("Box folder listing contained an invalid entry.")
        validate_file_id(entry_id)
        if not isinstance(name, str) or not name:
            raise BoxUnavailableError("Box folder listing contained an entry without a name.")
        size = raw.get("size")
        size_bytes = int(size) if isinstance(size, int) and not isinstance(size, bool) else None
        modified = raw.get("modified_at") if isinstance(raw.get("modified_at"), str) else None
        return _Entry(
            entry_id=entry_id,
            name=name,
            entry_type=str(entry_type),
            size_bytes=size_bytes,
            modified_at=modified,
        )

    async def _list_folder(self, folder_id: str) -> list[_Entry]:
        validate_file_id(folder_id)
        entries: list[_Entry] = []
        offset = 0
        max_items = self._settings.box_max_list_items
        while True:
            payload = await self._request_json(
                "GET",
                f"/2.0/folders/{folder_id}/items",
                params={
                    "fields": FOLDER_ITEMS_FIELDS,
                    "limit": LIST_LIMIT,
                    "offset": offset,
                },
            )
            if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
                raise BoxUnavailableError("Box folder listing returned an unexpected response.")
            page = payload["entries"]
            for item in page:
                entries.append(self._parse_entry(item))
                if len(entries) > max_items:
                    raise BoxUnavailableError(
                        "Box folder contains more entries than the configured listing limit."
                    )
            total = payload.get("total_count")
            offset += len(page)
            if not page or len(page) < LIST_LIMIT:
                break
            if isinstance(total, int) and offset >= total:
                break
        return entries

    async def _ensure_workspace(self) -> Workspace:
        if self._workspace is not None:
            return self._workspace

        async with self._workspace_lock:
            if self._workspace is not None:
                return self._workspace

            async def ensure_folder(parent_id: str, name: str) -> str:
                for entry in await self._list_folder(parent_id):
                    if entry.entry_type == "folder" and entry.name == name:
                        return entry.entry_id
                created = await self._request_json(
                    "POST",
                    "/2.0/folders",
                    json={"name": name, "parent": {"id": parent_id}},
                )
                if not isinstance(created, dict) or not isinstance(created.get("id"), str):
                    raise BoxUnavailableError(
                        "Box folder creation returned an unexpected response."
                    )
                folder_id = validate_file_id(created["id"])
                return folder_id

            workspace_id = await ensure_folder("0", self._settings.box_workspace_folder)
            backups_id = await ensure_folder(workspace_id, self._settings.box_backups_folder)
            receipts_id = await ensure_folder(workspace_id, self._settings.box_receipts_folder)
            self._workspace = Workspace(
                workspace_id=workspace_id,
                backups_id=backups_id,
                receipts_id=receipts_id,
            )
            return self._workspace

    async def list_backups(self) -> list[BoxFile]:
        workspace = await self._ensure_workspace()
        entries = await self._list_folder(workspace.backups_id)
        files = [
            BoxFile(
                file_id=entry.entry_id,
                name=entry.name,
                size_bytes=entry.size_bytes,
                modified_at=entry.modified_at,
            )
            for entry in entries
            if entry.entry_type == "file"
        ]
        return sorted(files, key=lambda item: (item.name.lower(), item.file_id))

    async def get_backup(self, file_id: str) -> BoxFile:
        validate_file_id(file_id)
        for item in await self.list_backups():
            if item.file_id == file_id:
                return item
        raise BoxNotFoundError(f"Backup file {file_id} was not found in the Box backups folder.")

    async def download_backup(
        self, file_id: str, destination: Path, *, max_bytes: int
    ) -> DownloadedArtifact:
        validate_file_id(file_id)
        connection = await self._discover()
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        url = f"{connection.base_url}/2.0/files/{file_id}/content"
        digest = hashlib.sha256()
        total = 0
        try:
            async with self._client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise self._error_for_status(response.status_code, action="file download")
                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit():
                    if int(content_length) > max_bytes:
                        raise BackupTooLargeError(
                            "Backup file exceeds the configured maximum size limit."
                        )
                with partial.open("wb") as handle:
                    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise BackupTooLargeError(
                                "Backup file exceeds the configured maximum size limit."
                            )
                        handle.write(chunk)
                        digest.update(chunk)
            os.replace(partial, destination)
            return DownloadedArtifact(path=destination, sha256=digest.hexdigest(), size_bytes=total)
        except BoxError:
            raise
        except httpx.HTTPError as exc:
            raise BoxUnavailableError("Box file download failed due to a network error.") from exc
        except OSError as exc:
            raise BoxUnavailableError("Could not write the downloaded backup to staging.") from exc
        finally:
            if partial.exists():
                try:
                    partial.unlink()
                except OSError:
                    pass

    def _upload_result(
        self, payload: object, fallback_name: str, content_size: int
    ) -> BoxUploadResult:
        entry: object = payload
        if isinstance(payload, dict) and isinstance(payload.get("entries"), list):
            entries = payload["entries"]
            entry = entries[0] if entries else None
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise BoxUnavailableError("Box upload returned an unexpected response.")
        file_id = validate_file_id(entry["id"])
        name = entry.get("name") if isinstance(entry.get("name"), str) else fallback_name
        size = entry.get("size")
        size_bytes = (
            int(size) if isinstance(size, int) and not isinstance(size, bool) else content_size
        )
        return BoxUploadResult(
            file_id=file_id,
            name=str(name),
            size_bytes=size_bytes,
            web_url=BOX_WEB_FILE_URL.format(file_id=file_id),
        )

    async def _upload_multipart(self, path: str, fields: list[tuple[str, Any]]) -> object:
        connection = await self._discover()
        try:
            response = await self._client.post(connection.base_url + path, files=fields)
        except httpx.HTTPError as exc:
            raise BoxUnavailableError("Box upload failed due to a network error.") from exc
        if response.status_code >= 400:
            raise self._error_for_status(response.status_code, action="upload")
        try:
            return response.json()
        except ValueError as exc:
            raise BoxUnavailableError("Box upload returned invalid JSON.") from exc

    async def upload_receipt(
        self, name: str, content: bytes, *, content_type: str
    ) -> BoxUploadResult:
        validate_artifact_name(name)
        workspace = await self._ensure_workspace()
        # Idempotency: a retry with the same deterministic name returns the
        # existing file instead of creating a duplicate.
        for entry in await self._list_folder(workspace.receipts_id):
            if entry.entry_type == "file" and entry.name == name:
                return BoxUploadResult(
                    file_id=entry.entry_id,
                    name=name,
                    size_bytes=entry.size_bytes,
                    web_url=BOX_WEB_FILE_URL.format(file_id=entry.entry_id),
                )
        attributes = json.dumps({"name": name, "parent": {"id": workspace.receipts_id}})
        payload = await self._upload_multipart(
            "/upload/files/content",
            [
                ("attributes", (None, attributes)),
                ("file", (name, content, content_type)),
            ],
        )
        return self._upload_result(payload, name, len(content))

    async def replace_file(
        self, file_id: str, name: str, content: bytes, *, content_type: str
    ) -> BoxUploadResult:
        validate_file_id(file_id)
        validate_artifact_name(name)
        payload = await self._upload_multipart(
            f"/upload/files/{file_id}/content",
            [("file", (name, content, content_type))],
        )
        return self._upload_result(payload, name, len(content))
