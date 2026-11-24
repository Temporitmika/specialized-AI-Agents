"""Validate a keyword list and select head queries without modifying the input."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date as Date
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urljoin, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)


def phrase_key(phrase: str) -> str:
    """Normalize case and whitespace for query comparisons."""
    return " ".join(phrase.lower().split())


def host_of(value: str) -> str:
    """Return the lowercase host without its trailing dot or www prefix."""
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
    """Check for an absolute HTTP(S) URL with a host and no credentials."""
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


def _region_codes(regions: Sequence[int | str]) -> tuple[str, ...]:
    if not isinstance(regions, (list, tuple)) or not regions:
        raise ValueError("Provide a nonempty sequence of region codes")
    codes = tuple(str(region) for region in regions)
    if any(not code.isascii() or not code.isdecimal() for code in codes):
        raise ValueError("Region codes must be numeric")
    return codes


def _nonblank(text: str) -> str:
    if not text.strip():
        raise ValueError("Text must contain a non-whitespace character")
    return text


_Nonblank = Annotated[str, AfterValidator(_nonblank)]
_Count = Annotated[int, Field(ge=0)]
_Status = Literal["active", "watch", "excluded"]


class Measurement(BaseModel):
    """Store a query frequency and the known measurement conditions."""

    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    value: _Count | None
    date: Date | None = None
    regions: tuple[str, ...] | None = None
    method: _Nonblank | None = None

    @field_validator("regions", mode="before")
    @classmethod
    def _validate_regions(
        cls, value: Sequence[int | str] | None
    ) -> tuple[str, ...] | None:
        return None if value is None else _region_codes(value)


class CoreEntry(BaseModel):
    """Keep the original query text and its required target URL on the site."""

    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    query: _Nonblank
    cluster_id: _Nonblank | None = None
    cluster_name: _Nonblank | None = None
    status: _Status
    source: _Nonblank
    found_via: _Nonblank | None = None
    measurement: Measurement | None = None
    frequency_baseline: Measurement | None = None
    zero_streak: _Count = 0
    null_streak: _Count = 0
    target_page: str
    added_at: Date | None = None
    excluded_at: Date | None = None

    @field_validator("target_page")
    @classmethod
    def _validate_target(cls, value: str, info: ValidationInfo) -> str:
        site = (info.context or {}).get("site")
        if site and value.startswith("/") and not value.startswith("//"):
            if not _url_text_valid(value):
                raise ValueError("Enter a valid path relative to the site root")
            value = urljoin(site, value)
        if not http_url(value):
            raise ValueError("Enter an HTTP(S) site URL or a path relative to its root")
        if site and host_of(value) != host_of(site):
            raise ValueError("The URL points to a different domain")
        return value

    @model_validator(mode="after")
    def _validate_entry(self) -> Self:
        if (self.cluster_id is None) != (self.cluster_name is None) or (
            self.status != "excluded" and self.cluster_id is None
        ):
            raise ValueError("A cluster requires both cluster_id and cluster_name")
        if self.source == "expand" and self.found_via is None:
            raise ValueError("An expanded query requires its source query in found_via")
        if self.status == "watch":
            if self.frequency_baseline is None or self.frequency_baseline.value is None:
                raise ValueError("A watched query requires a numeric frequency baseline")
        elif self.frequency_baseline is not None:
            raise ValueError("Only watched queries can have a frequency baseline")
        return self


@dataclass(frozen=True)
class HeadQuery:
    """Record the selected query, its target URL and measurement conditions."""

    cluster_id: str
    cluster_name: str
    query: str
    target_page: str
    frequency: int
    measurement_date: str | None
    measurement_regions: tuple[str, ...] | None


_CORE = TypeAdapter(tuple[CoreEntry, ...])


def _validate_entries(entries: tuple[CoreEntry, ...]) -> None:
    phrases: dict[str, int] = {}
    clusters: dict[str, tuple[str, int]] = {}
    for position, entry in enumerate(entries, start=1):
        key = phrase_key(entry.query)
        if key in phrases:
            raise ValueError(f"Duplicate queries in records {phrases[key]} and {position}")
        phrases[key] = position
        if entry.cluster_id is None or entry.cluster_name is None:
            continue
        name, first_position = clusters.setdefault(
            entry.cluster_id, (entry.cluster_name, position)
        )
        if name != entry.cluster_name:
            raise ValueError(
                f"Conflicting names for cluster {entry.cluster_id!r} in records "
                f"{first_position} and {position}"
            )
    if all(entry.status == "excluded" for entry in entries):
        raise ValueError("The keyword list requires at least one non-excluded query")


def read_core(path: Path, site: str) -> tuple[CoreEntry, ...]:
    """Read the JSON in file order and report validation errors for all invalid entries."""
    if not http_url(site):
        raise ValueError("Enter an absolute HTTP(S) URL for the site")
    try:
        entries = _CORE.validate_json(path.read_bytes(), context={"site": site})
    except ValidationError as error:
        diagnostics = []
        for issue in error.errors(
            include_url=False, include_context=False, include_input=False
        ):
            location = issue["loc"]
            position = location[0] if location else None
            record = f"Record {position + 1}" if isinstance(position, int) else "Keyword list"
            field = ".".join(map(str, location[1:]))
            message = issue["msg"].removeprefix("Value error, ")
            if field == "target_page" and issue["type"] in {"missing", "string_type"}:
                message = "Enter an HTTP(S) site URL or a path relative to its root"
            label = f"{record} ({field})" if field else record
            diagnostics.append(f"{label} — {message}")
        raise ValueError("\n".join(diagnostics)) from None
    _validate_entries(entries)
    return entries


def select_heads(entries: Sequence[CoreEntry], max_per_run: int) -> list[HeadQuery]:
    """Select the highest frequency per cluster, breaking ties by input order."""
    heads: dict[str, HeadQuery] = {}
    for entry in entries:
        measurement = entry.measurement
        if (
            entry.status != "active"
            or entry.cluster_id is None
            or entry.cluster_name is None
            or measurement is None
            or measurement.value is None
        ):
            continue
        previous = heads.get(entry.cluster_id)
        if previous is None or measurement.value > previous.frequency:
            heads[entry.cluster_id] = HeadQuery(
                cluster_id=entry.cluster_id,
                cluster_name=entry.cluster_name,
                query=entry.query,
                target_page=entry.target_page,
                frequency=measurement.value,
                measurement_date=measurement.date.isoformat()
                if measurement.date
                else None,
                measurement_regions=measurement.regions,
            )
    return sorted(heads.values(), key=lambda item: (-item.frequency, item.cluster_id))[
        :max_per_run
    ]
