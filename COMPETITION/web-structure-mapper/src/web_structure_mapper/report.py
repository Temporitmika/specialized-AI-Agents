"""Build the user report from saved analysis data."""

import re
from contextvars import ContextVar
from html import escape
from urllib.parse import quote

from .config import RunConfig
from .model_schemas import (
    AnalysisData,
    Cell,
    ComparisonRow,
    Observation,
    PathItem,
    Section,
    build_site_map,
)

_ESCAPE_MARKDOWN = re.compile(r"([\\`*_[\]|#])")
_REASONS = {
    "max_pages": "достигнут предел страниц",
    "max_requests": "достигнут предел запросов",
    "exhausted": "обход завершён",
    "timeout": "тайм-аут запроса",
    "network_error": "ошибка сети",
    "robots_disallow": "запрет robots.txt",
    "invalid_html": "не удалось прочитать HTML",
    "empty_text": "пустая страница",
    "non_html": "ответ не содержит HTML",
    "too_large": "превышен размер ответа",
    "redirect_loop": "цикл перенаправлений",
    "redirect_limit": "предел перенаправлений",
    "invalid_sitemap": "не удалось прочитать Sitemap",
    "map": "Построение карты",
    "compare": "Сравнение",
    "merge": "Объединение строк сравнения",
    "length_call_budget": "ответ модели обрезан, попытки для разбора оставшихся частей исчерпаны",
    "length": "ответ модели обрезан по пределу выходных токенов",
    "context_length": "превышен доступный объём входных данных",
    "invalid_output": "ответ модели не прошёл проверку",
    "call_budget": "исчерпан предел обращений к модели",
    "review": "Рецензия", "revise": "Исправление", "network": "ошибка сети", "client_error": "ошибка клиента",
    "unexpected_request": "неожиданный запрос", "invalid_configuration": "ошибка настроек",
    "unsupported_configuration": "настройки не поддерживаются", "journal_error": "ошибка журнала",
    "service_error": "ошибка сервиса", "invalid_request": "недопустимый запрос",
    "authentication": "ошибка авторизации", "insufficient_credits": "недостаточно средств",
    "forbidden": "доступ запрещён", "model_unavailable": "модель недоступна",
    "rate_limit": "превышен предел запросов", "http_error": "ошибка HTTP",
    "outside_scope": "адрес вне обследуемого сайта",
    "content_filter": "ответ заблокирован фильтром модели", "incomplete": "ответ модели не завершён",
}


