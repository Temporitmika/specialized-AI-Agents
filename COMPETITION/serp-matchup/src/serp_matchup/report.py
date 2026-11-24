"""Build the report from recorded observations and validated page-pair verdicts."""

import re
from html import escape

_DASH = "—"
_ESCAPE_MARKDOWN = re.compile(r"([\\`*_[\]|#])")
_REASONS = {
    "end_of_results": ("end of search results", "конец выдачи"),
    "invalid_response": ("unreadable search response", "нечитаемый ответ поиска"),
    "timeout": ("request timed out", "тайм-аут запроса"),
    "authentication": ("authentication failed", "отказ авторизации"),
    "certificate": ("certificate check failed", "ошибка проверки сертификата"),
    "network": ("network error", "ошибка сети"),
    "network_error": ("network error", "ошибка сети"),
    "search_error": ("search service error", "ошибка поискового сервиса"),
    "robots_disallow": ("blocked by robots.txt", "запрет в robots.txt"),
    "http_error": ("HTTP error", "ошибка HTTP"),
    "not_html": (
        "response is not readable HTML",
        "ответ не удалось прочитать как HTML",
    ),
    "too_large": ("response exceeds 2 MiB", "ответ превышает 2 МиБ"),
    "invalid_url": ("invalid URL", "некорректный адрес"),
    "redirect_limit": ("redirect limit reached", "достигнут предел перенаправлений"),
}
_ROLES = {
    "leader": ("highest-ranking rival", "лидер среди чужих страниц"),
    "listed_competitor": ("listed competitor", "заданный конкурент"),
}
_VERDICTS = {
    "mismatch": ("Page purpose differs.", "Назначение страниц различается."),
    "thin": ("Content gap.", "Пробел в содержании."),
    "no_material_difference": (
        "No material differences.",
        "Существенных различий нет.",
    ),
}


def _text(value: str) -> str:
    # Line breaks in input must not create table rows or headings in the report.
    return _ESCAPE_MARKDOWN.sub(
        r"\\\1", escape(" ".join(value.splitlines()), quote=False)
    )


def _table(headers: list[str], rows: list[list[str]]) -> str:
    return "\n".join(
        "| " + " | ".join(row) + " |"
        for row in (headers, ["---"] * len(headers), *rows)
    )


def _reason(code: str, ru: bool) -> str:
    if code.startswith("http_") and code[5:].isdigit():
        return f"HTTP {code[5:]}"
    return _REASONS.get(code, (_text(code), _text(code)))[ru]


def _skips(pair: dict, ru: bool) -> list[str]:
    return [
        f"{_text(pair[f'{side}_url'])} ({_reason(pair[f'{side}_skip'], ru)})"
        for side in ("own", "rival")
        if pair.get(f"{side}_skip")
    ]


def _coverage(serp: dict, ru: bool) -> str:
    checked, depth = serp["checked"], serp["depth"]
    text = (
        f"Проверено {checked} из {depth}."
        if ru
        else f"Checked {checked} of {depth} results."
    )
    if serp["stop_reason"] != "depth_reached":
        reason = _reason(serp["stop_reason"], ru)
        text += (
            f" Окончание замера — {reason}." if ru else f" Search stopped: {reason}."
        )
    if serp["gaps"]:
        gaps = ", ".join(map(str, serp["gaps"]))
        text += (
            f" Нечитаемые позиции — {gaps}."
            if ru
            else f" Unreadable positions: {gaps}."
        )
    return text


