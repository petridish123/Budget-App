#!/usr/bin/env python3
"""Serve the private budget dashboard and read-only SQLite API on loopback."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


HERE = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BUDGET_DB", "../Scheduler/data/scheduler.sqlite3")).expanduser()
if not DB_PATH.is_absolute():
    DB_PATH = (HERE / DB_PATH).resolve()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(HERE), **kwargs)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/transactions":
            if parsed.path.startswith("/api/"):
                self.send_error(404)
                return
            return super().do_GET()
        month = parse_qs(parsed.query).get("month", [""])[0]
        try:
            year_text, month_text = month.split("-", 1)
            year, month_number = int(year_text), int(month_text)
            date(year, month_number, 1)
        except (ValueError, TypeError):
            self._json(400, {"error": "month must be YYYY-MM"})
            return
        start = f"{year:04d}-{month_number:02d}-01"
        end = f"{year + (month_number == 12):04d}-{1 if month_number == 12 else month_number + 1:02d}-01"
        try:
            connection = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
            connection.row_factory = sqlite3.Row
            results = connection.execute(
                "SELECT t.transaction_date, t.name, t.amount_cents, t.transaction_type, c.name AS category "
                "FROM transactions t LEFT JOIN categories c ON c.id = t.category_id "
                "WHERE t.transaction_date >= ? AND t.transaction_date < ? "
                "ORDER BY t.transaction_date DESC, t.id DESC",
                (start, end),
            ).fetchall()
            total = connection.execute(
                "SELECT COALESCE(SUM(amount_cents), 0) FROM transactions "
                "WHERE transaction_type = 'expense' AND transaction_date >= ? AND transaction_date < ?",
                (start, end),
            ).fetchone()[0]
            connection.close()
        except sqlite3.Error:
            self._json(503, {"error": "Budget database unavailable"})
            return
        self._json(200, {
            "month": month,
            "currency": "USD",
            "monthly_total_cents": int(total),
            "transactions": [dict(row) for row in results],
        })

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        super().end_headers()

    def _json(self, status: int, payload: dict) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(encoded)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("PORT", "8787"))), Handler)
    print(f"Dashboard listening on http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()