_LANGUAGE: ContextVar[str] = ContextVar("report_language", default="ru")
_EN_REASONS = {
    "max_pages": "page limit reached", "max_requests": "request limit reached",
    "exhausted": "crawl completed", "timeout": "request timed out", "network_error": "network error",
    "robots_disallow": "blocked by robots.txt", "invalid_html": "could not read HTML", "empty_text": "empty page",
    "non_html": "response is not HTML", "too_large": "response too large", "redirect_loop": "redirect loop",
    "redirect_limit": "redirect limit reached", "invalid_sitemap": "could not read Sitemap",
    "map": "Map construction", "compare": "Comparison", "merge": "Comparison row merge", "review": "Review",
    "length_call_budget": "model response truncated; no calls left for remaining parts",
    "length": "model response truncated at the output token limit", "context_length": "input exceeds context limit",
    "invalid_output": "model response failed validation", "call_budget": "model call limit reached",
    "network": "network error", "client_error": "client error", "invalid_request": "invalid request",
    "authentication": "authentication failed", "insufficient_credits": "insufficient credits",
    "forbidden": "access forbidden", "model_unavailable": "model unavailable", "rate_limit": "rate limit reached",
    "http_error": "HTTP error", "revise": "Revision", "нет карты для сравнения": "no map for comparison",
    "не все разделы получили исход": "not all sections have outcomes",
    "принята": "accepted", "замечание": "objection", "оставлена автором": "retained by the author",
    "сопоставлено": "matched", "не сопоставлено": "not matched",
    "unexpected_request": "unexpected request", "invalid_configuration": "invalid configuration",
    "unsupported_configuration": "unsupported configuration", "journal_error": "journal error", "service_error": "service error",
    "нет однозначного решения": "no unambiguous decision", "нет однозначного решения автора": "no unambiguous author decision",
    "нет объяснения снятия совета": "no explanation for withdrawing the recommendation",
    "нет проверяемого основания оставить совет": "no verifiable grounds to retain the recommendation",
    "нет подтверждённого изменения": "no validated change", "не проверена": "not reviewed",
    "исправлена автором": "revised by the author", "не найден в просмотренной части": "not found in the reviewed pages",
    "недостаточно данных": "insufficient data",
    "outside_scope": "URL outside the site being crawled",
    "content_filter": "response blocked by the model's content filter", "incomplete": "incomplete model response",
    "Нет проверяемых оснований в указанной строке сравнения": "No verifiable evidence in the specified comparison row",
    "Нет однозначной рецензии пустого результата": "No unambiguous review of the empty result",
    "Принятию пустого результата противоречат указанные основания замечания": "The cited evidence contradicts acceptance of the empty result",
    "Замечание к пустому результату не связано со строкой сравнения": "The objection to the empty result is unrelated to the comparison row",
    "Совет автора относится к другой строке сравнения": "The author's recommendation refers to another comparison row",
    "Нет обоснованного ответа автора на замечание к пустому результату": "No substantiated author response to the objection to the empty result",
    "Строка сравнения не подтверждена": "Comparison row is not supported by evidence",
    "Не заполнено изменение, место, польза или отличие": "Change, location, benefit or difference is missing",
    "Конкурент не определён однозначно по адресу и основаниям совета": "Competitor cannot be uniquely identified from the URL and evidence",
    "Конкурент не подтверждён в строке сравнения": "Competitor is not supported by the comparison row",
    "Нет подтверждённых оснований с обеих сторон": "No supported evidence from both sides",
}


def _t(ru: str, en: str) -> str:
    return en if _LANGUAGE.get() == "en" else ru


def localized_reason(reason: str, language: str) -> str:
    """Return the description of a known reason in the selected language."""
    if reason.startswith("http_") and reason[5:].isdigit():
        return f"HTTP {reason[5:]}"
    return (_EN_REASONS if language == "en" else _REASONS).get(reason, reason)


def _text(value: str) -> str:
    return _ESCAPE_MARKDOWN.sub(r"\\\1", escape(" ".join(value.splitlines()), quote=False))


def _table(headers: list[str], rows: list[list[str]]) -> str:
    return "\n".join("| " + " | ".join(row) + " |" for row in (headers, ["---"] * len(headers), *rows))


def _link(label: str, url: str | None) -> str:
    if not url:
        return _text(label)
    address = quote(url, safe=":/?#%=&+;,@!$~-._")
    return f"[{_text(label)}]({address})"


def _reason(reason: str) -> str:
    return localized_reason(reason, _LANGUAGE.get())


def comparison_reasons(data: AnalysisData, language: str = "ru") -> list[str]:
    """Return reasons for incomplete coverage and comparison without assessing the review."""
    token = _LANGUAGE.set(language)
    try:
        return _comparison_reasons(data)
    finally:
        _LANGUAGE.reset(token)


def _comparison_reasons(data: AnalysisData) -> list[str]:
    reasons = []
    for crawl in data.crawls:
        skipped = dict.fromkeys(item.reason for item in (*crawl.skips, *crawl.unchecked_branches))
        if skipped:
            details = ", ".join(_reason(reason) for reason in skipped)
            reasons.append(_t(f"{crawl.site} — пропуски обхода ({details})", f"{crawl.site} — crawl skips ({details})"))
        if not data.maps.get(crawl.site):
            reasons.append(_t(f"{crawl.site} — нет карты", f"{crawl.site} — no map"))
    for limit in data.limitations:
        sites = ", ".join(limit.sites)
        reasons.append(f"{_reason(limit.phase)} — {_reason(limit.reason)} ({sites})")
    return list(dict.fromkeys(reasons + _comparison_gaps(data)))


