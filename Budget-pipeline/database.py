"""Persist parsed transactions without storing email content or identifiers."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

from gmail_client import GmailMessage
from transaction_parser import TransactionParser, UnparsedEmail


@dataclass
class ImportSummary:
    messages_seen: int = 0
    transactions_inserted: int = 0
    matching_transactions_skipped: int = 0
    unparsed: int = 0


class BudgetDatabase:
    def __init__(self, database_path: Path, schema_path: Path):
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize(schema_path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self, schema_path: Path) -> None:
        if not schema_path.is_file():
            raise FileNotFoundError(f"Budget schema file not found: {schema_path}")
        with self.connect() as connection:
            self._migrate_legacy_transactions(connection)
            connection.executescript(schema_path.read_text(encoding="utf-8"))

    @staticmethod
    def _migrate_legacy_transactions(connection: sqlite3.Connection) -> None:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='transactions'"
        ).fetchone()
        if not exists:
            return
        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(transactions)").fetchall()
        }
        migrations = (
            ("transaction_date", "TEXT", "date"),
            ("name", "TEXT", "transaction_name"),
            ("amount_cents", "INTEGER", "amount" if "amount" in columns else "trans_amount"),
            ("transaction_type", "TEXT NOT NULL DEFAULT 'expense'", None),
            ("category_id", "INTEGER", None),
        )
        for column, definition, source_column in migrations:
            if column in columns:
                continue
            connection.execute(f'ALTER TABLE transactions ADD COLUMN "{column}" {definition}')
            if source_column and source_column in columns:
                if column == "amount_cents":
                    connection.execute(
                        f'UPDATE transactions SET amount_cents = '
                        f'CAST(ROUND(ABS(CAST("{source_column}" AS REAL)) * 100) AS INTEGER)'
                    )
                else:
                    connection.execute(
                        f'UPDATE transactions SET "{column}" = "{source_column}"'
                    )
            columns.add(column)

    def ingest_message(self, message: GmailMessage, parser: TransactionParser) -> str:
        try:
            transaction = parser.parse(message.body_text, message.received_at)
        except UnparsedEmail:
            return "unparsed"

        with self.connect() as connection:
            category_id = None
            if transaction.category:
                category = connection.execute(
                    "SELECT id FROM categories WHERE name = ? COLLATE NOCASE LIMIT 1",
                    (transaction.category,),
                ).fetchone()
                if category:
                    category_id = category["id"]
            existing = connection.execute(
                "SELECT 1 FROM transactions "
                "WHERE transaction_date = ? AND lower(trim(name)) = lower(trim(?)) "
                "AND amount_cents = ? AND transaction_type = ? AND category_id IS ? LIMIT 1",
                (
                    transaction.transaction_date,
                    transaction.name,
                    transaction.amount_cents,
                    transaction.transaction_type,
                    category_id,
                ),
            ).fetchone()
            if existing:
                return "matching_transaction"
            connection.execute(
                "INSERT INTO transactions "
                "(transaction_date, name, amount_cents, transaction_type, category_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    transaction.transaction_date,
                    transaction.name,
                    transaction.amount_cents,
                    transaction.transaction_type,
                    category_id,
                ),
            )
        return "inserted"

    def import_messages(self, messages, parser: TransactionParser) -> ImportSummary:
        summary = ImportSummary()
        seen_in_memory = set()
        for message in messages:
            summary.messages_seen += 1
            if message.message_id in seen_in_memory:
                summary.matching_transactions_skipped += 1
                continue
            seen_in_memory.add(message.message_id)
            result = self.ingest_message(message, parser)
            if result == "inserted":
                summary.transactions_inserted += 1
            elif result == "matching_transaction":
                summary.matching_transactions_skipped += 1
            else:
                summary.unparsed += 1
        return summary

    def expense_total_last_7_days(self, timezone_name: str) -> tuple[str, str, int]:
        local_today = datetime.now(ZoneInfo(timezone_name)).date()
        start_date = local_today - timedelta(days=6)
        end_date = local_today
        with self.connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) AS total_cents FROM transactions "
                "WHERE transaction_type = 'expense' AND transaction_date BETWEEN ? AND ?",
                (start_date.isoformat(), end_date.isoformat()),
            ).fetchone()
        return start_date.isoformat(), end_date.isoformat(), int(row["total_cents"])
