"""Connect crawling, map building, and review with saving the report and results."""

from .crawler import crawl_site
from .model_phases import ModelPhases
from .model_schemas import AnalysisData
from .report import comparison_reasons, localized_reason, render_report
from .run_files import RunFiles, atomic_write


def _partial_reasons(data: AnalysisData, language: str = "ru") -> list[str]:
    reasons = comparison_reasons(data, language)
    for advice in data.recommendations:
        if not advice.is_final:
            detail = localized_reason(advice.skip_reason or advice.status, language)
            reasons.append(
                f"Recommendation review No. {advice.number}, version {advice.version} — {detail}"
                if language == "en" else f"Рецензия совета № {advice.number}, версия {advice.version} — {detail}"
            )
    for advice in data.withdrawn_recommendations:
        if advice.skip_reason:
            detail = localized_reason(advice.skip_reason, language)
            reasons.append(
                f"Withdrawal of recommendation No. {advice.number} — {detail}"
                if language == "en" else f"Снятие совета № {advice.number} — {detail}"
            )
    return reasons


async def execute(run: RunFiles, api_key: str) -> str:
    """Save each site’s results and finish the run after writing the report."""
    config = run.config
    crawls = []
    counters = {}
    try:
        for site in (config.site, *config.competitors):
            crawl = crawl_site(site, config.crawl)
            crawls.append(crawl)
            counters[site] = crawl.model_dump(include={"pages_read", "requests_sent", "stop_reason"})
            run.save_data(AnalysisData(crawls=crawls, maps={}).model_dump(mode="json"))
            run.save_run(sites=counters)

        phases = ModelPhases(run, api_key)
        data = await phases.analyze(crawls)
        await phases.review(data)
        reasons = _partial_reasons(data, config.language)
        report = render_report(config, data)
        atomic_write(run.path / "report.md", report.encode("utf-8"))
    except (OSError, ValueError) as error:
        run.finish("error", str(error))
        raise

    if reasons:
        run.finish("partial", ". ".join(reasons))
        return "partial"
    run.finish(
        "completed",
        "Crawl, comparison and recommendation review completed" if config.language == "en"
        else "Обход, сравнение и проверка рекомендаций завершены",
    )
    return "completed"