def _comparison_gaps(data: AnalysisData) -> list[str]:
    reasons = []
    if data.crawls:
        # Crawls are saved in the configured order, starting with the user’s site.
        own, *rivals = (crawl.site for crawl in data.crawls)
        for rival in rivals:
            if not data.maps.get(own) or not data.maps.get(rival):
                continue
            if missing_pair_sections(data, own, rival):
                reasons.append(_t(f"{own} и {rival} — не все разделы уровней 1–2 проверены для этой пары",
                    f"{own} and {rival} — not all level 1–2 sections were checked for this pair"))
            elif not _pair_rows(data, own, rival):
                reasons.append(_t(f"{own} и {rival} — нет строк с исходом для обеих сторон",
                    f"{own} and {rival} — no rows with outcomes for both sites"))
    return reasons


def _home_urls(data: AnalysisData, site: str) -> set[str]:
    urls = {site.rstrip("/")}
    crawl = next((item for item in data.crawls if item.site == site), None)
    if crawl and crawl.pages:
        first = crawl.pages[0]
        if any(url.rstrip("/") in urls for url in (first.url, *first.redirect_from)):
            urls.update(url.rstrip("/") for url in (first.url, *first.redirect_from))
    return urls


def _without_home(items: list[PathItem], homes: set[str]) -> list[PathItem]:
    if items and items[0].url and items[0].url.rstrip("/") in homes:
        return items[1:]
    return items


def _in_summary(section: Section, homes: set[str]) -> bool:
    if section.url and section.url.rstrip("/") in homes:
        return False
    return any(1 <= len(_without_home(path.items, homes)) <= 2 for path in section.paths)


def _classified(cell: Cell | None) -> bool:
    if cell is None:
        return False
    if cell.status == "сопоставлено":
        return bool(cell.section_ids or cell.evidence_ids)
    return cell.status in {"не найден в просмотренной части", "недостаточно данных"}


def _pair_rows(data: AnalysisData, own: str, rival: str) -> list[ComparisonRow]:
    own_ids = {section.id for section in data.maps.get(own, [])}
    rival_ids = {section.id for section in data.maps.get(rival, [])}
    rows = []
    for row in data.rows:
        left, right = row.cells.get(own), row.cells.get(rival)
        if left is None or right is None or not (_classified(left) and _classified(right)):
            continue
        if (left.status == "сопоставлено" and own_ids.intersection(left.section_ids)) or (
            right.status == "сопоставлено" and rival_ids.intersection(right.section_ids)
        ):
            rows.append(row)
    return rows


def missing_pair_sections(data: AnalysisData, own: str, rival: str) -> dict[str, list[Section]]:
    """Return level 1–2 sections without an outcome for the pair, omitting sides without gaps."""
    rows = _pair_rows(data, own, rival)
    missing = {}
    for site in (own, rival):
        homes = _home_urls(data, site)
        covered = {
            key
            for row in rows
            if row.cells[site].status == "сопоставлено"
            for key in row.cells[site].section_ids
        }
        sections = [s for s in data.maps.get(site, []) if s.id not in covered and _in_summary(s, homes)]
        if sections:
            missing[site] = sections
    return missing


def _path(items: list[PathItem]) -> str:
    return " → ".join(_link(item.label, item.url) for item in items)


def _section(section: Section, observations: dict[str, Observation]) -> str:
    if section.paths:
        value = "<br>".join(_path(path.items) for path in section.paths)
    else:
        value = _link(section.label, section.url) + _t(" (родитель не установлен)", " (parent not established)")
    if not section.url:
        source = next(
            (observations[key].source_url for key in section.evidence_ids if key in observations), None
        )
        if source:
            value += _t(f" ({_link('источник', source)})", f" ({_link('source', source)})")
    return value


