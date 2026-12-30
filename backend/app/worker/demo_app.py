"""Repository-owned Demo Orders application used for recovery checks.

This file is uploaded into the disposable recovery environment and launched
with a fixed command. It uses only the Python standard library and opens the
restored SQLite database in read-only, immutable mode. It never executes
anything from the database or backup.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

APP_ID = "backcheck-demo-orders"


def sqlite_uri(database: Path) -> str:
    return f"{database.resolve().as_uri()}?mode=ro&immutable=1"


class DemoHandler(BaseHTTPRequestHandler):
    database_uri = ""
    server_version = "BackcheckDemoApp/1.0"
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # Keep the recovery environment's output quiet and deterministic.
        return

    def _send_json(self, status: int, payload: dict[str, object]) -> None:
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _query_one(self, sql: str) -> sqlite3.Row:
        connection = sqlite3.connect(self.database_uri, uri=True, timeout=2.0)
        try:
            connection.row_factory = sqlite3.Row
            cursor = connection.execute(sql)
            row = cursor.fetchone()
            if row is None:
                raise sqlite3.DatabaseError("query returned no rows")
            return row
        finally:
            connection.close()

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = urlsplit(self.path).path

        if path == "/healthz":
            try:
                self._query_one("SELECT 1 AS ok")
            except sqlite3.Error:
                self._send_json(
                    503,
                    {"status": "unhealthy", "app": APP_ID, "database": "error"},
                )
                return
            self._send_json(200, {"status": "ok", "app": APP_ID, "database": "ok"})
            return

        if path == "/orders/summary":
            try:
                row = self._query_one(
                    "SELECT COUNT(*) AS order_count, "
                    "COALESCE(SUM(total_cents), 0) AS total_cents FROM orders"
                )
            except sqlite3.Error:
                self._send_json(
                    503,
                    {"status": "unavailable", "app": APP_ID, "error": "database_read_failed"},
                )
                return
            self._send_json(
                200,
                {
                    "status": "ok",
                    "order_count": int(row["order_count"]),
                    "total_cents": int(row["total_cents"]),
                },
            )
            return

        self._send_json(404, {"status": "not_found"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        self._send_json(405, {"status": "method_not_allowed"})

    def do_PUT(self) -> None:  # noqa: N802 - http.server API
        self._send_json(405, {"status": "method_not_allowed"})

    def do_DELETE(self) -> None:  # noqa: N802 - http.server API
        self._send_json(405, {"status": "method_not_allowed"})


class DemoServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def build_server(database: Path, host: str, port: int) -> DemoServer:
    handler = type("BoundDemoHandler", (DemoHandler,), {"database_uri": sqlite_uri(database)})
    return DemoServer((host, port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BACKCHECK Demo Orders application")
    parser.add_argument("--db", required=True, type=Path, help="Restored SQLite database path")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args(argv)

    if args.host != "127.0.0.1":
        parser.error("Demo app only binds to 127.0.0.1")

    server = build_server(args.db, args.host, args.port)
    try:
        server.serve_forever(poll_interval=0.1)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
