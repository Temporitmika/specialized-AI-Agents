"""Generate a site profile and competitor report in Markdown."""

import html
import re
from string import Template
from urllib.parse import quote

from competitor_finder.config import RunConfig
from competitor_finder.crawler import Page
from competitor_finder.inputs import http_url
from competitor_finder.model_schemas import Fact, Finalist, Profile


def _text(value: str) -> str:
    value = " ".join(value.split())
    value = html.escape(value, quote=True)
    escaped = re.sub(r"([\\`*{}\[\]()#_|~])", r"\\\1", value)
    return re.sub(
        r"^(\d{1,9}\.|[-+])(?=\s)", lambda m: m[0][:-1] + "\\" + m[0][-1], escaped
    )


def _link(url: str) -> str:
    if not http_url(url):
        return _text(url)
    return f"[{_text(url)}](<{quote(url, safe=':/%?#=&;@+$,~-._')}>)"


def _facts(facts: list[Fact]) -> list[str]:
    return [
        f"- {_text(fact.text)} — {_text(fact.quote)} ({_link(fact.url)})"
        for fact in facts
    ]


def _region(config: RunConfig) -> str:
    site = config.site
    if site.region_name:
        return f"{_text(site.region_name)} (код {site.region})"
    return site.region


def render_profile(
    config: RunConfig, profile: Profile | None, source_pages: list[Page]
) -> str:
    """Render the profile with evidence and fetched page URLs."""
    pages = [page for page in source_pages if page.reason is None and page.text.strip()]
    lines = [
        "# Профиль сайта",
        "",
        f"**Сайт:** {_link(config.site.url)}  ",
        f"**Регион поиска Яндекса:** {_region(config)}",
        "",
        "## Обследованный раздел",
        "",
        *(
            [f"- {_link(page.url)}" for page in pages]
            or ["Нет успешно прочитанных страниц."]
        ),
        "",
        "## Назначение сайта",
        "",
    ]
    purpose = [profile.purpose] if profile and profile.purpose else []
    lines.extend(
        _facts(purpose)
        or [_text(profile.reason) if profile and profile.reason else "Не определено."]
    )
    for title, facts in (
        ("Подтверждённые направления или темы", profile.directions if profile else []),
        ("Аудитория", profile.audience if profile else []),
        ("География по страницам", profile.geography if profile else []),
    ):
        lines.extend(["", f"## {title}", "", *(_facts(facts) or ["Не определено."])])
    return "\n".join(lines) + "\n"


def render_report(
    config: RunConfig,
    profile: Profile | None,
    finalists: list[Finalist],
    attempted: int,
    *,
    draft: bool,
    limitations: list[str],
) -> str:
    """Render the ordered list with evidence and search limitations."""
    entries = []
    for index, row in enumerate(finalists, 1):
        lines = [
            f"### {index}. {_text(row.name)} — {_text(row.domain)}",
            "",
            _text(row.situation),
            "",
        ]
        lines.extend(
            f"- {_text(item.quote)} — {_link(item.url)}" for item in row.evidence
        )
        entries.append("\n".join(lines))
    reasons = list(limitations)
    if len(finalists) < config.top_n and not reasons:
        reasons.append("Недостаточно подтверждённых конкурентов.")
    template = Template(
        (config.resources / "prompts/report-template.md").read_text(encoding="utf-8")
    )
    return template.substitute(
        status="**Черновик: проверка не завершена.**\n\n" if draft else "",
        site=_link(config.site.url),
        description=_text(profile.purpose.text)
        if profile and profile.purpose
        else "Не определено.",
        region=_region(config),
        requested=str(config.top_n),
        attempted=str(attempted),
        confirmed=str(len(finalists)),
        competitors="\n\n".join(entries) or "Подтверждённых конкурентов нет.",
        limitations="\n".join(f"- {_text(reason)}" for reason in reasons)
        or "Ограничения не указаны.",
    )