def _summary_section(section: Section, homes: set[str], observations: dict[str, Observation]) -> str:
    paths = [_without_home(path.items, homes) for path in section.paths]
    if not paths:
        return _section(section, observations)
    path = min(paths, key=len)
    text = _path(path)
    return _t(f"Глубокий раздел — {text}", f"Deep section — {text}") if len(path) > 2 else text


def _mention(obs: Observation) -> str:
    source = obs.source_url
    if obs.target_url and obs.target_url.partition("#")[0] == source.partition("#")[0]:
        source = obs.target_url
    prefix = _t("Упоминание на странице", "Mention on page") if obs.location in {"content", "toc"} else _t("Источник", "Source")
    return f"{prefix} — {_link(obs.label or _t('Страница', 'Page'), source)}"


def _map_absence_reason(site: str, data: AnalysisData) -> str:
    crawl = next((item for item in data.crawls if item.site == site), None)
    if crawl and crawl.pages_read == 0:
        home_skip = next(
            (
                skip
                for skip in (*crawl.skips, *crawl.unchecked_branches)
                if skip.url.rstrip("/") == site.rstrip("/")
            ),
            None,
        )
        if home_skip:
            return _reason(home_skip.reason)
        if crawl.stop_reason != "exhausted":
            return _reason(crawl.stop_reason)
        return _t("главная страница не прочитана", "home page not read")
    limits = dict.fromkeys(
        _reason(limit.reason)
        for limit in data.limitations
        if limit.phase == "map" and site in limit.sites
    )
    if limits:
        return _t("построение карты — ", "map construction — ") + ", ".join(limits)
    if crawl is None:
        return _t("данные обхода отсутствуют", "crawl data unavailable")
    return _t("карта не построена", "map not built")


def _missing(site: str, data: AnalysisData) -> str:
    return f"{_t('недостаточно данных', 'insufficient data')} ({_text(_map_absence_reason(site, data))})"


def _pair_results(config: RunConfig, data: AnalysisData) -> str:
    own = config.site
    lines = []
    for rival in sorted(config.competitors, key=lambda site: not data.maps.get(site)):
        heading = _t(f"### {_text(own)} и {_text(rival)}", f"### {_text(own)} and {_text(rival)}")
        sites = (own, rival)
        absent = [site for site in sites if not data.maps.get(site)]
        if absent:
            details = "\n".join(f"- {_text(site)} — {_missing(site, data)}." for site in absent)
            lines.append(_t(f"{heading}\n\nСравнение невозможно без обеих карт.\n\n{details}",
                f"{heading}\n\nComparison requires both maps.\n\n{details}"))
            continue

        rows = _pair_rows(data, own, rival)
        missing = missing_pair_sections(data, own, rival)
        limits = dict.fromkeys(
            _reason(limit.reason)
            for limit in data.limitations
            if limit.phase == "compare" and set(sites).issubset(limit.sites)
        )
        if rows:
            status = (
                _t("Сравнение выполнено частично в пределах построенных карт.", "Comparison is partial within the built maps.")
                if missing or limits
                else _t("Сравнение готово в пределах построенных карт.", "Comparison is complete within the built maps.")
            )
        else:
            status = _t("В построенных картах нет строк с исходом для обеих сторон.", "The built maps have no rows with outcomes for both sites.")
        result = [heading, "", status]
        if rows:
            matched = [row for row in rows if all(row.cells[site].status == "сопоставлено" for site in sites)]
            section_pairs = sum(
                all(row.cells[site].section_ids for site in sites) for row in matched
            )
            uncertain = sum(
                any(row.cells[site].status == "недостаточно данных" for site in sites) for row in rows
            )
            result.append("")
            result.append(
                _t(f"Строки сравнения — {len(rows)}. Сопоставлены разделы обоих сайтов — {section_pairs}, ",
                    f"Comparison rows — {len(rows)}. Sections matched on both sites — {section_pairs}, ")
                + _t(f"с одной стороны указаны только источники — {len(matched) - section_pairs}, ",
                    f"only sources on one side — {len(matched) - section_pairs}, ")
                + _t(f"аналог не найден в просмотренной части — {len(rows) - len(matched) - uncertain}, ",
                    f"counterpart not found in reviewed pages — {len(rows) - len(matched) - uncertain}, ")
                + _t(f"недостаточно данных — {uncertain}.", f"insufficient data — {uncertain}.")
            )
        if missing or limits:
            result.append("")
        result.extend(
            _t(f"- {_text(site)}. Разделов уровней 1–2 без указанного исхода — {len(sections)}.",
                f"- {_text(site)}. Level 1–2 sections without an outcome — {len(sections)}.")
            for site, sections in missing.items()
        )
        result.extend(_t(f"- Ограничение сравнения — {_text(reason)}.", f"- Comparison limitation — {_text(reason)}.") for reason in limits)
        lines.append("\n".join(result))
    return "\n\n".join(lines)


