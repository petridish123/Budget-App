"""Job data model and JSON time parsing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from script_safety import inspect_python_script


class RequestError(ValueError):
    """Raised when an incoming job does not meet the API contract."""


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
        resolved_scripts_dir = scripts_dir.resolve()
        for name in files:
            if not isinstance(name, str) or not name or Path(name).name != name or "\\" in name:
                raise RequestError("Each file must be a file name inside the scripts directory")
            candidate = (resolved_scripts_dir / name).resolve()
            try:
                candidate.relative_to(resolved_scripts_dir)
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
