"""Collect site data, save the report, and review each saved version."""

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .collection import CollectionError, collect
from .config import Config, ConfigError, load_config, load_keys
from .metrics import prepare_snapshot
from .openrouter import Critique, ModelError, review_report

_MESSAGES = {
    "interrupted": ("Run interrupted.", "Прогон прерван."),
    "deadline": ("Run time limit reached.", "Истекло время прогона."),
    "missing_credentials": (
        "Set YANDEX_WEBMASTER_TOKEN and OPENROUTER_API_KEY in the .env next to the configuration file.",
        "Заполните YANDEX_WEBMASTER_TOKEN и OPENROUTER_API_KEY в .env рядом с конфигом.",
    ),
    "review_findings": (
        "The reviewer requested changes to the saved report.",
        "У рецензента остались замечания к сохранённому отчёту.",
    ),
    "skipped_blocks": (
        "Some Webmaster data was unavailable.",
        "Часть данных Вебмастера недоступна.",
    ),
    "network": ("Could not reach OpenRouter.", "Не удалось связаться с OpenRouter."),
    "service_error": ("OpenRouter returned an error.", "OpenRouter вернул ошибку."),
    "invalid_output": (
        "The model returned an invalid response.",
        "Ответ модели имеет неверный формат.",
    ),
    "length": ("The model reached its output limit.", "Модель исчерпала лимит ответа."),
    "incomplete": (
        "The model response was incomplete.",
        "Модель вернула неполный ответ.",
    ),
    "client_error": (
        "The model request failed.",
        "Не удалось выполнить запрос к модели.",
    ),
    "journal_write_failed": (
        "Could not write the run journal.",
        "Не удалось записать сводный журнал.",
    ),
}


def _message(reason: str, language: str) -> str:
    messages = _MESSAGES.get(reason)
    if messages:
        return messages[1] if language == "ru" else messages[0]
    if reason.startswith("http_"):
        status = reason.removeprefix("http_")
        return (
            f"OpenRouter вернул HTTP {status}"
            if language == "ru"
            else f"OpenRouter returned HTTP {status}"
        )
    for prefix, en, ru in (
        ("file_error: ", "File error", "Ошибка работы с файлом"),
        ("run_error: ", "Run failed", "Сбой прогона"),
    ):
        if reason.startswith(prefix):
            return f"{ru if language == 'ru' else en}: {reason.removeprefix(prefix)}"
    return reason


def _append(path: Path, record: dict) -> None:
    line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
    with path.open("ab") as stream:
        stream.write(line.encode("utf-8"))


def _save(path: Path, text: str) -> None:
    # Readers see a new draft or revision only after the entire file has been written.
    try:
        with TemporaryDirectory(dir=path.parent, ignore_cleanup_errors=True) as staging:
            staged = Path(staging) / path.name
            staged.write_text(text, encoding="utf-8")
            os.replace(staged, path)
    except OSError as exc:
        raise OSError(exc.errno, exc.strerror or str(exc), path) from exc


class _Run:
    """Track the latest saved report and usage across the entire run."""

    def __init__(self, config: Config, today: date):
        run_id = f"{today.isoformat()}-{uuid4().hex}"
        self.directory = config.output.directory / run_id
        self.cost = Decimal(0)
        self.summary = {
            "run_id": run_id,
            "site": config.site,
            "period": {
                name: {
                    "first": (today - timedelta(days=length - 1)).isoformat(),
                    "last": today.isoformat(),
                }
                for name, length in (
                    ("indexing", config.window.indexing_days),
                    ("queries", config.window.queries_days),
                )
            },
            "skipped_blocks": {},
            "findings_by_severity": None,
            "report_path": None,
            "reviews": 0,
            "review_status": "unreviewed",
            "review_findings": None,
            "attempts": 0,
            "known_cost_usd": 0,
            "incomplete_attempts": 0,
        }

    def save_data(self, snapshot: dict) -> None:
        """Save the full snapshot and summarize skipped blocks and finding counts."""
        blocks = snapshot["blocks"]
        self.summary["skipped_blocks"] = {
            name: block["reason"] for name, block in blocks.items() if block["skipped"]
        }
        counts = Counter(
            dict.fromkeys(
                ("FATAL", "CRITICAL", "POSSIBLE_PROBLEM", "RECOMMENDATION"), 0
            )
        )
        counts.update(item["severity"] for item in blocks["diagnostics"]["items"])
        self.summary["findings_by_severity"] = dict(counts)
        data = json.dumps(snapshot, ensure_ascii=False, allow_nan=False, indent=2)
        _save(self.directory / "data.json", data + "\n")

    def record_attempt(self, attempt: dict) -> None:
        """Add the reported cost even when token counts are missing."""
        self.summary["attempts"] += 1
        cost = attempt["cost_usd"]
        if cost is not None:
            self.cost += Decimal(str(cost))
            self.summary["known_cost_usd"] = float(self.cost)
        if None in (attempt["input_tokens"], attempt["output_tokens"], cost):
            self.summary["incomplete_attempts"] += 1
        _append(self.directory / "attempts.jsonl", attempt)

    def save_report(self, report: str) -> None:
        """Reset the review status only after successfully replacing the report."""
        path = self.directory / "report.md"
        _save(path, report)
        self.summary.update(
            report_path=str(path), review_status="unreviewed", review_findings=None
        )

    def record_review(self, critique: Critique) -> None:
        """Associate the completed review with the currently saved report."""
        self.summary["reviews"] += 1
        self.summary.update(
            review_status="changes_requested" if critique.findings else "accepted",
            review_findings=len(critique.findings),
        )


