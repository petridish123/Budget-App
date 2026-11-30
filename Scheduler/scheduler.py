#!/usr/bin/env python3
"""Small persistent, file-based job scheduler for Raspberry Pi."""

from __future__ import annotations

import argparse
import ast
import heapq
import ipaddress
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SQL_TYPES = {"INTEGER", "REAL", "TEXT", "BLOB", "NUMERIC"}
MAX_BODY_BYTES = 1024 * 1024
MAX_SCRIPT_BYTES = 1024 * 1024

# This is a conservative static policy. It blocks common ways to launch other
# programs, execute dynamically constructed code, or destructively alter files.
BLOCKED_MODULES = {"subprocess", "ctypes", "multiprocessing", "pty", "commands", "pickle", "marshal"}
BLOCKED_BUILTINS = {
    "eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr",
    "vars", "globals", "locals",
}
BLOCKED_INTROSPECTION = {"__dict__", "__getattribute__", "__subclasses__", "__globals__", "__code__"}
BLOCKED_QUALIFIED_CALLS = {
    "os.system", "os.popen", "os.startfile", "os.open", "os.remove", "os.unlink",
    "os.rmdir", "os.removedirs", "os.rename", "os.replace", "os.truncate",
    "os.chmod", "os.chown", "os.kill", "os.fork", "os.forkpty", "os.posix_spawn",
    "os.posix_spawnp", "os.execv",
    "os.execve", "os.execvp", "os.execvpe", "os.execl", "os.execlp", "os.execlpe",
    "os.spawnl", "os.spawnle", "os.spawnlp", "os.spawnlpe", "os.spawnv",
    "os.spawnve", "os.spawnvp", "os.spawnvpe", "shutil.rmtree", "shutil.move",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    "concurrent.futures.ProcessPoolExecutor", "operator.attrgetter", "importlib.import_module",
}
BLOCKED_METHODS = {
    "unlink", "rmdir", "rename", "replace", "truncate", "write_text",
    "write_bytes", "touch", "chmod", "chown",
}


class RequestError(ValueError):
    pass


