"""Build the initial keyword core and validate saved entries for both consumers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date as Date
from typing import TYPE_CHECKING, Annotated, Literal, Self
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

if TYPE_CHECKING:
    from .demand import Candidate
    from .model_schemas import PageFacts, Selection


def phrase_key(phrase: str) -> str:
    """Normalize case and whitespace for phrase comparisons."""
    return " ".join(phrase.lower().split())


def region_codes(regions: Sequence[int | str]) -> tuple[str, ...]:
    """Validate numeric region codes and preserve their input order."""
    if (
        not isinstance(regions, Sequence)
        or isinstance(regions, (str, bytes))
        or not regions
    ):
        raise ValueError("Provide a nonempty sequence of region codes")
    codes = tuple(str(region) for region in regions)
    if any(not code.isascii() or not code.isdecimal() for code in codes):
        raise ValueError("Region codes must be numeric")
    return codes


def host_of(value: str) -> str:
    """Return a host for comparison, ignoring a www prefix and trailing dot."""
    raw = value.strip()
    if raw and "//" not in raw:
        raw = "//" + raw
    try:
        host = (urlsplit(raw).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host.removeprefix("www.")


def _url_text_valid(value: str) -> bool:
    return not any(
        char.isspace() or ord(char) < 32 or char in "\\\x7f" for char in value
    )


def http_url(value: str) -> bool:
    """Check for an absolute HTTP(S) URL without embedded credentials."""
    if not _url_text_valid(value):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in {"http", "https"}
        and parts.hostname is not None
        and bool(host_of(value))
        and parts.username is None
        and not parts.netloc.endswith(":")
        and port != 0
    )


def _root_path(value: str) -> bool:
    return (
        value.startswith("/") and not value.startswith("//") and _url_text_valid(value)
    )


def _absolute_target(value: str, site: str) -> str:
    if _root_path(value):
        value = urljoin(site, value)
    if not http_url(value) or host_of(value) != host_of(site):
        raise ValueError(f"Целевая страница должна принадлежать сайту: {value!r}")
    return value


def _nonblank(text: str) -> str:
    if not text.strip():
        raise ValueError("Текст не должен быть пустым")
    return text


_Nonblank = Annotated[str, AfterValidator(_nonblank)]


class Measurement(BaseModel):
    """A phrase's own count and the conditions of a single observation."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    value: Annotated[int, Field(ge=0)] | None
    date: Date
    regions: tuple[str, ...] | None = None
    method: _Nonblank | None = None

    @field_validator("regions", mode="before")
    @classmethod
    def _validate_regions(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, (tuple, list)) or not all(
            isinstance(v, str) for v in value
        ):
            raise ValueError("Коды регионов в замере задаются строками")
        return region_codes(value)

    @field_validator("date", mode="before")
    @classmethod
    def _validate_date(cls, value: object) -> Date:
        if type(value) is Date:
            return value
        if isinstance(value, str):
            parsed = Date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        raise ValueError("Нужна календарная дата в формате ГГГГ-ММ-ДД")


