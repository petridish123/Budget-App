"""HTTP request handlers for submitting and listing jobs."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import urlparse

from job import Job, RequestError
from job_scheduler import JobScheduler
from storage import SchemaRequestError


MAX_BODY_BYTES = 1024 * 1024


def make_handler(scheduler: JobScheduler, token: str | None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PiScheduler/1.0"

        def _send(self, status: int, body: Any) -> None:
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def _authorized(self) -> bool:
            if token is None or self.headers.get("Authorization", "") == f"Bearer {token}":
                return True
            self._send(HTTPStatus.UNAUTHORIZED, {"error": "Authorization bearer token required"})
            return False

        def do_GET(self) -> None:
            if urlparse(self.path).path != "/jobs":
                self._send(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            if self._authorized():
                self._send(HTTPStatus.OK, {"jobs": scheduler.list_jobs()})

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/jobs":
                self._send(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            if not self._authorized():
                return
            try:
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                except ValueError as exc:
                    raise RequestError("Content-Length must be an integer") from exc
                if size <= 0 or size > MAX_BODY_BYTES:
                    raise RequestError("Content-Length must be between 1 and 1048576 bytes")
                payload = json.loads(self.rfile.read(size).decode("utf-8"))
                job = Job.from_json(payload, scheduler.scripts_dir)
                sqlite_result = scheduler.add_sqlite_records(payload["sqlite"]) if "sqlite" in payload else None
                scheduler.enqueue(job)
                response = {
                    "job_id": job.job_id,
                    "run_at": datetime.fromtimestamp(job.run_at, timezone.utc).isoformat(),
                    "files": list(job.files),
                    "status": "pending",
                }
                if sqlite_result is not None:
                    response["sqlite"] = sqlite_result
                self._send(HTTPStatus.ACCEPTED, response)
            except (RequestError, SchemaRequestError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.IntegrityError as exc:
                self._send(HTTPStatus.CONFLICT, {"error": f"SQLite constraint failed: {exc}"})
            except sqlite3.Error as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"error": f"SQLite error: {exc}"})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"{self.address_string()} - {fmt % args}", flush=True)

    return Handler