def _summary_entries(data: AnalysisData) -> dict[str, str]:
    # Older maps stored a separate section for each address of a site-wide item.
    return {
        entry: section.id
        for crawl in data.crawls
        for section in build_site_map(crawl)
        for entry in section.entry_ids
    }


def _same_summary_purpose(
    left: dict[str, Cell], right: dict[str, Cell], entry_ids: dict[str, str]
) -> bool:
    common_match = False
    for site in left.keys() & right.keys():
        a, b = left[site], right[site]
        if a.status != b.status:
            return False
        if a.status == "сопоставлено":
            a_refs = {entry_ids.get(key, key) for key in a.section_ids} or set(a.evidence_ids)
            b_refs = {entry_ids.get(key, key) for key in b.section_ids} or set(b.evidence_ids)
            if a_refs != b_refs:
                return False
            common_match = True
    return common_match


def _summary_cell(
    cell: Cell | None,
    sections: dict[str, Section],
    entry_ids: dict[str, str],
    homes: set[str],
    observations: dict[str, Observation],
) -> str:
    if cell is None:
        return "—"
    related = {}
    for key in cell.section_ids:
        if key in sections:
            related.setdefault(entry_ids.get(key, key), sections[key])
    if related:
        return "<br>".join(_summary_section(s, homes, observations) for s in related.values())
    mentions = {}
    for key in cell.evidence_ids:
        if key in observations:
            mentions.setdefault(entry_ids.get(key, key), _mention(observations[key]))
    return "<br>".join(dict.fromkeys(mentions.values())) if mentions else _text(_reason(cell.status))


def _summary(config: RunConfig, data: AnalysisData, observations: dict[str, Observation]) -> str:
    sites = [config.site, *config.competitors]
    sections = {site: {s.id: s for s in data.maps.get(site, [])} for site in sites}
    homes = {site: _home_urls(data, site) for site in sites}
    pairs = {
        rival: {row.number for row in _pair_rows(data, config.site, rival)}
        for rival in config.competitors
    }
    entry_ids = _summary_entries(data) if any(pairs.values()) else {}
    groups: list[tuple[str, dict[str, Cell]]] = []
    for row in data.rows:
        rivals = [rival for rival, numbers in pairs.items() if row.number in numbers]
        if not rivals:
            continue
        cells = {site: row.cells[site] for site in (config.site, *rivals)}
        if not any(
            _in_summary(sections[site][key], homes[site])
            for site, cell in cells.items()
            if cell.status == "сопоставлено"
            for key in cell.section_ids
            if key in sections[site]
        ):
            continue
        purpose = " ".join(row.purpose.casefold().split())
        for previous, combined in groups:
            if purpose == " ".join(previous.casefold().split()) and _same_summary_purpose(
                combined, cells, entry_ids
            ):
                for site, cell in cells.items():
                    combined.setdefault(site, cell)
                break
        else:
            groups.append((row.purpose, cells))

    rows = [
        [
            _text(purpose),
            *[
                _summary_cell(cells.get(site), sections[site], entry_ids, homes[site], observations)
                if sections[site]
                else _missing(site, data)
                for site in sites
            ],
        ]
        for purpose, cells in groups
    ]
    headers = [
        _t("Раздел", "Section"),
        *[_text(s) + (_t(" — сайт пользователя", " — your site") if s == config.site else _t(" — конкурент", " — competitor")) for s in sites],
    ]
    if not rows:
        rows.append(
            [
                _t("Нет данных", "No data"),
                *[
                    _missing(s, data)
                    if not data.maps.get(s)
                    else _t("нет сопоставлений разделов уровней 1–2", "no level 1–2 section matches")
                    for s in sites
                ],
            ]
        )
    table = _table(headers, rows)
    if any(site not in cells and sections[site] for _, cells in groups for site in sites):
        table += _t("\n\nТире в ячейке означает, что для этой пары в строке нет исхода.", "\n\nA dash means this row has no outcome for the pair.")
    return table


