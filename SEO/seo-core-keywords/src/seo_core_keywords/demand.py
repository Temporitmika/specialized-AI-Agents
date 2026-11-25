"""Measure seed phrases, collect expansions, and record skips before selection."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from typing import Literal

from .core import Measurement, phrase_key, region_codes
from .wordstat import QuotaExhausted, Wordstat, WordstatError

Reason = Literal[
    "measured",
    "zero",
    "no_value",
    "below_minimum",
    "error",
    "quota_skipped",
    "candidate_limit",
    "invalid_phrase",
]


@dataclass(frozen=True)
class DemandCheck:
    """Record a measurement or exclusion and the pages that suggested the seed."""

    query: str
    pages: tuple[str, ...]
    reason: Reason
    measurement: Measurement | None = None
    found_via: str | None = None
    error_code: str | None = None
    has_positive_expansion: bool = False
    has_unmeasured_expansion: bool = False


@dataclass(frozen=True)
class Candidate:
    """A phrase in its original spelling and one complete observation for the author."""

    query: str
    measurement: Measurement
    source: Literal["hypothesis", "expand"]
    found_via: str | None = None
    pages: tuple[str, ...] = ()


@dataclass(frozen=True)
class DemandResult:
    """Seed query outcomes and unique candidate phrases before selection."""

    candidates: tuple[Candidate, ...]
    checks: tuple[DemandCheck, ...]
    skipped: tuple[DemandCheck, ...]
    quota_exhausted: bool


def _measured(
    query: str,
    pages: tuple[str, ...],
    value: int | None,
    day: date,
    regions: tuple[str, ...],
    method: str,
    minimum: int,
    parent: str | None = None,
) -> DemandCheck:
    reason: Reason = "measured"
    if not query.strip() or len(query) > 400:
        reason = "invalid_phrase"
    elif value is None:
        reason = "no_value"
    elif value == 0:
        reason = "zero"
    elif value < minimum:
        reason = "below_minimum"
    measurement = Measurement(value=value, date=day, regions=regions, method=method)
    return DemandCheck(query, pages, reason, measurement, parent)


def _rank(check: DemandCheck) -> tuple[bool, bool, int]:
    value = check.measurement.value if check.measurement is not None else None
    # Ties keep the first observation in crawl order.
    return value is not None, check.found_via is None, -1 if value is None else value


def collect_demand(
    hypotheses: Mapping[str, Sequence[str]],
    wordstat: Wordstat,
    *,
    region: int | str,
    today: date | None = None,
    min_demand: int = 1,
    num_phrases: int = 150,
    candidate_limit: int = 300,
) -> DemandResult:
    """Measure each seed phrase once for the selected region.

    Prefer a numeric totalCount when observations overlap. For an expansion,
    keep the largest individual count. Fill the candidate limit with seeds
    first, then expansions in the order received.
    """
    if type(min_demand) is not int or min_demand < 1:
        raise ValueError("Minimum demand must be a positive integer")
    if type(candidate_limit) is not int or candidate_limit < 0:
        raise ValueError("The candidate limit must be a nonnegative integer")
    if type(num_phrases) is not int or not 1 <= num_phrases <= 2000:
        raise ValueError("Wordstat response size must be between 1 and 2000")
    regions = region_codes((region,))
    seeds: dict[str, tuple[str, list[str]]] = {}
    for page, phrases in hypotheses.items():
        for query in phrases:
            _, pages = seeds.setdefault(phrase_key(query), (query, []))
            if page not in pages:
                pages.append(page)

    checks: list[DemandCheck] = []
    expansions: list[DemandCheck] = []
    quota_code = None
    for query, urls in seeds.values():
        pages = tuple(urls)
        if not query.strip() or len(query) > 400:
            checks.append(DemandCheck(query, pages, "invalid_phrase"))
            continue
        if quota_code is not None:
            checks.append(
                DemandCheck(query, pages, "quota_skipped", error_code=quota_code)
            )
            continue
        try:
            result = wordstat.get_top(query, regions, num_phrases)
        except QuotaExhausted as error:
            quota_code = error.code
            checks.append(
                DemandCheck(query, pages, "quota_skipped", error_code=quota_code)
            )
            continue
        except WordstatError as error:
            checks.append(DemandCheck(query, pages, "error", error_code=error.code))
            continue

        day = today or datetime.now(UTC).date()
        own_check = _measured(
            query,
            pages,
            result.total_count,
            day,
            regions,
            "get_top.totalCount",
            min_demand,
        )
        has_positive_expansion = False
        has_unmeasured_expansion = False
        seed_key = phrase_key(query)
        for method, rows in (
            ("get_top.results.count", result.results),
            ("get_top.associations.count", result.associations),
        ):
            for row in rows:
                if phrase_key(row.phrase) == seed_key:
                    continue
                if row.count is None:
                    has_unmeasured_expansion = True
                elif row.count > 0:
                    has_positive_expansion = True
                expansions.append(
                    _measured(
                        row.phrase,
                        pages,
                        row.count,
                        day,
                        regions,
                        method,
                        min_demand,
                        query,
                    )
                )
        # After deduplication, an expansion may belong only to another service.
        checks.append(
            replace(
                own_check,
                has_positive_expansion=has_positive_expansion,
                has_unmeasured_expansion=has_unmeasured_expansion,
            )
        )

    best: dict[str, DemandCheck] = {}
    for observation in (*checks, *expansions):
        key = phrase_key(observation.query)
        previous = best.get(key)
        if previous is None or _rank(observation) > _rank(previous):
            best[key] = observation

    candidates: list[Candidate] = []
    skipped: list[DemandCheck] = []
    for check in best.values():
        if check.reason != "measured":
            skipped.append(check)
        elif len(candidates) >= candidate_limit:
            skipped.append(replace(check, reason="candidate_limit"))
        else:
            assert check.measurement is not None
            candidates.append(
                Candidate(
                    check.query,
                    check.measurement,
                    "expand" if check.found_via else "hypothesis",
                    check.found_via,
                    check.pages,
                )
            )
    return DemandResult(
        tuple(candidates), tuple(checks), tuple(skipped), quota_code is not None
    )