def _overview(data: dict, ru: bool) -> str:
    clusters = data["clusters"]
    complete = sum(cluster["serp"]["complete"] for cluster in clusters)
    selected, depth, region = (
        data["selected_clusters"],
        data["depth"],
        _text(data["region"]),
    )
    competitors = ", ".join(map(_text, data["competitors"])) or (
        "список пуст" if ru else "none configured"
    )
    date = _text(data["started_at"][:10])
    if ru:
        settings = f"{date} · Регион {region} · Глубина {depth} · Заданные конкуренты — {competitors}"
        coverage = (
            f"Получено замеров {len(clusters)} из {selected}, полных — {complete}."
        )
    else:
        settings = f"{date} · Region {region} · Depth {depth} · Listed competitors: {competitors}"
        coverage = f"Collected {len(clusters)} of {selected} measurements, {complete} complete."
    gaps = []
    for cluster in clusters:
        query = _text(cluster["head"]["query"])
        if not cluster["serp"]["complete"]:
            gaps.append(f"- {query} · {_coverage(cluster['serp'], ru)}")
        skipped = list(
            dict.fromkeys(s for pair in cluster["pairs"] for s in _skips(pair, ru))
        )
        if skipped:
            pages = ", ".join(skipped)
            cause = "страницы недоступны" if ru else "pages unavailable"
            gaps.append(f"- {query} · {cause} · {pages}")
    title = "**Пробелы сбора**" if ru else "**Collection gaps**"
    no_gaps = "Пробелов сбора нет." if ru else "No collection gaps."
    return "\n\n".join(
        [settings, coverage, "\n\n".join([title, "\n".join(gaps)]) if gaps else no_gaps]
    )


def _visibility(data: dict, ru: bool) -> str:
    depth = data["depth"]
    headers = [
        "Домен" if ru else "Domain",
        f"Топ-{depth}" if ru else f"Top {depth}",
        "Средняя лучшая позиция" if ru else "Average best rank",
        "Динамика" if ru else "Rank changes",
    ]
    if depth > 3:
        headers.insert(2, "Топ-3" if ru else "Top 3")
    movement_labels = {
        "entered": "вход в топ" if ru else "entered the top results",
        "left": "выход из топа" if ru else "left the top results",
    }
    rows = []
    for item in data["visibility"]:
        domain = item["domain"]
        label = (
            ("Прочие" if ru else "Other domains")
            if domain == "__other__"
            else _text(domain)
        )
        average = item["average_best_rank"]
        average = _DASH if average is None else f"{average:g}"
        changes = []
        for cluster in data["clusters"]:
            movement = cluster["movement"].get(domain)
            if movement is not None:
                value = (
                    f"{movement:+d}"
                    if isinstance(movement, int) and movement
                    else movement
                )
                label_change = movement_labels.get(value, str(value))
                changes.append(f"{_text(cluster['head']['query'])} · {label_change}")
        of = "из" if ru else "of"
        row = [
            label,
            f"{item['top_n_hits']} {of} {item['denominator']}",
            average,
            "<br>".join(changes) or _DASH,
        ]
        if depth > 3:
            row.insert(2, f"{item['top_3_hits']} {of} {item['denominator']}")
        rows.append(row)
    if not rows or not data["clusters"]:
        return "Замеров нет." if ru else "No measurements."
    caption = (
        "В знаменателе только полные замеры."
        if ru
        else "The denominator includes complete measurements only."
    )
    return f"{_table(headers, rows)}\n\n{caption}"


def _position(rank: int | None, ru: bool) -> str:
    if rank is None:
        return "позиция не наблюдалась" if ru else "no observed rank"
    return f"позиция {rank}" if ru else f"rank {rank}"


def _rival(pair: dict, ru: bool) -> str:
    roles = ", ".join(_ROLES[role][ru] for role in pair["roles"])
    return f"{_text(pair['rival_url'])} · {_position(pair['rival_rank'], ru)} · {roles}"


def _selection(cluster: dict, ru: bool) -> str:
    if cluster["own_selection"] == "best_own_result":
        return (
            "Для сравнения выбрана лучшая наблюдаемая страница сайта."
            if ru
            else "The highest-ranking observed page from the site was selected for comparison."
        )
    if cluster["serp"]["complete"]:
        depth = cluster["serp"]["depth"]
        return (
            f"Сайт не найден в первых {depth} результатах. Для сравнения выбрана целевая страница головной фразы из ядра."
            if ru
            else f"The site was not found in the top {depth}. The target page for the head query was taken from the keyword list for comparison."
        )
    return (
        "Сайт в проверенных результатах не встретился. Для сравнения взята целевая страница из ядра."
        if ru
        else "The site was not seen in the checked results. The comparison uses the target page from the keyword list."
    )