class CoreEntry(BaseModel):
    """A validated entry in the initial keyword core."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    query: Annotated[_Nonblank, Field(max_length=400)]
    cluster_id: Annotated[str, Field(pattern=r"^К[1-9][0-9]*$")]
    cluster_name: _Nonblank
    status: Literal["active"]
    source: Literal["hypothesis", "expand"]
    found_via: _Nonblank | None = None
    measurement: Measurement
    target_page: str

    @model_validator(mode="after")
    def _validate_entry(self) -> Self:
        if not (_root_path(self.target_page) or http_url(self.target_page)):
            raise ValueError("Нужен HTTP(S)-адрес или путь от корня сайта")
        observed = self.measurement
        if observed.value is None or observed.value < 1:
            raise ValueError("Для принятой фразы нужен положительный замер")
        if len(observed.regions or ()) != 1:
            raise ValueError("Для первой сборки нужен один регион замера")
        if self.source == "hypothesis":
            if self.found_via is not None or observed.method != "get_top.totalCount":
                raise ValueError("Для гипотезы нужен её собственный totalCount")
        elif self.found_via is None or observed.method not in {
            "get_top.results.count",
            "get_top.associations.count",
        }:
            raise ValueError("Для расширения нужны исходная фраза и собственный count")
        return self


@dataclass(frozen=True)
class CoreSnapshot:
    """A nonempty site profile and validated entries in file order."""

    profile: str
    entries: tuple[CoreEntry, ...]

    def __post_init__(self) -> None:
        if not self.profile.strip():
            raise ValueError("Профиль сайта пуст")
        if not self.entries:
            raise ValueError("В ядре нужна хотя бы одна рабочая фраза")
        phrases: set[str] = set()
        clusters: dict[str, tuple[str, str]] = {}
        for entry in self.entries:
            key = phrase_key(entry.query)
            if key in phrases:
                raise ValueError(f"Фраза повторяется: {entry.query!r}")
            phrases.add(key)
            group = (entry.cluster_name, entry.target_page)
            if (
                entry.cluster_id not in clusters
                and entry.cluster_id != f"К{len(clusters) + 1}"
            ):
                raise ValueError(
                    "Нумерация кластеров должна начинаться с К1 и идти по порядку"
                )
            if clusters.setdefault(entry.cluster_id, group) != group:
                raise ValueError(
                    f"Разные названия или страницы кластера {entry.cluster_id}"
                )


_CORE = TypeAdapter(tuple[CoreEntry, ...])


def parse_inputs(profile: str, core: bytes) -> CoreSnapshot:
    """Read the site profile and validate the serialized array of entries."""
    return CoreSnapshot(profile, _CORE.validate_json(core))


def core_bytes(entries: Sequence[CoreEntry]) -> bytes:
    """Serialize entries with original spelling and stable order for tied counts."""
    rows = [entry.model_dump(mode="json", exclude_none=True) for entry in entries]
    return (json.dumps(rows, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def validate_saved_core(
    profile: str, data: bytes, expected: Sequence[CoreEntry]
) -> CoreSnapshot:
    """Compare saved entries with the version validated before review."""
    snapshot = parse_inputs(profile, data)
    if snapshot.entries != tuple(expected):
        raise ValueError("Сохранённое ядро расходится с проверенной версией")
    return snapshot


def build_core(
    selection: Selection,
    candidates: Sequence[Candidate],
    facts: Sequence[PageFacts],
    *,
    site: str,
    region: str | int,
) -> tuple[CoreEntry, ...]:
    """Check decision coverage and evidence, preserving approved cluster order."""
    if not http_url(site):
        raise ValueError("Нужен абсолютный HTTP(S)-адрес сайта")
    # The crawler returns an ASCII hostname even for a Cyrillic domain in the config.
    site = str(httpx.URL(site))
    site_url = urlsplit(site)
    run_regions = region_codes([region])
    candidates_by_key = {phrase_key(item.query): item for item in candidates}
    if len(candidates_by_key) != len(candidates):
        raise ValueError("Среди переданных кандидатов есть дубли")
    known_pages = {fact.url: fact for fact in facts}
    decided: set[str] = set()
    entries: list[CoreEntry] = []
    names: set[str] = set()

    def decide(query: str) -> str:
        key = phrase_key(query)
        if key not in candidates_by_key or key in decided:
            raise ValueError(f"Неизвестный кандидат или повтор решения: {query!r}")
        decided.add(key)
        return key

    for refusal in selection.refusals:
        _nonblank(refusal.reason)
        decide(refusal.query)
    for number, group in enumerate(selection.clusters, start=1):
        name = phrase_key(_nonblank(group.cluster_name))
        _nonblank(group.visitor_task)
        _nonblank(group.explanation)
        if name in names or not group.phrases:
            raise ValueError(
                f"Повтор названия или пустой кластер: {group.cluster_name!r}"
            )
        names.add(name)
        url = _absolute_target(group.target_page, site)
        if url not in known_pages:
            raise ValueError(f"Страница отсутствует среди прочитанных: {url!r}")
        quotes = [" ".join(quote.split()) for quote in known_pages[url].quotes]
        parts = urlsplit(url)
        target = url
        if (parts.scheme, parts.netloc) == (site_url.scheme, site_url.netloc):
            target = urlunsplit(
                ("", "", parts.path or "/", parts.query, parts.fragment)
            )
        cluster_entries: list[CoreEntry] = []
        for phrase in group.phrases:
            key = decide(phrase.query)
            quote = " ".join(_nonblank(phrase.quote).split())
            if not any(char.isalnum() for char in quote) or not any(
                quote in checked for checked in quotes
            ):
                raise ValueError(
                    f"Цитата не подтверждена на странице {url!r}: {phrase.query!r}"
                )
            candidate = candidates_by_key[key]
            if candidate.measurement.regions != run_regions:
                raise ValueError(
                    f"Регион замера отличается от региона запуска: {candidate.query!r}"
                )
            cluster_entries.append(
                CoreEntry(
                    query=candidate.query,
                    cluster_id=f"К{number}",
                    cluster_name=group.cluster_name,
                    status="active",
                    source=candidate.source,
                    found_via=candidate.found_via,
                    measurement=candidate.measurement,
                    target_page=target,
                )
            )
        # When counts match, the consumer picks the first phrase in file order.
        cluster_entries.sort(
            key=lambda item: (item.source != "hypothesis", phrase_key(item.query))
        )
        entries.extend(cluster_entries)
    missing = candidates_by_key.keys() - decided
    if missing:
        raise ValueError(
            "Отсутствует решение по кандидатам: " + ", ".join(sorted(missing))
        )

    return _CORE.validate_json(core_bytes(entries))
