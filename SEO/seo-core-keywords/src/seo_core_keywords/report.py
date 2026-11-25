"""Build the site profile and report from page evidence, measurements, and selection decisions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from string import Template
from urllib.parse import urljoin

from .core import phrase_key
from .crawler import SiteData
from .demand import DemandResult
from .model_phases import Extraction, ReviewResult
from .model_schemas import PageFacts

_TEMPLATE = Path(__file__).resolve().parents[2] / "prompts" / "report-template.md"

_REASONS = {
    "zero": ("Ноль показов", "Zero impressions"),
    "no_value": ("В ответе нет числа", "No numeric measurement"),
    "below_minimum": ("Ниже минимального спроса", "Below the demand threshold"),
    "error": ("Ошибка замера", "Measurement failed"),
    "quota_skipped": ("Пропущено по квоте", "Skipped due to quota"),
    "candidate_limit": ("Предел числа кандидатов", "Candidate limit"),
    "invalid_phrase": ("Непригодная формулировка", "Invalid query"),
    "max_pages": ("Предел числа страниц", "Page limit"),
    "robots_unavailable": (
        "Не удалось проверить robots.txt",
        "Could not check robots.txt",
    ),
    "robots": ("Запрет в robots.txt", "Disallowed by robots.txt"),
    "outside_scope": ("Переход за границы обхода", "Redirect outside the crawl scope"),
    "max_requests": ("Предел HTTP-обращений", "HTTP request limit"),
    "no_readable_pages": (
        "При обходе не найдено страниц с доступным основным текстом.",
        "No pages with readable main content were found.",
    ),
    "incomplete_hypotheses": (
        "Разбор страниц завершился до получения исходных фраз.",
        "Page analysis stopped before producing seed queries.",
    ),
    "no_hypotheses": (
        "Автор не нашёл исходных фраз в тексте страниц.",
        "No seed queries were identified in the page content.",
    ),
    "no_eligible_measurements": (
        "Пригодных измеренных фраз нет. Часть замеров отсутствует.",
        "No eligible measured queries. Some measurements are missing.",
    ),
    "empty_selection": (
        "По результатам отбора все кандидаты исключены.",
        "All candidates were excluded during selection.",
    ),
    "no_candidates": ("Нет кандидатов для отбора.", "No candidates for selection."),
    "timeout": ("Истекло время ожидания ответа.", "The request timed out."),
    "network": ("Сетевая ошибка.", "Network error."),
    "certificate": (
        "Проверка сертификата не удалась.",
        "Certificate verification failed.",
    ),
    "length": (
        "Ответ модели превысил отведённый объём.",
        "The model reached its output limit.",
    ),
    "content_filter": (
        "Сервис остановил ответ фильтром содержимого.",
        "The provider filtered the response.",
    ),
    "incomplete": (
        "Сервис вернул незавершённый ответ.",
        "The provider returned an incomplete response.",
    ),
    "invalid_output": (
        "Ответ модели не прошёл проверку.",
        "Model output failed validation.",
    ),
    "invalid_configuration": ("Неверные настройки модели.", "Invalid model settings."),
    "unsupported_configuration": (
        "Модель не поддерживает выбранные параметры.",
        "Unsupported model settings.",
    ),
    "invalid_request": (
        "Сервис отклонил запрос.",
        "The provider rejected the request.",
    ),
    "authentication": ("Сервис отклонил данные авторизации.", "Authentication failed."),
    "insufficient_credits": (
        "Недостаточно средств для вызова модели.",
        "Insufficient model credits.",
    ),
    "forbidden": ("Сервис отказал в доступе.", "Access forbidden."),
    "model_unavailable": ("Модель недоступна.", "The model is unavailable."),
    "service_error": ("Ошибка внешнего сервиса.", "Provider error."),
    "http_error": ("Ошибка HTTP.", "HTTP error."),
    "client_error": ("Ошибка клиента модели.", "Model client error."),
    "invalid_response": (
        "Ответ Вордстата не удалось разобрать.",
        "Invalid Wordstat response.",
    ),
    "access_denied": ("Нет доступа к Вордстату.", "Wordstat access denied."),
    "rate_limit": (
        "Сервис ограничил частоту запросов.",
        "Provider rate limit reached.",
    ),
    "context_length": ("Предел контекста модели", "Model context limit"),
    "model_budget": ("Исчерпан бюджет моделей", "Model request budget exhausted"),
    "review_limit": ("Исчерпан бюджет рецензий", "Review limit reached"),
}

_STATUS = {
    "ready": ("Ядро готово.", "The core is ready."),
    "draft": (
        "Черновик. Окончательная версия не получила одобрения.",
        "Draft. The final version has not been approved.",
    ),
    "empty": ("Пригодных фраз для ядра не найдено.", "No eligible queries were found."),
    "error": ("Сбор завершился с ошибкой.", "Collection failed."),
}


@dataclass(frozen=True)
class SiteSettings:
    """Define the site scope and the language of explanations for the owner."""

    url: str
    region: str
    section: str = "/"
    priorities: tuple[str, ...] = ()
    stop_topics: tuple[str, ...] = ()
    language: str = "ru"
    min_demand: int = 1

    def label(self, ru: str, en: str) -> str:
        """Select the wording for the configured report language."""
        return en if self.language == "en" else ru

    def reason(self, code: str) -> str:
        """Explain a reason code in the report language, returning unknown codes verbatim."""
        return self.label(*_REASONS.get(code, (code, code)))


def _line(label: str, value: object) -> str:
    return f"- **{label}** — {value}"


def _fact_lines(facts: Sequence[PageFacts], field: str) -> list[str]:
    return list(
        dict.fromkeys(
            f"- {item.text} — [«{item.quote}»](<{page.url}>)"
            for page in facts
            for item in getattr(page, field)
        )
    )


def render_profile(settings: SiteSettings, facts: Sequence[PageFacts]) -> str:
    """Render site settings and facts supported by evidence from the pages reviewed."""
    tr = settings.label
    unspecified = tr("Владелец не указал", "Not specified by the owner")
    lines = [
        tr("# Профиль сайта", "# Site profile"),
        "",
        _line(tr("Сайт", "Site"), settings.url),
        _line(tr("Регион Вордстата", "Wordstat region"), settings.region),
        _line(tr("Обследованный раздел", "Section reviewed"), settings.section),
        _line(
            tr("Приоритеты", "Priorities"),
            ", ".join(settings.priorities) or unspecified,
        ),
        _line(
            tr("Стоп-темы", "Excluded topics"),
            ", ".join(settings.stop_topics) or unspecified,
        ),
    ]
    for heading, field, missing in [
        (
            tr("Подтверждённые направления", "Confirmed offerings"),
            "offers",
            tr("Нет подтверждённых направлений", "No confirmed offerings"),
        ),
        (
            tr("Аудитория", "Audience"),
            "audience",
            tr("Аудитория не определена", "Audience not determined"),
        ),
        (
            tr("География", "Geography"),
            "geography",
            tr(
                "География по страницам не определена",
                "Geography not established from the pages",
            ),
        ),
    ]:
        lines.extend(
            ["", f"## {heading}", "", *(_fact_lines(facts, field) or [missing])]
        )
    return "\n".join(lines) + "\n"


def _cluster_blocks(settings: SiteSettings, review: ReviewResult | None) -> str:
    tr = settings.label
    if not review or not review.entries:
        return tr("Принятых фраз нет.", "No queries were accepted.")
    decisions = {
        phrase_key(phrase.query): (cluster, phrase.quote)
        for cluster in review.selection.clusters
        for phrase in cluster.phrases
    }
    groups = defaultdict(list)
    for entry in review.entries:
        groups[entry.cluster_id].append(entry)
    blocks = []
    for cluster_id, entries in groups.items():
        first = entries[0]
        cluster, _ = decisions[phrase_key(first.query)]
        url = urljoin(settings.url, first.target_page)
        lines = [
            f"### {cluster_id}. {first.cluster_name}",
            "",
            cluster.visitor_task,
            "",
            _line(
                tr("Целевая страница", "Target page"), f"[{first.target_page}](<{url}>)"
            ),
            _line(tr("Число фраз", "Query count"), len(entries)),
            _line(tr("Обоснование", "Rationale"), cluster.explanation),
        ]
        for entry in sorted(entries, key=lambda e: -e.measurement.value)[:2]:
            measurement = entry.measurement
            lines.append(
                f"- «{entry.query}» — {measurement.value} ({measurement.method}, {measurement.date}). "
                f"«{decisions[phrase_key(entry.query)][1]}»"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _service_limits(
    settings: SiteSettings, facts: Sequence[PageFacts], demand: DemandResult
) -> list[str]:
    """Distinguish zero demand across all measurements from incomplete coverage."""
    tr = settings.label
    checks = {phrase_key(item.query): item for item in demand.checks}
    lines = []
    for page in facts:
        for offer in page.offers:
            queries = {
                phrase_key(h.query)
                for h in page.hypotheses
                if len(page.offers) == 1
                or " ".join(h.quote.split()) == " ".join(offer.quote.split())
            }
            observed = [
                checks[q]
                for q in queries
                if q in checks and page.url in checks[q].pages
            ]
            if (
                not observed
                or len(observed) != len(queries)
                or any(
                    c.reason in {"no_value", "quota_skipped", "error", "invalid_phrase"}
                    or c.has_unmeasured_expansion
                    for c in observed
                )
            ):
                label = tr(
                    "Неполная проверка направления", "Offering partially checked"
                )
            elif all(
                c.reason == "zero" and not c.has_positive_expansion for c in observed
            ):
                label = tr(
                    "Все замеры направления нулевые",
                    "All measurements for the offering were zero",
                )
            else:
                continue
            lines.append(_line(label, f"[{offer.text}](<{page.url}>)"))
    return lines


def render_report(
    settings: SiteSettings,
    *,
    status: str,
    site_data: SiteData | None,
    extraction: Extraction | None,
    demand: DemandResult | None,
    review: ReviewResult | None,
    wordstat_attempts: int,
    diagnostic: str | None = None,
) -> str:
    """Report the saved selection and the reasons for omissions in the owner's language."""
    tr = settings.label
    entries = review.entries if review else ()
    coverage = [
        _line(tr("Сайт", "Site"), settings.url),
        _line(tr("Регион Вордстата", "Wordstat region"), settings.region),
        _line(tr("Обследованный раздел", "Section reviewed"), settings.section),
        _line(tr("Минимальный спрос", "Minimum demand"), settings.min_demand),
        _line(tr("Принято фраз", "Queries accepted"), len(entries)),
        _line(tr("Кластеров", "Clusters"), len({e.cluster_id for e in entries})),
        _line(tr("Обращений к Вордстату", "Wordstat requests"), wordstat_attempts),
    ]
    exclusions = []
    if site_data is not None:
        for ru, en, value in [
            ("Обнаружено адресов", "Known URLs", len(site_data.discovered)),
            ("Прочитано HTML-страниц", "HTML pages read", len(site_data.pages)),
            ("Обращений к сайту", "Site requests", site_data.requests),
            ("Ошибок обхода", "Crawl errors", len(site_data.errors)),
            ("Блокировок", "Blocked URLs", len(site_data.blocked)),
            ("Осталось в очереди", "URLs remaining", len(site_data.remaining)),
        ]:
            coverage.append(_line(tr(ru, en), value))
        if site_data.limit:
            coverage.append(
                _line(
                    tr("Остановка обхода", "Crawl stopped"),
                    settings.reason(site_data.limit),
                )
            )
        for label, records in [
            (tr("Ошибки обхода", "Crawl errors"), site_data.errors),
            (tr("Блокировки", "Blocked URLs"), site_data.blocked),
        ]:
            by_reason = defaultdict(list)
            for url, reason in records.items():
                by_reason[reason].append(url)
            for reason, urls in by_reason.items():
                exclusions.append(
                    _line(
                        label,
                        f"{settings.reason(reason)} ({len(urls)}) — {', '.join(urls[:3])}",
                    )
                )
        if site_data.remaining:
            exclusions.append(
                _line(
                    tr("Остались в очереди", "Still queued"),
                    ", ".join(site_data.remaining[:3]),
                )
            )
        empty = [p.url for p in site_data.pages.values() if not p.text]
        if empty:
            exclusions.append(
                _line(
                    tr("Страницы без основного текста", "Pages without main content"),
                    f"{len(empty)} — {', '.join(empty[:3])}",
                )
            )
    if extraction:
        offers = list(
            dict.fromkeys(f.text for page in extraction.facts for f in page.offers)
        )
        if offers:
            coverage.append(
                _line(
                    tr("Обследованные направления", "Offerings reviewed"),
                    ", ".join(offers),
                )
            )
        for url, reason in extraction.skipped.items():
            exclusions.append(_line(settings.reason(reason), url))
    if demand:
        coverage.append(
            _line(
                tr("Получено уникальных фраз", "Distinct queries collected"),
                len(demand.candidates) + len(demand.skipped),
            )
        )
        coverage.append(
            _line(
                tr("Уникальных исходных фраз", "Unique seed queries"),
                len(demand.checks),
            )
        )
        if demand.quota_exhausted:
            coverage.append(
                tr("Исчерпана квота Вордстата.", "The Wordstat quota was exhausted.")
            )
        for check in demand.checks:
            if check.reason in {"quota_skipped", "error", "no_value"}:
                detail = f"«{check.query}» — {', '.join(check.pages)}"
                if check.error_code and check.reason == "error":
                    detail += f" ({settings.reason(check.error_code)})"
                exclusions.append(_line(settings.reason(check.reason), detail))
        reasons = defaultdict(list)
        for check in demand.skipped:
            reasons[check.reason].append(check.query)
        for reason, queries in reasons.items():
            exclusions.append(
                _line(
                    settings.reason(reason),
                    f"{len(queries)} — {', '.join(queries[:3])}",
                )
            )
        if extraction:
            exclusions.extend(_service_limits(settings, extraction.facts, demand))
    notes = []
    if diagnostic:
        notes.append(settings.reason(diagnostic))
    if review:
        if review.reason:
            notes.append(settings.reason(review.reason))
        notes.extend(
            f"- {finding.target} — {finding.reason}" for finding in review.findings
        )
        if review.omitted:
            exclusions.append(
                _line(
                    tr("Отсечено по контексту модели", "Omitted due to model context"),
                    f"{len(review.omitted)} — {', '.join(c.query for c in review.omitted[:3])}",
                )
            )
        if review.unresolved:
            exclusions.append(
                _line(
                    tr(
                        "Без окончательного решения автора",
                        "Pending an author decision",
                    ),
                    f"{len(review.unresolved)} — {', '.join(c.query for c in review.unresolved[:3])}",
                )
            )
        if review.selection:
            coverage.append(
                _line(
                    tr("Отказов при отборе", "Queries declined during selection"),
                    len(review.selection.refusals),
                )
            )
            refused = defaultdict(list)
            for item in review.selection.refusals:
                refused[item.reason].append(item.query)
            for reason, queries in refused.items():
                exclusions.append(
                    _line(reason, f"{len(queries)} — {', '.join(queries[:3])}")
                )
    ru, en = _TEMPLATE.read_text(encoding="utf-8").split("<!-- en -->")
    template = en if settings.language == "en" else ru.removeprefix("<!-- ru -->")
    return (
        Template(template.strip()).substitute(
            status=tr(*_STATUS[status]),
            review_note="\n".join(notes),
            coverage="\n".join(coverage),
            clusters=_cluster_blocks(settings, review),
            exclusions="\n".join(exclusions)
            or tr("Пропусков не зафиксировано.", "No omissions recorded."),
        )
        + "\n"
    )
