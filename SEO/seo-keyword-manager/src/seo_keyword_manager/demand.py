"""Select seeds, measure demand with Wordstat, and build a shortlist of candidates."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import chain, islice, zip_longest
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .core import CoreEntry, CoreSnapshot, Measurement, phrase_key, region_codes
from .model_schemas import Hypotheses
from .wordstat import QuotaExhausted, Wordstat, WordstatError


class DemandSettings(BaseModel):
    """Set the regions, sample sizes, and demand thresholds for one run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    regions: tuple[str, ...] = Field(min_length=1, max_length=100)
    seed_limit: int = Field(default=70, strict=True, ge=1)
    candidate_limit: int = Field(default=20, strict=True, ge=0)
    num_phrases: int = Field(default=100, strict=True, ge=1, le=2000)
    min_count: int = Field(default=30, strict=True, ge=0)
    move_pct: float = Field(default=20, strict=True, gt=0, allow_inf_nan=False)
    borderline_factor: float = Field(default=3, strict=True, ge=1, allow_inf_nan=False)
    low_streak_limit: int = Field(default=3, strict=True, ge=1)

    @field_validator("regions", mode="before")
    @classmethod
    def _region_codes(cls, value: Sequence[int | str]) -> tuple[str, ...]:
        return region_codes(value)


@dataclass(frozen=True)
class DemandCheck:
    """Record one request's result or the reason no measurement is available."""

    phrase: str
    outcome: Literal[
        "measured", "no_value", "error", "quota_exhausted", "quota_skipped"
    ]
    gap: str | None = None
    measurement: Measurement | None = None
    confirmed: bool | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class Candidate:
    """Keep the best measurement for a candidate and the query that produced it."""

    phrase: str
    measurement: Measurement
    source: Literal["hypothesis", "expand"]
    found_via: str | None = None


@dataclass(frozen=True)
class DemandResult:
    """Collect all request outcomes and the shortlist for candidate selection."""

    seeds: tuple[DemandCheck, ...]
    hypotheses: tuple[DemandCheck, ...]
    candidates: tuple[Candidate, ...]
    quota_exhausted: bool


def _frequency(entry: CoreEntry) -> int:
    if entry.measurement is None or entry.measurement.value is None:
        return -1
    return entry.measurement.value


def pick_seeds(entries: Sequence[CoreEntry], limit: int) -> list[CoreEntry]:
    """Visit clusters by descending head phrase frequency, preserving the order of ties."""
    groups: dict[str, list[CoreEntry]] = {}
    for entry in entries:
        if entry.status != "excluded" and entry.cluster_id is not None:
            groups.setdefault(entry.cluster_id, []).append(entry)
    for members in groups.values():
        members.sort(key=_frequency, reverse=True)
    ordered = sorted(
        groups.values(), key=lambda members: _frequency(members[0]), reverse=True
    )
    seeds = (
        entry for cycle in zip_longest(*ordered) for entry in cycle if entry is not None
    )
    return list(islice(seeds, limit))


def _filter_candidates(
    candidates: Iterable[Candidate], core_keys: set[str], settings: DemandSettings
) -> tuple[Candidate, ...]:
    best: dict[str, tuple[int, Candidate]] = {}
    for candidate in candidates:
        key = phrase_key(candidate.phrase)
        value = candidate.measurement.value
        if key in core_keys or value is None or value < settings.min_count:
            continue
        previous = best.get(key)
        if previous is None or value > previous[0]:
            best[key] = (value, candidate)
    ordered = sorted(best.values(), key=lambda item: item[0], reverse=True)
    return tuple(candidate for _, candidate in ordered[: settings.candidate_limit])


def collect_demand(
    snapshot: CoreSnapshot,
    hypotheses: Hypotheses,
    wordstat: Wordstat,
    settings: DemandSettings,
    today: date,
) -> DemandResult:
    """Measure seeds and unique hypotheses until the quota is exhausted."""
    core_keys = {phrase_key(entry.query) for entry in snapshot.entries}
    requests: list[tuple[str, str | None]] = [
        (seed.query, None) for seed in pick_seeds(snapshot.entries, settings.seed_limit)
    ]
    seen = core_keys | {""}
    for gap in hypotheses.gaps:
        for phrase in gap.phrases:
            key = phrase_key(phrase)
            if key not in seen:
                requests.append((phrase, gap.gap))
                seen.add(key)

    seeds: list[DemandCheck] = []
    checked_hypotheses: list[DemandCheck] = []
    direct: list[Candidate] = []
    expanded: list[Candidate] = []
    quota_exhausted = False
    for phrase, gap in requests:
        outcomes = seeds if gap is None else checked_hypotheses
        if quota_exhausted:
            outcomes.append(DemandCheck(phrase, "quota_skipped", gap))
            continue
        if len(phrase) > 400:
            outcomes.append(
                DemandCheck(phrase, "error", gap, error_code="invalid_phrase")
            )
            continue
        try:
            result = wordstat.get_top(phrase, settings.regions, settings.num_phrases)
        except QuotaExhausted as error:
            quota_exhausted = True
            outcomes.append(
                DemandCheck(phrase, "quota_exhausted", gap, error_code=error.code)
            )
            continue
        except WordstatError as error:
            outcomes.append(DemandCheck(phrase, "error", gap, error_code=error.code))
            continue

        value = result.total_count
        measurement = Measurement(
            value=value,
            date=today,
            regions=settings.regions,
            method="get_top.totalCount",
        )
        confirmed = (
            value >= settings.min_count
            if gap is not None and value is not None
            else None
        )
        outcomes.append(
            DemandCheck(
                phrase,
                "no_value" if value is None else "measured",
                gap,
                measurement,
                confirmed,
            )
        )
        if confirmed:
            direct.append(Candidate(phrase, measurement, "hypothesis"))
        query_key = phrase_key(phrase)
        for group, matches in (
            ("results", result.results),
            ("associations", result.associations),
        ):
            for match in matches:
                if phrase_key(match.phrase) == query_key:
                    continue
                measured = Measurement(
                    value=match.count,
                    date=today,
                    regions=settings.regions,
                    method=f"get_top.{group}.count",
                )
                expanded.append(Candidate(match.phrase, measured, "expand", phrase))

    candidates = _filter_candidates(chain(direct, expanded), core_keys, settings)
    return DemandResult(
        tuple(seeds), tuple(checked_hypotheses), candidates, quota_exhausted
    )