def _demand(head: dict, region: str, ru: bool) -> str:
    facts = [
        f"Частотность головной фразы {head['frequency']}"
        if ru
        else f"Head query frequency {head['frequency']}"
    ]
    if head["measurement_date"]:
        date = _text(head["measurement_date"])
        facts.append(f"дата замера {date}" if ru else f"measured {date}")
    regions = head["measurement_regions"]
    if regions:
        codes = ", ".join(map(_text, regions))
        facts.append(f"регионы спроса {codes}" if ru else f"demand regions {codes}")
    note = " · ".join(facts) + "."
    if regions and set(regions) != {region}:
        note += (
            " Регион выдачи отличается от регионов замера спроса."
            if ru
            else " The search region differs from the demand measurement regions."
        )
    return note


def _pair_analysis(pair: dict, ru: bool) -> str:
    text = [_rival(pair, ru)]
    if skipped := _skips(pair, ru):
        label = "Разбор пропущен" if ru else "Comparison skipped"
        text.append(f"{label} · {', '.join(skipped)}.")
    elif verdict := pair["verdict"]:
        label = _VERDICTS[verdict["verdict"]][ru]
        evidence = _text(verdict["evidence"])
        text.append(f"{label} {evidence}".rstrip())
    return "\n\n".join(text)


def _pairs(data: dict, ru: bool) -> str:
    if not data["clusters"]:
        return "Проверенных кластеров нет." if ru else "No clusters were checked."
    competitor_status = {
        "not_configured": ("The competitor list is empty.", "Список конкурентов пуст."),
        "absent": (
            "No listed competitor appeared in the complete measurement.",
            "Заданные конкуренты в полной выдаче не встретились.",
        ),
        "unconfirmed": (
            "No listed competitor appeared in the checked results.",
            "Заданные конкуренты в проверенной части выдачи не встретились.",
        ),
    }
    blocks = []
    for cluster in data["clusters"]:
        head = cluster["head"]
        block = [
            f"### {_text(head['cluster_name'])} · {_text(head['query'])}",
            _demand(head, data["region"], ru),
            _coverage(cluster["serp"], ru),
            _selection(cluster, ru),
        ]
        target = "Целевая страница" if ru else "Target page"
        own = "Выбранная страница" if ru else "Selected page"
        block.append(
            f"{target} · {_text(head['target_page'])} · {_position(cluster['target_rank'], ru)}  \n{own} · {_text(cluster['own_url'])} · {_position(cluster['own_rank'], ru)}"
        )
        if own_results := cluster["own_results"]:
            results = [
                f"{_position(item['rank'], ru)} · {_text(item['url'])}"
                for item in own_results
            ]
            block.append("\n".join(f"- {item}" for item in results))
        if cluster["competitor_status"] in competitor_status:
            block.append(competitor_status[cluster["competitor_status"]][ru])
        if cluster["leader_status"] == "absent":
            block.append(
                "Чужих страниц в полной выдаче нет."
                if ru
                else "There are no rival pages in the complete measurement."
            )
        if cluster["leader_status"] == "unconfirmed":
            block.append(
                "Чужих страниц в проверенной части выдачи нет."
                if ru
                else "No rival page appeared in the checked results."
            )
        block.extend(_pair_analysis(pair, ru) for pair in cluster["pairs"])
        verdicts = [pair["verdict"] for pair in cluster["pairs"] if pair["verdict"]]
        if verdicts and all(
            verdict["verdict"] == "no_material_difference" for verdict in verdicts
        ):
            block.append(
                "По доступным сравнениям обоснованных действий для этого запроса нет."
                if ru
                else "The available comparisons support no changes for this query."
            )
        blocks.append("\n\n".join(block))
    return "\n\n".join(blocks)