def inspect_python_script(path: Path) -> list[str]:
    """Return policy violations found in a Python script using its AST."""
    try:
        if path.stat().st_size > MAX_SCRIPT_BYTES:
            return [f"script exceeds the {MAX_SCRIPT_BYTES}-byte scan limit"]
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=path.name)
    except (OSError, UnicodeError, SyntaxError) as exc:
        return [f"script could not be scanned: {exc}"]

    module_aliases: dict[str, str] = {}
    symbol_aliases: dict[str, str] = {}
    violations: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for imported in node.names:
                root = imported.name.split(".", 1)[0]
                if root in BLOCKED_MODULES:
                    violations.add(f"line {node.lineno}: import of blocked module '{root}'")
                local_name = imported.asname or root
                module_aliases[local_name] = imported.name if imported.asname else root
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".", 1)[0]
            if root in BLOCKED_MODULES:
                violations.add(f"line {node.lineno}: import of blocked module '{root}'")
            for imported in node.names:
                local_name = imported.asname or imported.name
                symbol_aliases[local_name] = f"{module}.{imported.name}".strip(".")

    def dotted_name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return symbol_aliases.get(node.id, module_aliases.get(node.id, node.id))
        if isinstance(node, ast.Attribute):
            base = dotted_name(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    path_variables: set[str] = set()

    def is_path_expression(node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in path_variables
        if isinstance(node, ast.Call):
            return dotted_name(node.func) in {"pathlib.Path", "pathlib.PurePath"}
        if isinstance(node, ast.Attribute):
            return node.attr in {"parent", "resolve", "absolute", "with_name", "with_suffix", "joinpath"} and is_path_expression(node.value)
        return False

    # Track common pathlib variables so operations on strings/lists named
    # "replace" or "remove" are not mistaken for filesystem changes.
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                value = node.value
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if value is not None and is_path_expression(value):
                    for target in targets:
                        if isinstance(target, ast.Name) and target.id not in path_variables:
                            path_variables.add(target.id)
                            changed = True

    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "__builtins__":
            violations.add(f"line {node.lineno}: direct access to __builtins__ is blocked")

        if isinstance(node, ast.Attribute):
            qualified = dotted_name(node)
            if qualified in BLOCKED_QUALIFIED_CALLS:
                violations.add(f"line {node.lineno}: access to blocked operation '{qualified}'")
            if node.attr in BLOCKED_INTROSPECTION:
                violations.add(f"line {node.lineno}: dynamic introspection attribute '{node.attr}' is blocked")
            elif node.attr in BLOCKED_METHODS and (
                is_path_expression(node.value) or (qualified or "").startswith("pathlib.Path.")
            ):
                violations.add(f"line {node.lineno}: filesystem operation '.{node.attr}()' is blocked")

        if not isinstance(node, ast.Call):
            continue
        called = dotted_name(node.func)
        final_name = called.rsplit(".", 1)[-1] if called else ""
        if final_name in BLOCKED_BUILTINS:
            violations.add(f"line {node.lineno}: dynamic code or attribute operation '{final_name}()' is blocked")
        if called in BLOCKED_QUALIFIED_CALLS:
            violations.add(f"line {node.lineno}: call to blocked operation '{called}()'")
        if final_name == "open":
            path_open = isinstance(node.func, ast.Attribute) and (
                is_path_expression(node.func.value) or (called or "").startswith("pathlib.Path.")
            )
            mode_index = 0 if path_open else 1
            mode_node = node.args[mode_index] if len(node.args) > mode_index else None
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode_node = keyword.value
            try:
                mode = ast.literal_eval(mode_node) if mode_node is not None else "r"
            except (ValueError, TypeError):
                mode = None
            if not isinstance(mode, str) or any(flag in mode for flag in "wax+"):
                violations.add(f"line {node.lineno}: file open mode may write or alter a file")

    return sorted(violations)


@dataclass(frozen=True)
class Job:
    job_id: str
    run_at: float
    files: tuple[str, ...]

    @classmethod
    def from_json(cls, data: Any, scripts_dir: Path) -> "Job":
        if not isinstance(data, dict):
            raise RequestError("Request body must be a JSON object")
        run_at = parse_run_at(data.get("run_at"))
        files = data.get("files")
        if not isinstance(files, list) or not files:
            raise RequestError("files must be a non-empty array of Python file names")
        if len(files) > 20:
            raise RequestError("A job can contain at most 20 files")

        approved_files = []
        for name in files:
            if not isinstance(name, str) or not name or Path(name).name != name:
                raise RequestError("Each file must be a file name inside the scripts directory")
            candidate = (scripts_dir / name).resolve()
            try:
                candidate.relative_to(scripts_dir.resolve())
            except ValueError as exc:
                raise RequestError("File resolves outside the scripts directory") from exc
            if candidate.suffix.lower() != ".py" or not candidate.is_file():
                raise RequestError(f"Python script does not exist in scripts directory: {name}")
            violations = inspect_python_script(candidate)
            if violations:
                raise RequestError(f"Script rejected: {name}: " + "; ".join(violations))
            approved_files.append(name)

        return cls(str(uuid.uuid4()), run_at, tuple(approved_files))


def parse_run_at(value: Any) -> float:
    if not isinstance(value, str):
        raise RequestError("run_at must be an ISO 8601 date/time with a timezone")
    try:
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise RequestError("run_at must be a valid ISO 8601 date/time") from exc
    if parsed.tzinfo is None:
        raise RequestError("run_at must include a timezone, for example +00:00")
    return parsed.astimezone(timezone.utc).timestamp()


def validate_schema_and_rows(payload: Any) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate the JSON ERD subset before generating any SQL."""
    if not isinstance(payload, dict):
        raise RequestError("sqlite must be an object containing schema and rows")
    schema = payload.get("schema")
    rows = payload.get("rows", [])
    if not isinstance(schema, dict):
        raise RequestError("sqlite.schema must be an object")
    table = schema.get("table")
    columns = schema.get("columns")
    if not isinstance(table, str) or not IDENTIFIER.fullmatch(table):
        raise RequestError("Schema table must be a simple SQL identifier")
    if not isinstance(columns, list) or not columns:
        raise RequestError("Schema columns must be a non-empty array")
    if not isinstance(rows, list) or len(rows) > 1000:
        raise RequestError("sqlite.rows must be an array of at most 1000 objects")

    cleaned_columns = []
    seen = set()
    primary_keys = 0
    for column in columns:
        if not isinstance(column, dict):
            raise RequestError("Each schema column must be an object")
        name = column.get("name")
        sql_type = column.get("type")
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            raise RequestError("Column names must be simple SQL identifiers")
        if name in seen:
            raise RequestError(f"Duplicate column name: {name}")
        seen.add(name)
        if not isinstance(sql_type, str) or sql_type.upper() not in SQL_TYPES:
            raise RequestError("Column type must be INTEGER, REAL, TEXT, BLOB, or NUMERIC")
        clean = {"name": name, "type": sql_type.upper()}
        for flag in ("primary_key", "not_null", "unique"):
            if flag in column and not isinstance(column[flag], bool):
                raise RequestError(f"Column option {flag} must be true or false")
            clean[flag] = column.get(flag, False)
        if clean["primary_key"]:
            primary_keys += 1
        if column.get("autoincrement", False):
            if not isinstance(column["autoincrement"], bool):
                raise RequestError("autoincrement must be true or false")
            if not clean["primary_key"] or clean["type"] != "INTEGER":
                raise RequestError("autoincrement requires an INTEGER primary_key")
            clean["autoincrement"] = True
        else:
            clean["autoincrement"] = False
        cleaned_columns.append(clean)
    if primary_keys > 1:
        raise RequestError("Only one primary_key column is supported")

    for row in rows:
        if not isinstance(row, dict):
            raise RequestError("Each sqlite row must be a JSON object")
        unknown = set(row) - seen
        if unknown:
            raise RequestError("Row contains unknown columns: " + ", ".join(sorted(unknown)))
    return table, cleaned_columns, rows


class Scheduler:
    def __init__(self, db_path: Path, scripts_dir: Path, logs_dir: Path, script_timeout: int):
        self.db_path = db_path
        self.scripts_dir = scripts_dir.resolve()
        self.logs_dir = logs_dir
        self.script_timeout = script_timeout
        self.condition = threading.Condition()
        self.queue: list[tuple[float, int, Job]] = []
        self.sequence = 0
        self._initialize_db()
        self._load_pending_jobs()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS scheduler_jobs ("
                "job_id TEXT PRIMARY KEY, run_at REAL NOT NULL, files_json TEXT NOT NULL, "
                "status TEXT NOT NULL, created_at REAL NOT NULL, started_at REAL, "
                "finished_at REAL, error TEXT)"
            )
            # A process that stopped mid-job may have partially run its scripts.
            # Requeue it on boot so scheduled work is not silently discarded.
            connection.execute(
                "UPDATE scheduler_jobs SET status='pending', started_at=NULL "
                "WHERE status='running'"
            )

    def _load_pending_jobs(self) -> None:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT job_id, run_at, files_json FROM scheduler_jobs WHERE status='pending'"
            ).fetchall()
        for row in rows:
            self._push(Job(row["job_id"], row["run_at"], tuple(json.loads(row["files_json"]))))

    def _push(self, job: Job) -> None:
        with self.condition:
            self.sequence += 1
            heapq.heappush(self.queue, (job.run_at, self.sequence, job))
            self.condition.notify()

    def enqueue(self, job: Job) -> None:
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO scheduler_jobs(job_id, run_at, files_json, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (job.job_id, job.run_at, json.dumps(job.files), now),
            )
        self._push(job)

    def add_sqlite_records(self, payload: Any) -> dict[str, Any]:
        table, columns, rows = validate_schema_and_rows(payload)
        quoted_table = f'"{table}"'
        definitions = []
        for column in columns:
            definition = f'"{column["name"]}" {column["type"]}'
            if column["primary_key"]:
                definition += " PRIMARY KEY"
            if column["autoincrement"]:
                definition += " AUTOINCREMENT"
            if column["not_null"]:
                definition += " NOT NULL"
            if column["unique"]:
                definition += " UNIQUE"
            definitions.append(definition)
        names = [column["name"] for column in columns]
        with self._connect() as connection:
            connection.execute(f"CREATE TABLE IF NOT EXISTS {quoted_table} ({', '.join(definitions)})")
            for row in rows:
                if row:
                    keys = list(row)
                    quoted_keys = ", ".join(f'"{key}"' for key in keys)
                    placeholders = ", ".join("?" for _ in keys)
                    connection.execute(
                        f"INSERT INTO {quoted_table} ({quoted_keys}) VALUES ({placeholders})",
                        [row[key] for key in keys],
                    )
                else:
                    connection.execute(f"INSERT INTO {quoted_table} DEFAULT VALUES")
        return {"table": table, "columns": names, "inserted": len(rows)}

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT job_id, run_at, files_json, status, created_at, started_at, "
                "finished_at, error FROM scheduler_jobs ORDER BY run_at, created_at"
            ).fetchall()
        return [
            {
                "job_id": row["job_id"],
                "run_at": datetime.fromtimestamp(row["run_at"], timezone.utc).isoformat(),
                "files": json.loads(row["files_json"]),
                "status": row["status"],
                "created_at": datetime.fromtimestamp(row["created_at"], timezone.utc).isoformat(),
                "started_at": to_iso(row["started_at"]),
                "finished_at": to_iso(row["finished_at"]),
                "error": row["error"],
            }
            for row in rows
        ]

    def run_forever(self) -> None:
        while True:
            with self.condition:
                while not self.queue:
                    self.condition.wait()
                run_at, _, job = self.queue[0]
                delay = run_at - time.time()
                if delay > 0:
                    self.condition.wait(timeout=delay)
                    continue
                heapq.heappop(self.queue)
            self._execute(job)

    def _execute(self, job: Job) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE scheduler_jobs SET status='running', started_at=?, error=NULL WHERE job_id=?",
                (time.time(), job.job_id),
            )
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.logs_dir / f"{job.job_id}.log"
        failure = None
        try:
            approved_scripts = []
            for name in job.files:
                script_path = (self.scripts_dir / name).resolve()
                script_path.relative_to(self.scripts_dir)
                if script_path.suffix.lower() != ".py" or not script_path.is_file():
                    raise RuntimeError(f"Scheduled Python script is missing: {name}")
                violations = inspect_python_script(script_path)
                if violations:
                    raise RuntimeError(f"Scheduled script rejected: {name}: " + "; ".join(violations))
                approved_scripts.append((name, script_path))

            with log_path.open("ab") as log_file:
                for name, script_path in approved_scripts:
                    log_file.write(f"\n--- {name} started {datetime.now(timezone.utc).isoformat()} ---\n".encode())
                    log_file.flush()
                    subprocess.run(
                        [sys.executable, str(script_path)],
                        cwd=str(self.scripts_dir),
                        stdout=log_file,
                        stderr=subprocess.STDOUT,
                        timeout=self.script_timeout,
                        check=True,
                    )
        except Exception as exc:  # persist failure and continue serving later jobs
            failure = str(exc)[:1000]
            print(f"Job {job.job_id} failed: {failure}", file=sys.stderr, flush=True)
        with self._connect() as connection:
            connection.execute(
                "UPDATE scheduler_jobs SET status=?, finished_at=?, error=? WHERE job_id=?",
                ("failed" if failure else "completed", time.time(), failure, job.job_id),
            )


def to_iso(timestamp: float | None) -> str | None:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp is not None else None


def make_handler(scheduler: Scheduler, token: str | None):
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
            if token is None:
                return True
            if self.headers.get("Authorization", "") == f"Bearer {token}":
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
            path = urlparse(self.path).path
            if path != "/jobs":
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
                sqlite_result = None
                if "sqlite" in payload:
                    sqlite_result = scheduler.add_sqlite_records(payload["sqlite"])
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
            except (RequestError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except sqlite3.IntegrityError as exc:
                self._send(HTTPStatus.CONFLICT, {"error": f"SQLite constraint failed: {exc}"})
            except sqlite3.Error as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"error": f"SQLite error: {exc}"})

        def log_message(self, fmt: str, *args: Any) -> None:
            print(f"{self.address_string()} - {fmt % args}", flush=True)

    from http import HTTPStatus
    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a persistent Raspberry Pi file scheduler")
    parser.add_argument("--host", default=os.environ.get("SCHEDULER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SCHEDULER_PORT", "8080")))
    parser.add_argument("--data-dir", type=Path, default=Path(os.environ.get("SCHEDULER_DATA_DIR", "data")))
    parser.add_argument("--scripts-dir", type=Path, default=Path(os.environ.get("SCHEDULER_SCRIPTS_DIR", "scripts")))
    parser.add_argument("--script-timeout", type=int, default=3600)
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.script_timeout <= 0:
        parser.error("--script-timeout must be positive")
    try:
        address = ipaddress.ip_address(args.host)
        if not address.is_loopback and not os.environ.get("SCHEDULER_TOKEN"):
            parser.error("Set SCHEDULER_TOKEN before binding beyond localhost")
    except ValueError:
        parser.error("--host must be an IP address")

    args.data_dir.mkdir(parents=True, exist_ok=True)
    args.scripts_dir.mkdir(parents=True, exist_ok=True)
    scheduler = Scheduler(args.data_dir / "scheduler.sqlite3", args.scripts_dir,
                          args.data_dir / "logs", args.script_timeout)
    worker = threading.Thread(target=scheduler.run_forever, name="scheduler-worker", daemon=True)
    worker.start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(scheduler, os.environ.get("SCHEDULER_TOKEN")))
    print(f"Scheduler listening on http://{args.host}:{args.port}", flush=True)
    print(f"Scripts directory: {args.scripts_dir.resolve()}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping scheduler", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