def _skipped_addresses(reason: str) -> str:
    if reason == "max_pages":
        return _t("адресов вне обхода из-за предела страниц", "URLs outside the crawl due to the page limit")
    if reason == "max_requests":
        return _t("адресов вне обхода из-за предела запросов", "URLs outside the crawl due to the request limit")
    if reason.startswith("http_") and reason[5:].isdigit():
        return _t(f"адресов с {_reason(reason)}", f"URLs with {_reason(reason)}")
    return _t(f"адресов с причиной «{_reason(reason)}»", f"URLs with reason «{_reason(reason)}»")


def _coverage(config: RunConfig, data: AnalysisData) -> str:
    lines = []
    for site in (config.site, *config.competitors):
        crawl = next((c for c in data.crawls if c.site == site), None)
        if crawl is None:
            lines.append(_t(f"- {_text(site)} — данные обхода отсутствуют.", f"- {_text(site)} — crawl data unavailable."))
            continue
        skips: dict[str, set[str]] = {}
        for item in (*crawl.skips, *crawl.unchecked_branches):
            skips.setdefault(item.reason, set()).add(item.url)
        observations = {obs.id: obs for obs in crawl.observations}
        counts_parts = []
        for reason, urls in sorted(skips.items()):
            count = f"{_text(_skipped_addresses(reason))} — {len(urls)}"
            if reason in {"max_pages", "max_requests"}:
                names = dict.fromkeys(
                    observations[ident].label
                    for branch in crawl.unchecked_branches if branch.reason == reason
                    for ident in branch.observation_ids
                    if ident in observations and observations[ident].label
                )
                if names:
                    count += _t(", известные ветви — ", ", known branches — ") + ", ".join(_text(name) for name in names)
            counts_parts.append(count)
        counts = ", ".join(counts_parts)
        line = (
            _t(f"- {_text(site)} — просмотрено страниц {crawl.pages_read}, ", f"- {_text(site)} — pages read {crawl.pages_read}, ")
            + _t(f"запросов {crawl.requests_sent}. Итог обхода — {_text(_reason(crawl.stop_reason))}.",
                f"requests {crawl.requests_sent}. Crawl result — {_text(_reason(crawl.stop_reason))}.")
        )
        lines.append(_t(f"{line} Пропуски ({counts}).", f"{line} Skipped ({counts}).") if counts else line)
    for limit in data.limitations:
        if limit.phase == "map":
            lines.append(
                f"- {_text(_reason(limit.phase))} — {_text(_reason(limit.reason))} "
                f"({', '.join(_text(s) for s in limit.sites)})."
            )
    if not data.maps.get(config.site):
        lines.append(_t("- Сравнение невозможно: карта сайта пользователя отсутствует.", "- Comparison unavailable: your site map is missing."))
    if not any(data.maps.get(s) for s in config.competitors):
        lines.append(_t("- Сравнение невозможно: карты всех конкурентов отсутствуют.", "- Comparison unavailable: all competitor maps are missing."))
    return "\n".join(lines)


