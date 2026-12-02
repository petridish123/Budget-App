"""Parse transaction fields from an email body without persisting the email."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class UnparsedEmail(ValueError):
    """Raised when a message does not contain the configured transaction fields."""


@dataclass(frozen=True)
class ParsedTransaction:
    transaction_date: str
    name: str
    amount_cents: int
    transaction_type: str
    category: str | None


def _capture(pattern: str | None, text: str, field_name: str, required: bool = False) -> str | None:
    if not pattern:
        if required:
            raise UnparsedEmail(f"No {field_name} pattern is configured")
        return None
    match = re.search(pattern, text, flags=re.IGNORECASE | re.MULTILINE)
    if not match:
        if required:
            raise UnparsedEmail(f"Could not find {field_name} in the email body")
        return None
    for group_name in (field_name, "value"):
        if group_name in match.groupdict():
            return match.group(group_name).strip()
    if match.lastindex:
        return match.group(1).strip()
    return match.group(0).strip()


class TransactionParser:
    def __init__(self, config: dict[str, Any], timezone_name: str = "America/Denver"):
        self.amount_pattern = config.get("amount_pattern")
        self.name_pattern = config.get("name_pattern")
        self.type_pattern = config.get("type_pattern")
        self.category_pattern = config.get("category_pattern")
        self.timezone_name = timezone_name
        if not isinstance(self.timezone_name, str):
            raise ValueError("timezone must be a timezone name")
        try:
            self.timezone = ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown timezone: {self.timezone_name}") from exc
        for field_name, pattern in (
            ("amount_pattern", self.amount_pattern),
            ("name_pattern", self.name_pattern),
            ("type_pattern", self.type_pattern),
            ("category_pattern", self.category_pattern),
        ):
            if pattern is not None and not isinstance(pattern, str):
                raise ValueError(f"patterns.{field_name} must be a string")
            if pattern:
                try:
                    re.compile(pattern, flags=re.IGNORECASE | re.MULTILINE)
                except re.error as exc:
                    raise ValueError(f"Invalid patterns.{field_name}: {exc}") from exc
        self.default_type = str(config.get("default_type", "expense")).lower()
        if self.default_type not in {"expense", "income", "transfer"}:
            raise ValueError("patterns.default_type must be expense, income, or transfer")
        if not isinstance(self.amount_pattern, str) or not self.amount_pattern:
            raise ValueError("patterns.amount_pattern is required")
        if not isinstance(self.name_pattern, str) or not self.name_pattern:
            raise ValueError("patterns.name_pattern is required")

    def parse(self, body: str, email_received_at: str) -> ParsedTransaction:
        amount_text = _capture(self.amount_pattern, body, "amount", required=True)
        cleaned_amount = amount_text.replace(",", "").replace("$", "").strip()
        try:
            amount = Decimal(cleaned_amount)
        except InvalidOperation as exc:
            raise UnparsedEmail(f"Invalid transaction amount: {amount_text!r}") from exc
        cents_decimal = amount.copy_abs() * 100
        if cents_decimal != cents_decimal.to_integral_value():
            raise UnparsedEmail(f"Transaction amount has more than two decimal places: {amount_text!r}")

        name = _capture(self.name_pattern, body, "name", required=True)
        name = " ".join(name.split())[:100]
        if not name:
            raise UnparsedEmail("Transaction name is empty")

        try:
            received_datetime = datetime.fromisoformat(
                email_received_at.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise UnparsedEmail("Email received date is invalid") from exc
        if received_datetime.tzinfo is None:
            received_datetime = received_datetime.replace(tzinfo=timezone.utc)
        transaction_date = received_datetime.astimezone(self.timezone).date().isoformat()

        type_value = _capture(self.type_pattern, body, "type")
        transaction_type = (type_value or self.default_type).strip().lower()
        if transaction_type not in {"expense", "income", "transfer"}:
            raise UnparsedEmail(f"Unsupported transaction type: {transaction_type!r}")
        category = _capture(self.category_pattern, body, "category")
        return ParsedTransaction(
            transaction_date=transaction_date,
            name=name,
            amount_cents=int(cents_decimal),
            transaction_type=transaction_type,
            category=category,
        )
