"""Run each phase and record whether the keyword core was updated."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import stat
from contextlib import ExitStack, suppress
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import yaml
from pydantic_core import to_jsonable_python

from .changes import apply_changes
from .config import Config, read_keys
from .core import parse_inputs
from .demand import collect_demand
from .model_phases import (
    ModelRequest,
    Prompts,
    SelectionContext,
    hypothesis_request,
    report_request,
    review_decisions,
    selection_request,
)
from .model_schemas import Critique, Decisions
from .openrouter import ModelError
from .report import prepare_report
from .run_files import (
    CoreFile,
    RunFailure,
    append_summary,
    atomic_write,
    core_lock,
    digest,
    json_bytes,
    stage_file,
    sync_directory,
)
from .wordstat import Wordstat


def write_report(path: Path, report: str) -> None:
    """Write the complete report before its contents are verified."""
    atomic_write(path, report.encode())


def replace_core(staged: Path, target: Path) -> None:
    """Replace the keyword core with the staged file in a single rename."""
    os.replace(staged, target)


def _usage(path: Path) -> dict:
    attempts = 0
    incomplete = 0
    input_tokens = output_tokens = 0
    cost = Decimal(0)
    for line in path.read_bytes().splitlines():
        try:
            attempt = json.loads(line, parse_float=Decimal)
        except ValueError:
            # An interruption may have left the final attempt only partially written.
            attempts += 1
            incomplete += 1
            continue
        attempts += 1
        incoming = attempt["input_tokens"]
        outgoing = attempt["output_tokens"]
        price = attempt["cost_usd"]
        if incoming is None or outgoing is None or price is None:
            incomplete += 1
        input_tokens += incoming or 0
        output_tokens += outgoing or 0
        cost += price or 0
    return {
        "attempts": attempts,
        "incomplete_attempts": incomplete,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": float(cost),
    }


class Run:
    """Keep the checkpoints and outcome for a single run in its own directory."""

    def __init__(self, config: Config) -> None:
        started = datetime.now(UTC)
        self.config = config
        self.run_id = f"{started:%Y%m%dT%H%M%SZ}-{uuid4().hex}"
        self.directory = config.output.directory / self.run_id
        self.report_path = self.directory / "report.md"
        self.attempts_path = self.directory / "attempts.jsonl"
        self.state_path = self.directory / "run.json"
        self.wordstat: Wordstat | None = None
        self.original: CoreFile | None = None
        self.staged: Path | None = None
        self.replaced = False
        self.summary = {
            "run_id": self.run_id,
            "site": config.site.name,
            "language": config.language,
            "started_at": started.isoformat(),
            "status": "running",
            "phase": "setup",
            "reason": None,
            "report_written": False,
            "core_applied": None,
        }
        self.application = {
            "state": "not_applied",
            "core_path": str(config.site.core),
        }
        self.phases: list[str] = []
        self.details: dict = {"reviews": [], "revisions": []}

    def save(self) -> None:
        """Write a full checkpoint, keeping the previous one if the write fails."""
        if self.wordstat is not None:
            self.summary["wordstat"] = {
                "get_top": self.wordstat.used,
                "regions_tree": self.wordstat.region_attempts,
            }
        else:
            self.summary["wordstat"] = {"get_top": 0, "regions_tree": 0}
        atomic_write(
            self.state_path,
            json_bytes(
                {
                    **self.summary,
                    "application": self.application,
                    "completed_phases": self.phases,
                    **self.details,
                }
            ),
        )

    def next(self, phase: str) -> None:
        """Track the current phase for diagnostics if the run is interrupted."""
        self.summary["phase"] = phase

    def complete(self, **details: object) -> None:
        """Save the completed phase before the next one starts."""
        self.phases.append(self.summary["phase"])
        self.details.update(to_jsonable_python(details))
        self.save()

    def store_report(self, report: str) -> None:
        """Save the expected checksum, then verify the entire report on disk."""
        expected = digest(report.encode())
        self.details["report_sha256"] = expected
        self.save()
        try:
            write_report(self.report_path, report)
            if digest(self.report_path.read_bytes()) != expected:
                raise RunFailure("report_incomplete")
        except OSError:
            raise RunFailure("report_write_failed") from None
        self.summary["report_written"] = True
        self.complete()

    def apply(self, new_core: bytes) -> None:
        """Record both file identities and recheck the original before replacing it."""
        target = self.config.site.core
        original = self.original
        assert original is not None
        try:
            self.staged = stage_file(
                target, new_core, stat.S_IMODE(original.stat.st_mode) & 0o777
            )
            sync_directory(target.parent)
            prepared = CoreFile.read(self.staged)
        except OSError:
            raise RunFailure("core_prepare_failed") from None
        self.application.update(
            state="prepared",
            before=original.identity(),
            candidate=prepared.identity(),
            temporary_path=str(self.staged),
        )
        self.save()
        try:
            current = CoreFile.read(target)
        except (OSError, RunFailure):
            raise RunFailure("core_changed") from None
        if not current.matches(original):
            raise RunFailure("core_changed")
        try:
            replace_core(self.staged, target)
        except OSError:
            raise RunFailure("core_replace_failed") from None
        self.replaced = True
        try:
            sync_directory(target.parent)
        except OSError:
            raise RunFailure("core_sync_failed") from None
        self.application["state"] = "applied"
        self.summary["core_applied"] = True
        self.complete()

    def finish(self, status: str, reason: str | None) -> None:
        """Record whether the core was replaced even if the summary journal fails."""
        actual = None
        if self.original is not None:
            try:
                actual = CoreFile.read(self.config.site.core).identity()
            except (OSError, RunFailure):
                pass
            self.application["observed"] = actual
        candidate = self.application.get("candidate")
        # A signal can arrive after the rename but before replace returns.
        applied = self.replaced or (
            actual is not None
            and candidate is not None
            and (actual["device"], actual["inode"])
            == (candidate["device"], candidate["inode"])
        )
        self.application["state"] = "applied" if applied else "not_applied"
        if not self.summary["report_written"] and "report_sha256" in self.details:
            with suppress(OSError):
                self.summary["report_written"] = (
                    digest(self.report_path.read_bytes())
                    == self.details["report_sha256"]
                )
        if status == "error" and self.summary["report_written"]:
            status = "partial"
        self.summary.update(
            status=status,
            reason=reason,
            core_applied=applied,
            finished_at=datetime.now(UTC).isoformat(),
        )
        if applied and "application" not in self.phases:
            self.phases.append("application")
            with suppress(OSError):
                sync_directory(self.config.site.core.parent)
        if self.summary["report_written"] and "report" not in self.phases:
            self.phases.append("report")
        try:
            self.summary["openrouter"] = _usage(self.attempts_path)
        except (OSError, ValueError):
            self.summary["openrouter"] = None
            self._persistence_failure("attempts_read_failed")
        try:
            self.save()
        except OSError:
            self._persistence_failure("run_state_write_failed")
        else:
            if self.staged is not None:
                with suppress(OSError):
                    self.staged.unlink(missing_ok=True)
        try:
            append_summary(self.config.output.journal, self.summary)
        except OSError:
            self.summary["journal_error"] = "journal_write_failed"
            self._persistence_failure("journal_write_failed")
            with suppress(OSError):
                self.save()

    def _persistence_failure(self, code: str) -> None:
        self.summary[code] = True
        if self.summary["status"] == "ok":
            self.summary["status"] = "partial"
        if self.summary["reason"] is None:
            self.summary["reason"] = code


def _execute(
    run: Run, resources: ExitStack, openrouter_key: str, yandex_key: str
) -> tuple[str, str | None]:
    config = run.config
    core = config.site.core
    run.next("inputs")
    resources.enter_context(core_lock(core))
    run.original = CoreFile.read(core)
    run.application["before"] = run.original.identity()
    profile = config.site.profile.read_text(encoding="utf-8")
    snapshot = parse_inputs(profile, run.original.data)
    run.complete()

    run.next("resources")
    prompts = Prompts.load()
    settings = config.demand_settings()
    today = datetime.now(UTC).date()
    run.complete()

    async def ask(request: ModelRequest):
        run.next(request.phase)
        role = getattr(config.models, request.role)
        return await request.run(
            model=role.model,
            api_key=openrouter_key,
            structured_output=role.structured_output,
            attempts_path=run.attempts_path,
            model_retries=config.models.model_retries,
            timeout=config.models.timeout,
            max_output_tokens=config.models.max_output_tokens,
        )

    def call(request: ModelRequest):
        return asyncio.run(ask(request))

    request = hypothesis_request(
        prompts,
        snapshot,
        language=config.language,
        query_language=config.query_language,
        limit=config.selection.hypothesis_limit,
        recent_excluded_limit=config.selection.recent_excluded_limit,
    )
    hypotheses = call(request)
    run.complete(hypotheses=hypotheses)

    run.next("demand")
    wordstat = config.wordstat
    wordstat.quota_path.parent.mkdir(parents=True, exist_ok=True)
    run.wordstat = resources.enter_context(
        Wordstat(
            yandex_key,
            wordstat.folder_id,
            wordstat.quota_path,
            hourly_limit=wordstat.hourly_limit,
            run_limit=wordstat.run_limit,
            retry_reserve=wordstat.retry_reserve,
            retries=wordstat.retries,
            rps=wordstat.rps,
            timeout=wordstat.timeout,
        )
    )
    demand = collect_demand(snapshot, hypotheses, run.wordstat, settings, today)
    run.complete(demand=demand)
    checks = (*demand.seeds, *demand.hypotheses)
    failed_measurements = any(check.outcome == "error" for check in checks)
    review_failure = None
    reason = None
    block = None
    decisions = Decisions(candidates=[], seeds=[], clusters=[])
    critique = None

    if demand.quota_exhausted:
        reason = next(
            check.error_code for check in checks if check.outcome == "quota_exhausted"
        )
        block = "quota_block"
    elif not any(check.measurement is not None for check in checks):
        reason = "wordstat_no_measurements"
        block = "measurement_block"
    else:
        context = SelectionContext(
            snapshot, demand, settings, config.language, config.query_language
        )
        decisions = call(selection_request(prompts, context))
        run.complete(decisions=decisions)

        def checkpoint(phase: str, answer: Critique | Decisions) -> None:
            nonlocal decisions, critique
            if isinstance(answer, Critique):
                critique = answer
                run.details["reviews"].append(answer.model_dump(mode="json"))
            else:
                decisions = answer
                critique = None
                run.details["revisions"].append(answer.model_dump(mode="json"))
            run.complete(decisions=decisions)

        try:
            reviewed = asyncio.run(
                review_decisions(
                    prompts,
                    context,
                    decisions,
                    review_limit=config.selection.review_limit,
                    review=ask,
                    revise=ask,
                    checkpoint=checkpoint,
                )
            )
        except ModelError as error:
            review_failure = {"phase": run.summary["phase"], "reason": error.code}
            reason = error.code
            block = "review_block"
        else:
            if not reviewed.approved:
                reason = "review_limit"
                block = "review_block"

    run.next("calculation")
    changes = apply_changes(snapshot, demand, decisions, settings, today)
    draft = prepare_report(
        site=config.site.name,
        today=today,
        snapshot=snapshot,
        demand=demand,
        changes=changes,
        decisions=decisions,
        critique=critique,
        language=config.language,
        settings=settings,
        application_block=block,
    )
    run.complete(
        calculation=draft.model_data,
        application_block=reason,
        review_failure=review_failure,
    )

    explanation = call(report_request(prompts, draft))
    run.store_report(draft.render(explanation))
    if block is not None:
        if block == "review_block":
            run.next(review_failure["phase"] if review_failure else "review")
        else:
            run.next("demand")
        return "partial", reason

    run.next("application")
    new_core = json_bytes(
        [entry.model_dump(mode="json", exclude_unset=True) for entry in changes.entries]
    )
    run.apply(new_core)
    return ("partial", "wordstat_errors") if failed_measurements else ("ok", None)


def _run(config: Config, keys: tuple[str, str]) -> Run:
    run = Run(config)
    run.directory.mkdir(mode=0o700, parents=True)
    run.attempts_path.touch(mode=0o600)
    handling_stop = False
    finalizing = False
    handlers = {}

    def stop(signum, frame):
        nonlocal handling_stop
        if not handling_stop and not finalizing:
            handling_stop = True
            raise KeyboardInterrupt

    with ExitStack() as resources:
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers[signum] = signal.signal(signum, stop)
        status, reason = "error", "execution_failed"
        try:
            run.save()
            status, reason = _execute(run, resources, *keys)
        except (KeyboardInterrupt, asyncio.CancelledError):
            status, reason = "aborted", "interrupted"
        except (OSError, ValueError, RunFailure, ModelError) as error:
            status = "partial" if run.summary["report_written"] else "error"
            reason = {
                "inputs": "invalid_inputs",
                "resources": "resources_unreadable",
            }.get(run.summary["phase"], "execution_failed")
            if isinstance(error, (RunFailure, ModelError)):
                reason = error.code
        except Exception:  # noqa: BLE001 — client exceptions may contain API keys.
            status = "partial" if run.summary["report_written"] else "error"
        finally:
            finalizing = True
            try:
                run.finish(status, reason)
            finally:
                for signum, handler in handlers.items():
                    signal.signal(signum, handler)
    return run


def main(argv: list[str] | None = None) -> int:
    """Run one configuration and print the status, paths and safe reason code."""
    parser = argparse.ArgumentParser(description="SEO Keyword Manager")
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    error = "invalid_configuration"
    try:
        config_path = args.config.resolve()
        config = Config.read(config_path)
        error = "credentials_unavailable"
        keys = read_keys(config_path.parent / ".env")
        error = "run_files_unavailable"
        run = _run(config, keys)
    except (OSError, ValueError, yaml.YAMLError, RuntimeError):
        print(f"error ({error})")
        return 1
    except KeyboardInterrupt:
        print("aborted (interrupted)")
        return 130

    summary = run.summary
    status = summary["status"]
    reason = f" ({summary['reason']})" if summary["reason"] else ""
    if config.language == "ru":
        application = (
            "ядро применено" if summary["core_applied"] else "ядро не применено"
        )
        report = f"Отчёт {run.report_path}"
        materials = f"Материалы {run.directory}"
    else:
        application = "core applied" if summary["core_applied"] else "core not applied"
        report = f"Report {run.report_path}"
        materials = f"Run files {run.directory}"
    print(f"{status}{reason}. {application}")
    if summary["report_written"]:
        print(report)
    print(materials)
    return {"ok": 0, "partial": 2, "error": 1, "aborted": 130}[status]
