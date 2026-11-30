"""SQLite persistence for scheduler jobs and optional user tables."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from job import Job


IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SQL_TYPES = {"INTEGER", "REAL", "TEXT", "BLOB", "NUMERIC"}


class SchemaRequestError(ValueError):
    """Raised when a JSON SQLite schema or row is invalid."""


def validate_schema_and_rows(payload: Any) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(payload, dict):
        raise SchemaRequestError("sqlite must be an object containing schema and rows")
    schema = payload.get("schema")
    rows = payload.get("rows", [])
    if not isinstance(schema, dict):
        raise SchemaRequestError("sqlite.schema must be an object")
    table = schema.get("table")
    columns = schema.get("columns")
    if not isinstance(table, str) or not IDENTIFIER.fullmatch(table):
        raise SchemaRequestError("Schema table must be a simple SQL identifier")
    if not isinstance(columns, list) or not columns:
        raise SchemaRequestError("Schema columns must be a non-empty array")
    if not isinstance(rows, list) or len(rows) > 1000:
        raise SchemaRequestError("sqlite.rows must be an array of at most 1000 objects")

    cleaned_columns = []
    seen = set()
    primary_keys = 0
    for column in columns:
        if not isinstance(column, dict):
            raise SchemaRequestError("Each schema column must be an object")
        name = column.get("name")
        sql_type = column.get("type")
        if not isinstance(name, str) or not IDENTIFIER.fullmatch(name):
            raise SchemaRequestError("Column names must be simple SQL identifiers")
        if name in seen:
            raise SchemaRequestError(f"Duplicate column name: {name}")
        seen.add(name)
        if not isinstance(sql_type, str) or sql_type.upper() not in SQL_TYPES:
            raise SchemaRequestError("Column type must be INTEGER, REAL, TEXT, BLOB, or NUMERIC")
        clean = {"name": name, "type": sql_type.upper()}
        for flag in ("primary_key", "not_null", "unique"):
            if flag in column and not isinstance(column[flag], bool):
                raise SchemaRequestError(f"Column option {flag} must be true or false")
            clean[flag] = column.get(flag, False)
        if clean["primary_key"]:
            primary_keys += 1
        if column.get("autoincrement", False):
            if not isinstance(column["autoincrement"], bool):
                raise SchemaRequestError("autoincrement must be true or false")
            if not clean["primary_key"] or clean["type"] != "INTEGER":
                raise SchemaRequestError("autoincrement requires an INTEGER primary_key")
            clean["autoincrement"] = True
        else:
            clean["autoincrement"] = False
        cleaned_columns.append(clean)
    if primary_keys > 1:
        raise SchemaRequestError("Only one primary_key column is supported")
    for row in rows:
        if not isinstance(row, dict):
            raise SchemaRequestError("Each sqlite row must be a JSON object")
        unknown = set(row) - seen
        if unknown:
            raise SchemaRequestError("Row contains unknown columns: " + ", ".join(sorted(unknown)))
    return table, cleaned_columns, rows


class SchedulerStore:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_db()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _initialize_db(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS scheduler_jobs ("
                "job_id TEXT PRIMARY KEY, run_at REAL NOT NULL, files_json TEXT NOT NULL, "
                "status TEXT NOT NULL, created_at REAL NOT NULL, started_at REAL, "
                "finished_at REAL, error TEXT)"
            )
            connection.execute(
                "UPDATE scheduler_jobs SET status='pending', started_at=NULL WHERE status='running'"
            )

    def get_pending_jobs(self) -> list[Job]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT job_id, run_at, files_json FROM scheduler_jobs WHERE status='pending'"
            ).fetchall()
        return [Job(row["job_id"], row["run_at"], tuple(json.loads(row["files_json"]))) for row in rows]

    def enqueue_job(self, job: Job) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO scheduler_jobs(job_id, run_at, files_json, status, created_at) "
                "VALUES (?, ?, ?, 'pending', ?)",
                (job.job_id, job.run_at, json.dumps(job.files), time.time()),
            )

    def mark_running(self, job_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE scheduler_jobs SET status='running', started_at=?, error=NULL WHERE job_id=?",
                (time.time(), job_id),
            )

    def finish_job(self, job_id: str, error: str | None) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE scheduler_jobs SET status=?, finished_at=?, error=? WHERE job_id=?",
                ("failed" if error else "completed", time.time(), error, job_id),
            )

    def add_sqlite_records(self, payload: Any) -> dict[str, Any]:
        if isinstance(payload, str):
            return self.execute_schema_sql(payload)
        if isinstance(payload, dict) and "sql" in payload:
            if "schema" in payload or "rows" in payload:
                raise SchemaRequestError("Provide either sqlite.sql or schema/rows, not both")
            return self.execute_schema_sql(payload["sql"])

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

    def execute_schema_sql(self, sql: Any) -> dict[str, Any]:
        """Execute schema-only SQL with an SQLite authorizer limiting its effects."""
        if not isinstance(sql, str) or not sql.strip():
            raise SchemaRequestError("sqlite SQL must be a non-empty string")
        if len(sql.encode("utf-8")) > 1024 * 1024:
            raise SchemaRequestError("sqlite SQL cannot exceed 1 MiB")
        statements = split_sql_statements(sql)
        if not statements:
            raise SchemaRequestError("sqlite SQL must contain at least one statement")
        if len(statements) > 100:
            raise SchemaRequestError("sqlite SQL cannot contain more than 100 statements")

        def authorize(action: int, arg1: str | None, arg2: str | None,
                      database: str | None, trigger: str | None) -> int:
            del database, trigger
            if action == sqlite3.SQLITE_CREATE_TABLE:
                table = (arg1 or "").lower()
                return sqlite3.SQLITE_DENY if table == "scheduler_jobs" or table.startswith("sqlite_") else sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_CREATE_INDEX:
                index_name = (arg1 or "").lower()
                table = (arg2 or "").lower()
                internal_index = index_name.startswith("sqlite_") and not index_name.startswith("sqlite_autoindex_")
                forbidden = table == "scheduler_jobs" or internal_index
                return sqlite3.SQLITE_DENY if forbidden else sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                return sqlite3.SQLITE_DENY if (arg1 or "").lower() == "scheduler_jobs" else sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_PRAGMA:
                pragma = (arg1 or "").lower()
                value = (arg2 or "").upper()
                if pragma == "foreign_keys" and value in {"", "1", "ON", "TRUE"}:
                    return sqlite3.SQLITE_OK
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION:
                function = (arg2 or arg1 or "").lower()
                allowed_functions = {"length", "trim", "lower", "upper", "abs", "coalesce", "round"}
                return sqlite3.SQLITE_OK if function in allowed_functions else sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_DENY

        def is_pragma(statement: str) -> bool:
            # Permit leading whitespace and SQL comments before a PRAGMA.
            remaining = statement.lstrip()
            while True:
                if remaining.startswith("--"):
                    _, separator, remaining = remaining.partition("\n")
                    if not separator:
                        return False
                    remaining = remaining.lstrip()
                elif remaining.startswith("/*"):
                    end = remaining.find("*/", 2)
                    if end < 0:
                        return False
                    remaining = remaining[end + 2:].lstrip()
                else:
                    return remaining[:6].upper() == "PRAGMA"

        pragmas = [statement for statement in statements if is_pragma(statement)]
        schema_statements = [statement for statement in statements if not is_pragma(statement)]
        connection = self._connect()
        connection.set_authorizer(authorize)
        try:
            # PRAGMA foreign_keys must be set before beginning the schema transaction.
            for statement in pragmas:
                connection.execute(statement)
            if schema_statements:
                connection.execute("BEGIN")
                for statement in schema_statements:
                    connection.execute(statement)
                connection.commit()
        except sqlite3.Error as exc:
            connection.rollback()
            raise SchemaRequestError(f"SQL schema was rejected: {exc}") from exc
        finally:
            connection.set_authorizer(None)
            connection.close()
        return {"executed_statements": len(statements)}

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


def to_iso(timestamp: float | None) -> str | None:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp is not None else None


def split_sql_statements(sql: str) -> list[str]:
    """Split SQL at complete SQLite statements, including semicolons in strings/comments."""
    statements = []
    pending: list[str] = []
    for character in sql:
        pending.append(character)
        if character == ";":
            candidate = "".join(pending)
            if sqlite3.complete_statement(candidate):
                if candidate.strip():
                    statements.append(candidate)
                pending = []
    trailing = "".join(pending)
    if trailing.strip():
        statements.append(trailing)
    return statements