def _findings(data: dict, severity: str) -> list[tuple[dict, dict, dict | None]]:
    rows = []
    for cluster in data["clusters"]:
        pairs = {pair["id"]: pair for pair in cluster["pairs"]}
        rows.extend(
            (cluster, finding, pairs.get(finding["pair_id"]))
            for finding in cluster["findings"]
            if finding["severity"] == severity
        )
    rows.sort(key=lambda item: -item[0]["head"]["frequency"])
    return rows


def _finding_section(findings: list[tuple[dict, dict, dict | None]], ru: bool) -> str:
    if not findings:
        return "Находок нет." if ru else "No findings."
    blocks = []
    for cluster, finding, pair in findings:
        head = cluster["head"]
        kind = finding["kind"]
        if kind == "absent":
            evidence = _selection(cluster, ru)
        elif kind == "behind":
            gap = finding["gap"]
            evidence = f"Отставание на {gap} поз." if ru else f"Rank gap: {gap}."
        else:
            evidence = _text(finding["evidence"])
        title = f"### {_text(head['query'])} · `{kind}`"
        facts = f"{_text(cluster['own_url'])} · {_position(cluster['own_rank'], ru)}"
        if pair is not None:
            facts += f"  \n{_rival(pair, ru)}"
        frequency = (
            f"Частотность {head['frequency']}"
            if ru
            else f"Frequency {head['frequency']}"
        )
        blocks.append(f"{title}\n\n{frequency} · {facts}\n\n{evidence}")
    return "\n\n".join(blocks)


def _actions(
    findings: list[tuple[dict, dict, dict | None]], data: dict, ru: bool
) -> str:
    actions = {}
    for cluster, finding, pair in findings:
        if (
            pair is None
            or finding["kind"] not in {"mismatch", "thin"}
            or not finding.get("action")
        ):
            continue
        action = finding["action"].strip()
        key = (cluster["own_url"], action)
        query = _text(cluster["head"]["query"])
        _, queries, evidence = actions.setdefault(key, (finding["severity"], [], []))
        if query not in queries:
            queries.append(query)
        evidence.append(f"{query} · {_rival(pair, ru)} · {_text(finding['evidence'])}")
    if not actions:
        if any(
            pair["verdict"] for cluster in data["clusters"] for pair in cluster["pairs"]
        ):
            return (
                "Доступные сравнения не дали основания для правок. Обоснованных действий нет."
                if ru
                else "The available comparisons did not establish a case for changes. No changes are warranted."
            )
        return (
            "Обоснованных действий нет. Сравнения страниц недоступны."
            if ru
            else "No changes are warranted. No page comparisons were available."
        )
    headers = (
        ["Уровень", "Адрес", "Действие", "Запросы", "Подтверждающие пары"]
        if ru
        else ["Level", "URL", "Action", "Queries", "Supporting pairs"]
    )
    levels = {
        "important": "Важное" if ru else "Important",
        "minor": "Желательное" if ru else "Secondary",
    }
    rows = [
        [
            levels[severity],
            _text(url),
            _text(action),
            "<br>".join(queries),
            "<br>".join(evidence),
        ]
        for (url, action), (severity, queries, evidence) in actions.items()
    ]
    return _table(headers, rows)


def render_report(data: dict, template: str) -> str:
    """Render the template section for the selected language using facts from one run."""
    ru = data["language"] == "ru"
    en_template, ru_template = template.split("<!-- ru -->", 1)
    body = ru_template if ru else en_template.split("<!-- en -->", 1)[1]
    important, minor = (
        _findings(data, severity) for severity in ("important", "minor")
    )
    return (
        body.strip().format(
            site=_text(data["site"]),
            overview=_overview(data, ru),
            visibility=_visibility(data, ru),
            important=_finding_section(important, ru),
            minor=_finding_section(minor, ru),
            pairs=_pairs(data, ru),
            actions=_actions(important + minor, data, ru),
        )
        + "\n"
    )