async def _execute(config: Config, config_path: Path, today: date, run: _Run) -> None:
    deadline = time.monotonic() + config.run_timeout
    run.directory.mkdir(parents=True)
    (run.directory / "attempts.jsonl").touch(exist_ok=False)
    try:
        token, api_key = load_keys(config_path)
    except (OSError, ValueError) as exc:
        raise ValueError("missing_credentials") from exc
    collected = await collect(
        config.site,
        token,
        today=today,
        indexing_days=config.window.indexing_days,
        queries_days=config.window.queries_days,
        skip=config.diagnostics.skip,
        language=config.language,
        timeout=config.webmaster.timeout,
        retries=config.webmaster.retries,
        deadline=deadline,
    )
    snapshot = prepare_snapshot(
        collected,
        top_by_impressions=config.queries.top_by_impressions,
        outliers=config.queries.outliers,
    )
    run.save_data(snapshot)
    await review_report(
        snapshot,
        language=config.language,
        models=config.models,
        max_iterations=config.review.max_iterations,
        api_key=api_key,
        deadline=deadline,
        on_attempt=run.record_attempt,
        on_report=run.save_report,
        on_review=run.record_review,
    )


def main(argv: list[str] | None = None) -> int:
    """Print the path to any saved report and return zero only on full success."""
    parser = argparse.ArgumentParser(description="SEO Webmaster")
    parser.add_argument("--config", required=True, type=Path)
    path = parser.parse_args(argv).config
    language = "en"
    try:
        path = path.resolve()
        config = load_config(path)
        language = config.language
        today = date.today()  # noqa: DTZ011 — both windows end on the local run date.
        run = _Run(config, today)
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError, OverflowError):
        print(
            "Ошибка конфигурации" if language == "ru" else "Invalid configuration",
            file=sys.stderr,
        )
        return 1

    summary = run.summary
    reason = None
    try:
        asyncio.run(_execute(config, path, today, run))
    except (KeyboardInterrupt, asyncio.CancelledError):
        status, reason = "aborted", "interrupted"
    except Exception as exc:  # noqa: BLE001 — record a summary even on unexpected failure.
        status = "partial" if summary["report_path"] else "error"
        if isinstance(exc, TimeoutError):
            reason = "deadline"
        elif isinstance(exc, OSError):
            reason = f"file_error: {exc}"
        elif isinstance(exc, CollectionError):
            reason = exc.message(language)
        elif isinstance(exc, (ModelError, ValueError)):
            reason = str(exc)
        else:
            reason = f"run_error: {type(exc).__name__}"
    else:
        if summary["review_status"] == "changes_requested":
            status, reason = "partial", "review_findings"
        elif summary["skipped_blocks"]:
            status, reason = "partial", "skipped_blocks"
        else:
            status = "ok"
    summary.update(status=status, reason=reason)
    try:
        config.output.journal.parent.mkdir(parents=True, exist_ok=True)
        _append(config.output.journal, summary)
    except OSError:
        if status == "ok":
            status = "partial"
        print(_message("journal_write_failed", language), file=sys.stderr)
    label = "Итог" if config.language == "ru" else "Result"
    print(f"{label}: {status}")
    if reason:
        print(_message(reason, language), file=sys.stderr)
    if summary["report_path"]:
        print(summary["report_path"])
    return 0 if status == "ok" else 1
