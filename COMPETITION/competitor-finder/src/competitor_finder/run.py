"""Run a regional search and write the domain list, profile, report, and run summary."""

import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .config import RunConfig
from .crawler import Fetcher, Page, crawl
from .model_phases import ModelPhases
from .model_schemas import Finalist, Profile
from .openrouter import ModelError
from .report import render_profile, render_report
from .run_files import append_summary, atomic_write, json_bytes
from .serp import Serp


def _read_limits(pages: list[Page], description: str, limitations: list[str]) -> None:
    skipped = Counter(page.reason for page in pages if page.reason is not None)
    if skipped:
        counts = ", ".join(f"{reason} — {count}" for reason, count in skipped.items())
        limitations.append(f"{description}. Пропуски при чтении страниц: {counts}.")


async def _find(
    profile: Profile,
    phases: ModelPhases,
    search: Serp,
    fetcher: Fetcher,
    limitations: list[str],
) -> tuple[list[Finalist], str | None]:
    queries = await phases.queries(profile)
    batch = await search.search(queries)
    if batch.errors:
        errors = ", ".join(
            f"«{query}» — {reason}" for query, reason in batch.errors.items()
        )
        if not batch.results:
            return [], f"Региональный поиск завершился с ошибкой: {errors}."
        limitations.append(f"Региональный поиск выполнен частично: {errors}.")
    if not batch.results:
        limitations.append(
            "По завершённым запросам в выдаче нет кандидатов после исключения собственного сайта и заданных доменов."
        )
        return [], None

    selected = await phases.select(profile, batch.results)
    pages = {
        doc.domain: [fetcher.read_page(doc.url, candidate=doc.domain)]
        for doc in selected
    }
    limitations.append(
        f"В региональной выдаче найдено уникальных доменов: {len(batch.results)}. "
        f"Автор выбрал для чтения: {len(selected)}."
    )
    if not selected:
        limitations.append(
            "Автор не нашёл среди результатов предложений по задаче посетителя."
        )
        return [], None

    try:
        if not any(not items[0].reason for items in pages.values()):
            return [], "Не удалось прочитать ни одной выбранной страницы кандидатов."
        proposed = await phases.rank(profile, pages, fetcher)
        confirmed, reason = await phases.review(profile, proposed, pages, fetcher)
    finally:
        _read_limits(
            [page for items in pages.values() for page in items],
            "Сайты кандидатов",
            limitations,
        )
    if len(confirmed) < phases.config.top_n and not reason:
        limitations.append(
            f"По прочитанным страницам ситуацию выбора в регионе удалось подтвердить "
            f"для {len(confirmed)} из {fetcher.candidate_sites} обследованных кандидатов."
        )
    return confirmed, reason


def _usage(attempts_path: Path) -> dict:
    with attempts_path.open(encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    costs = [row["cost_usd"] for row in rows if row["cost_usd"] is not None]
    known = math.fsum(costs)
    return {
        "author_calls": sum(row["role"] == "author" for row in rows),
        "critic_calls": sum(row["role"] == "critic" for row in rows),
        "profile_critic_calls": sum(row["phase"] == "profile_review" for row in rows),
        "known_cost_usd": known,
        "cost_usd": known if len(costs) == len(rows) else None,
    }


async def run(
    config: RunConfig,
    router_key: str,
    search_key: str,
    *,
    model_transport=None,
    search_transport=None,
    crawl_transport=None,
) -> Path:
    """Run the search and write the completed result or a draft with a reason."""
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex
    folder = config.directory / run_id
    folder.mkdir(parents=True, mode=0o700)
    attempts = folder / "attempts.jsonl"
    atomic_write(attempts, b"")
    phases = ModelPhases(config, router_key, attempts, transport=model_transport)
    profile = None
    confirmed = []
    limitations = []
    reason = None
    with Fetcher(config, transport=crawl_transport) as fetcher:
        async with Serp(
            config, api_key=search_key, depth=250, transport=search_transport
        ) as search:
            source_pages = crawl(fetcher)
            _read_limits(source_pages, "Исходный сайт", limitations)
            try:
                profile = await phases.profile(source_pages)
                if profile.purpose is None:
                    reason = "Не удалось установить назначение исходного сайта. " + (
                        profile.reason or ""
                    )
                else:
                    confirmed, reason = await _find(
                        profile, phases, search, fetcher, limitations
                    )
            except ModelError as error:
                reason = f"Обработка моделью прервана ({error.code})."
            except ValueError as error:
                if error.args != ("invalid_search_query",):
                    raise
                reason = "Поиск прерван: недопустимая поисковая фраза."

    if reason and reason not in limitations:
        limitations.append(reason)
    summary = {
        "run_id": run_id,
        "site": config.site.url,
        "region": config.site.region,
        "status": "draft" if reason else "completed",
        "reason": reason,
        "requested": config.top_n,
        "attempted": fetcher.candidate_sites,
        "confirmed": len(confirmed),
        "search_calls": search.requests_sent,
        "crawl_requests": fetcher.requests_sent,
        **_usage(attempts),
    }
    report = render_report(
        config,
        profile,
        confirmed,
        fetcher.candidate_sites,
        draft=bool(reason),
        limitations=limitations,
    )
    atomic_write(folder / "report.md", report.encode("utf-8"))
    atomic_write(
        folder / "competitors.json", json_bytes([row.domain for row in confirmed])
    )
    atomic_write(
        folder / "site-profile.md",
        render_profile(config, profile, source_pages).encode("utf-8"),
    )
    atomic_write(folder / "run.json", json_bytes(summary))
    append_summary(config.journal, summary)
    return folder
