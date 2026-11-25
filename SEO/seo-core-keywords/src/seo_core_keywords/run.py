"""Build an initial keyword set in a dedicated run directory."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .core import core_bytes, validate_saved_core
from .crawler import SiteData, crawl
from .demand import DemandResult, collect_demand
from .model_phases import Extraction, ModelPhases, ModelSettings, ReviewResult
from .openrouter import ModelError
from .report import SiteSettings, render_profile, render_report
from .run_files import append_summary, atomic_write, json_bytes, sync_directory
from .wordstat import Wordstat, WordstatError


@dataclass(frozen=True)
class CrawlSettings:
    """Limit the page count, request count, and crawl rate."""

    max_pages: int = 300
    max_requests: int = 900
    delay_sec: float = 0.5
    timeout_sec: float = 45


@dataclass(frozen=True)
class WordstatSettings:
    """Configure the Yandex Cloud folder, request quota, and candidate limits."""

    folder_id: str
    quota_path: Path
    hourly_limit: int = 300
    run_limit: int = 300
    retry_reserve: int = 15
    retries: int = 3
    rps: float = 30
    timeout: float = 90
    num_phrases: int = 150
    candidate_limit: int = 300


@dataclass(frozen=True)
class RunConfig:
    """Settings for a single run with paths already resolved."""

    site: SiteSettings
    models: ModelSettings
    wordstat: WordstatSettings
    query_language: str = "ru"
    crawl: CrawlSettings = field(default_factory=CrawlSettings)
    directory: Path = Path("runs")
    journal: Path = Path("runs.jsonl")


@dataclass
class _Collection:
    """Keep the data collected so far if a later phase fails."""

    site_data: SiteData | None = None
    extraction: Extraction | None = None
    demand: DemandResult | None = None
    review: ReviewResult | None = None
    attempts: int = 0
    phase: str = "crawl"

    async def collect(
        self,
        config: RunConfig,
        directory: Path,
        router_key: str,
        wordstat_key: str,
    ) -> tuple[str, str | None]:
        """Collect measurements and return the status of the final selection."""
        settings = config.site
        self.site_data = crawl(
            settings.url,
            section=settings.section,
            priorities=settings.priorities,
            **asdict(config.crawl),
        )
        if not self.site_data.target_pages:
            return "error", "no_readable_pages"
        self.phase = "hypotheses"
        phases = ModelPhases(
            config.models,
            api_key=router_key,
            attempts_path=directory / "attempts.jsonl",
            site=settings.url,
            region=settings.region,
            priorities=settings.priorities,
            stop_topics=settings.stop_topics,
            language=settings.language,
            query_language=config.query_language,
        )
        self.extraction = await phases.extract(self.site_data.target_pages)
        hypotheses = {
            page.url: [h.query for h in page.hypotheses]
            for page in self.extraction.facts
        }
        if not any(hypotheses.values()):
            if self.extraction.skipped:
                return "error", "incomplete_hypotheses"
            return "empty", "no_hypotheses"

        self.phase = "wordstat"
        ws = config.wordstat
        ws.quota_path.parent.mkdir(parents=True, exist_ok=True)
        with Wordstat(
            wordstat_key,
            ws.folder_id,
            ws.quota_path,
            hourly_limit=ws.hourly_limit,
            run_limit=ws.run_limit,
            retry_reserve=ws.retry_reserve,
            retries=ws.retries,
            rps=ws.rps,
            timeout=ws.timeout,
        ) as client:
            try:
                self.demand = collect_demand(
                    hypotheses,
                    client,
                    region=settings.region,
                    min_demand=settings.min_demand,
                    num_phrases=ws.num_phrases,
                    candidate_limit=ws.candidate_limit,
                )
            finally:
                self.attempts = client.used

        if not self.demand.candidates:
            if any(
                c.reason in {"error", "quota_skipped", "no_value"}
                for c in self.demand.checks
            ):
                return "error", "no_eligible_measurements"
            return "empty", None

        self.phase = "selection"
        self.review = await phases.select_and_review(
            self.demand.candidates, self.extraction.facts
        )
        if self.review.approved and self.review.entries:
            return "ready", None
        if self.review.reason == "empty_selection":
            return "empty", None
        return "draft", None


def _run_pipeline(
    config: RunConfig, directory: Path, router_key: str, wordstat_key: str
) -> dict:
    state = _Collection()
    try:
        status, diagnostic = asyncio.run(
            state.collect(config, directory, router_key, wordstat_key)
        )
    except Exception as exc:  # noqa: BLE001
        # A third-party exception message can contain a key or the request body.
        diagnostic = (
            exc.code
            if isinstance(exc, (ModelError, WordstatError))
            else f"{state.phase}: {type(exc).__name__}"
        )
        status = "draft" if state.demand and state.demand.candidates else "error"

    settings = config.site
    extraction, review = state.extraction, state.review
    profile = render_profile(settings, extraction.facts if extraction else ())
    report = render_report(
        settings,
        status=status,
        site_data=state.site_data,
        extraction=extraction,
        demand=state.demand,
        review=review,
        wordstat_attempts=state.attempts,
        diagnostic=diagnostic,
    )
    entries = review.entries if review else ()
    if status in ("ready", "draft"):
        name = "core.json" if status == "ready" else "core.draft.json"
        atomic_write(directory / name, core_bytes(entries))
    atomic_write(directory / "site-profile.md", profile.encode("utf-8"))
    if status == "ready":
        validate_saved_core(
            (directory / "site-profile.md").read_text(encoding="utf-8"),
            (directory / "core.json").read_bytes(),
            entries,
        )
    atomic_write(directory / "report.md", report.encode("utf-8"))
    return {
        "status": status,
        "reason": diagnostic or (review.reason if review else None),
        "wordstat_attempts": state.attempts,
        "accepted_queries": len(entries),
        "clusters": len({entry.cluster_id for entry in entries}),
    }


def run(config: RunConfig, *, router_key: str, wordstat_key: str) -> Path:
    """Create a run directory and mark the result ready after saving and validating it.

    Return the directory for drafts, empty results, and recorded failures as well.
    Errors writing the final status or the shared run journal propagate to the caller.
    """
    config.directory.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)
    run_id = f"{started:%Y%m%dT%H%M%SZ}-{uuid4().hex}"
    directory = config.directory / run_id
    directory.mkdir()
    sync_directory(config.directory)
    summary = {"run_id": run_id, "started_at": started.isoformat(), "status": "running"}
    atomic_write(directory / "run.json", json_bytes(summary))
    try:
        atomic_write(directory / "attempts.jsonl", b"")
        result = _run_pipeline(config, directory, router_key, wordstat_key)
    except (OSError, ValueError) as exc:
        result = {"status": "error", "reason": f"save_failed: {type(exc).__name__}"}
    summary.update(result, finished_at=datetime.now(timezone.utc).isoformat())
    atomic_write(directory / "run.json", json_bytes(summary))
    append_summary(config.journal, summary)
    return directory
