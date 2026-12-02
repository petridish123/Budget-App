#!/usr/bin/env python3
"""Weekly Gmail-label transaction importer."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from database import BudgetDatabase
from gmail_client import GmailLabelReader
from transaction_parser import TransactionParser


BASE_DIR = Path(__file__).resolve().parent


def load_config(config_path: Path) -> dict[str, Any]:
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(
            f"Config file not found: {config_path}. Copy config.example.json to config.json and edit it."
        ) from exc
    if not isinstance(config, dict):
        raise ValueError("Configuration must be a JSON object")
    for section in ("gmail", "patterns"):
        if not isinstance(config.get(section), dict):
            raise ValueError(f"Configuration must include a '{section}' object")
    return config


def resolve_config_path(config_dir: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (config_dir / path).resolve()


def run(config_path: Path, authorize: bool) -> None:
    config_path = config_path.resolve()
    config = load_config(config_path)
    config_dir = config_path.parent
    reader = GmailLabelReader(config["gmail"], config_dir, authorize=authorize)
    if authorize:
        print("Gmail OAuth authorization completed. The token is stored locally.")
        return

    database_path = resolve_config_path(
        config_dir,
        config.get("database", "../Scheduler/data/scheduler.sqlite3"),
    )
    schema_path = resolve_config_path(config_dir, config.get("schema", "budget_tables.sql"))
    database = BudgetDatabase(database_path, schema_path)
    timezone_name = config.get("timezone", "America/Denver")
    parser = TransactionParser(config["patterns"], timezone_name=timezone_name)
    summary = database.import_messages(reader.messages(), parser)
    start_date, end_date, total_cents = database.expense_total_last_7_days(timezone_name)
    total_amount = f"${total_cents // 100:,}.{total_cents % 100:02d}"
    subject = "Your 7-day spending total"
    body = (
        f"Your total spending from {start_date} through {end_date} "
        f"({timezone_name}) was {total_amount}."
    )
    reader.send_to_self(subject, body)
    result = summary.__dict__.copy()
    result.update(
        email_sent=True,
        report_start_date=start_date,
        report_end_date=end_date,
        spending_total=total_amount,
    )
    print(json.dumps(result, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description="Import transactions from one Gmail label")
    parser.add_argument(
        "command",
        choices=("authorize", "run"),
        help="authorize once with OAuth, or import labeled messages",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=BASE_DIR / "config.json",
        help="path to the pipeline JSON configuration",
    )
    args = parser.parse_args()
    run(args.config, authorize=args.command == "authorize")


if __name__ == "__main__":
    main()