def _tree_lines(nodes: dict, prefix: tuple, group_sources: dict):
    for (label, url), children in nodes.items():
        branch = (*prefix, (label, url))
        source = group_sources.get(branch)
        suffix = f" ({_link(_t('источник', 'source'), source)})" if source else ""
        yield "  " * len(branch) + f"- {_link(label, url)}{suffix}"
        yield from _tree_lines(children, branch, group_sources)


def _trees(config: RunConfig, data: AnalysisData, observations: dict[str, Observation]) -> str:
    lines = []
    for site in (config.site, *config.competitors):
        lines.extend([f"### {_text(site)}", "", _t(f"- {_link('Главная', site)} (уровень 0)", f"- {_link('Home', site)} (level 0)")])
        homes = _home_urls(data, site)
        tree: dict = {}
        group_sources = {}
        unknown = []
        for section in data.maps.get(site, []):
            if section.url and section.url.rstrip("/") in homes:
                continue
            paths = [_without_home(p.items, homes) for p in section.paths]
            if section.url is None:
                for path in section.paths:
                    for key in path.observation_ids:
                        if key in observations:
                            prefix = tuple((i.label, i.url) for i in _without_home(path.items, homes))
                            group_sources.setdefault(prefix, observations[key].source_url)
                            break
            if section.parent_status == "родитель не установлен" or not paths:
                unknown.append(section)
                continue
            for path in paths:
                node = tree
                for item in path:
                    node = node.setdefault((item.label, item.url), {})

        lines.extend(_tree_lines(tree, (), group_sources))
        if unknown:
            lines.extend(["", _t("Родитель не установлен", "Parent not established"), ""])
            lines.extend(f"- {_section(s, observations)}" for s in unknown)
        if not data.maps.get(site):
            lines.extend(["", _missing(site, data) + "."])
        lines.append("")
    return "\n".join(lines)


def _advice(data: AnalysisData, observations: dict[str, Observation]) -> str:
    recommendations = [rec for rec in data.recommendations if rec.is_final]
    if not recommendations:
        return _t("Итоговых рекомендаций нет.", "No final recommendations.")
    lines = []
    for rec in recommendations:
        links = [
            _link(observations[key].label if key in observations else _t("Источник", "Source"), url)
            for key, url in rec.links.items()
        ]
        lines.extend(
            [
                _t(f"### Рекомендация № {rec.number}", f"### Recommendation No. {rec.number}"),
                "",
                f"**{_t('Изменение', 'Change')}** — {_text(rec.change)}",
                "",
                f"**{_t('Где', 'Location')}** — {_text(rec.place)}",
                "",
                f"**{_t('Польза', 'Benefit')}** — {_text(rec.benefit)}",
                "",
                f"**{_t('Отличие у конкурента', 'Competitor difference')}** ({_text(rec.competitor)}) — {_text(rec.difference)}",
                "",
                _t("**Основания** — ", "**Evidence** — ") + " · ".join(links),
                "",
            ]
        )
    return "\n".join(lines)


def render_report(config: RunConfig, data: AnalysisData) -> str:
    """Return Markdown with comparison, recommendations, and site coverage."""
    observations = {o.id: o for crawl in data.crawls for o in crawl.observations}
    template = (config.resources / "prompts/report-template.md").read_text(encoding="utf-8")
    token = _LANGUAGE.set(config.language)
    try:
        return template.strip().format(
            report_title=_t("Сравнение структуры сайтов", "Website structure comparison"),
            comparison_heading=_t("Результаты сравнения", "Comparison results"),
            summary_heading=_t("Сводная карта", "Summary map"),
            coverage_heading=_t("Охват", "Coverage"),
            recommendations_heading=_t("Рекомендации", "Recommendations"),
            trees_heading=_t("Полная структура сайтов", "Full site structures"),
            pair_results=_pair_results(config, data), summary=_summary(config, data, observations),
            coverage=_coverage(config, data), advice=_advice(data, observations),
            trees=_trees(config, data, observations),
        ) + "\n"
    finally:
        _LANGUAGE.reset(token)
