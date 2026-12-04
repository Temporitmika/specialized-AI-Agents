"""Save run data snapshots and logs of actual submissions."""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from .config import RunConfig

Role = Literal["author", "critic"]


def atomic_write(path: Path, data: bytes) -> None:
    """Atomically replace a file, synchronizing its contents and directory."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _json_bytes(value: object, *, indent: int | None = None) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=indent, allow_nan=False) + "\n").encode()


def _totals(rows: list[dict]) -> dict:
    costs = [Decimal(str(row["cost_usd"])) for row in rows if row["cost_usd"] is not None]
    known_cost = float(sum(costs))
    totals = {
        "attempts": len(rows),
        "known_cost_usd": known_cost,
        "cost_usd": known_cost if len(costs) == len(rows) else None,
    }
    for field in ("input_tokens", "output_tokens"):
        values = [row[field] for row in rows]
        totals[field] = sum(values) if None not in values else None
    return totals


class RunFiles:
    """Manage files and budgets for comparisons, checks, and revisions in one run."""

    def __init__(self, config: RunConfig, path: Path, summary: dict):
        self.config = config
        self.path = path
        self._summary = summary
        self._attempts: list[dict] = []
        self._model_io: list[dict] = []
        self._lock = Lock()

    @classmethod
    def create(cls, config: RunConfig) -> RunFiles:
        """Create the technical files after the caller validates settings and the key."""
        started_at = datetime.now(UTC)
        run_id = f"{started_at:%Y%m%dT%H%M%S}-{uuid4().hex}"
        path = config.directory / run_id
        path.mkdir(mode=0o700, parents=True)
        summary = {
            "run_id": run_id,
            "started_at": started_at.isoformat(),
            "finished_at": None,
            "status": "running",
            "stop_reason": None,
            "site": config.site,
            "competitors": config.competitors,
            "settings": {
                "language": config.language,
                "crawl": config.crawl.model_dump(mode="json"),
                "models": config.models.model_dump(mode="json"),
                "output": {"directory": str(config.directory), "save_model_io": config.save_model_io},
            },
        }
        run = cls(config, path, summary)
        run.save_run()
        run.save_data({})
        atomic_write(path / "attempts.jsonl", b"")
        if config.save_model_io:
            atomic_write(path / "model-io.jsonl", b"")
        return run

    def save_run(self, **fields: object) -> None:
        """Atomically update the specified run state fields."""
        with self._lock:
            summary = self._summary | fields
            atomic_write(self.path / "run.json", _json_bytes(summary, indent=2))
            self._summary = summary

    def save_data(self, data: object) -> None:
        """Replace the accumulated data snapshot with a JSON-compatible value."""
        with self._lock:
            atomic_write(self.path / "data.json", _json_bytes(data, indent=2))

    def finish(self, status: Literal["completed", "partial", "error"], reason: str) -> None:
        """Save the finish time and totals for unique attempts across the run and by role."""
        rows = list({row["call_id"]: row for row in self.attempts}.values())
        usage = _totals(rows)
        usage["by_role"] = {
            role: _totals([row for row in rows if row["role"] == role])
            for role in ("author", "critic")
        }
        self.save_run(
            status=status, stop_reason=reason, finished_at=datetime.now(UTC).isoformat(), usage=usage,
        )

    @property
    def attempts(self) -> list[dict]:
        """Return an independent snapshot of rows in the current attempt log."""
        with self._lock:
            return deepcopy(self._attempts)

    def has_call_budget(
        self, role: Role, competitor: str | None = None, *, phase: str | None = None,
        round_number: int | None = None,
    ) -> bool:
        """Check the remaining budget without reserving a submission."""
        with self._lock:
            return self._has_call_budget(role, competitor, phase, round_number)

    def _has_call_budget(
        self, role: Role, competitor: str | None, phase: str | None, round_number: int | None,
    ) -> bool:
        limits = self.config.models
        attempts = [row for row in self._attempts if row["role"] == role]
        if role == "critic":
            return len(attempts) < limits.critic_max_calls
        if phase == "revise":
            revision_round = 1 if round_number is None else round_number
            return type(revision_round) is int and 1 <= revision_round <= 3 and not any(
                row.get("phase") == "revise" and row["round_number"] == revision_round
                for row in attempts
            )
        comparisons = [row for row in attempts if row.get("phase") != "revise"]
        if len(comparisons) >= limits.author_max_calls:
            return False
        return competitor is None or sum(row.get("competitor") == competitor for row in comparisons) < 2

    def start_attempt(self, role: Role, details: dict, request: dict) -> int | None:
        """Record an unknown outcome if the phase budget permits a submission."""
        with self._lock:
            phase = details.get("phase")
            if role == "author" and phase == "revise" and details.get("round_number") is None:
                details = details | {"round_number": 1}
            if not self._has_call_budget(
                role, details.get("competitor"), phase, details.get("round_number"),
            ):
                return None
            call_id = len(self._attempts) + 1
            row = details | {
                "call_id": call_id,
                "role": role,
                "outcome": "unknown",
                "duration_sec": None,
                "error_code": None,
                "input_tokens": None,
                "output_tokens": None,
                "cost_usd": None,
            }
            previous_io = self._model_io.copy()
            if self.config.save_model_io:
                entry = {"call_id": call_id, "request": request, "response": None, "error_code": None}
                self._write_rows("model-io.jsonl", self._model_io, entry)
            # Prepare the exchange record first so its failure does not consume the role budget.
            try:
                self._write_rows("attempts.jsonl", self._attempts, row)
            except OSError:
                if self.config.save_model_io:
                    with suppress(OSError):
                        self._replace_rows("model-io.jsonl", self._model_io, previous_io)
                raise
            return call_id

    def save_response(self, call_id: int, response: object) -> None:
        """Save response content before the model library validates its format."""
        if self.config.save_model_io:
            with self._lock:
                row = self._model_io[call_id - 1] | {"response": response}
                self._write_rows("model-io.jsonl", self._model_io, row)

    def finish_attempt(
        self, call_id: int, *, duration: float, error_code: str | None, usage: dict
    ) -> None:
        """Atomically update the permitted submission row and save any response error."""
        with self._lock:
            row = self._attempts[call_id - 1] | usage | {
                "duration_sec": duration,
                "outcome": "error" if error_code else "ok",
                "error_code": error_code,
            }
            self._write_rows("attempts.jsonl", self._attempts, row)
            if self.config.save_model_io and error_code:
                entry = self._model_io[call_id - 1]
                if entry["response"] is None:
                    self._write_rows("model-io.jsonl", self._model_io, entry | {"error_code": error_code})

    def _write_rows(self, filename: str, rows: list[dict], row: dict) -> None:
        index = row["call_id"] - 1
        self._replace_rows(filename, rows, rows[:index] + [row] + rows[index + 1 :])

    def _replace_rows(self, filename: str, rows: list[dict], updated: list[dict]) -> None:
        atomic_write(self.path / filename, b"".join(map(_json_bytes, updated)))
        rows[:] = updated
