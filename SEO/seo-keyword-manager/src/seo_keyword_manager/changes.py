"""Compare measurements and apply validated changes to a copy of the keyword core."""

import re
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from typing import Literal

from .core import CoreEntry, CoreSnapshot, Measurement, phrase_key
from .demand import Candidate, DemandCheck, DemandResult, DemandSettings
from .model_schemas import CandidateDecision, Decisions, SeedDecision

Status = Literal["active", "watch", "excluded"]
Cause = Literal["author", "low_streak", "recovered", "unconfirmed_hypothesis"]
Comparison = Literal[
    "unmeasured",
    "no_value",
    "no_previous",
    "incomparable",
    "below_threshold",
    "emerged",
    "comparable",
]


@dataclass(frozen=True)
class SeedChange:
    """Record the two measurements and the flags used for selection and reporting."""

    check: DemandCheck
    previous: Measurement | None
    comparison: Comparison
    percent: float | None = None
    significant: bool = False
    can_watch: bool = False


@dataclass(frozen=True)
class StatusChange:
    """Record a status transition and its cause."""

    query: str
    previous: Status | None
    status: Status
    cause: Cause
    reason: str | None = None


@dataclass(frozen=True)
class CoreChanges:
    """Store the resulting core, candidate decisions, and measurement results."""

    entries: tuple[CoreEntry, ...]
    accepted: tuple[Candidate, ...]
    rejected: tuple[CandidateDecision, ...]
    transitions: tuple[StatusChange, ...]
    seed_changes: tuple[SeedChange, ...]


def _same_conditions(previous: Measurement | None, current: Measurement) -> bool:
    return (
        previous is not None
        and previous.regions is not None
        and current.regions is not None
        and set(previous.regions) == set(current.regions)
        and previous.method is not None
        and previous.method == current.method
    )


def _compare(
    entry: CoreEntry, check: DemandCheck, settings: DemandSettings
) -> SeedChange:
    previous = entry.measurement
    current = check.measurement
    if current is None:
        return SeedChange(check, previous, "unmeasured")
    if current.value is None:
        return SeedChange(check, previous, "no_value")
    if previous is None or previous.value is None:
        return SeedChange(check, previous, "no_previous")
    if not _same_conditions(previous, current):
        return SeedChange(check, previous, "incomparable")
    if previous.value == 0 or previous.value < settings.min_count:
        if current.value > previous.value and current.value >= settings.min_count:
            return SeedChange(check, previous, "emerged", significant=True)
        return SeedChange(check, previous, "below_threshold")

    percent = Fraction((current.value - previous.value) * 100, previous.value)
    threshold = Fraction(str(settings.move_pct))
    watch_floor = settings.min_count * Fraction(str(settings.borderline_factor))
    return SeedChange(
        check,
        previous,
        "comparable",
        float(percent),
        abs(percent) >= threshold,
        entry.status == "active"
        and percent <= -threshold
        and previous.value >= watch_floor,
    )


def compare_seeds(
    snapshot: CoreSnapshot, demand: DemandResult, settings: DemandSettings
) -> tuple[SeedChange, ...]:
    """Check comparability and apply thresholds to unrounded percentage changes."""
    entries = {phrase_key(entry.query): entry for entry in snapshot.entries}
    return tuple(
        _compare(entries[phrase_key(check.phrase)], check, settings)
        for check in demand.seeds
    )


def _recovered(
    entry: CoreEntry, current: Measurement, settings: DemandSettings
) -> bool:
    baseline = entry.frequency_baseline
    if (
        entry.status != "watch"
        or baseline is None
        or baseline.value is None
        or current.value is None
        or not _same_conditions(baseline, current)
    ):
        return False
    return current.value * 100 >= baseline.value * (
        100 - Fraction(str(settings.move_pct))
    )


def _update_seed(
    entry: CoreEntry,
    change: SeedChange,
    decision: SeedDecision | None,
    settings: DemandSettings,
    today: date,
) -> tuple[CoreEntry, StatusChange | None]:
    current = change.check.measurement
    if current is None:
        return entry, None

    zero_streak = entry.zero_streak
    null_streak = entry.null_streak
    if not _same_conditions(entry.measurement, current):
        zero_streak = null_streak = 0
    low = current.value is not None and current.value < settings.min_count
    if current.value is None:
        null_streak += 1
    else:
        null_streak = 0
        zero_streak = zero_streak + 1 if low else 0

    transition = None
    if decision is not None and decision.status == "excluded":
        transition = StatusChange(
            entry.query, entry.status, "excluded", "author", decision.reason
        )
    elif low and zero_streak >= settings.low_streak_limit:
        transition = StatusChange(entry.query, entry.status, "excluded", "low_streak")
    elif _recovered(entry, current, settings):
        transition = StatusChange(entry.query, entry.status, "active", "recovered")
    elif decision is not None and decision.status == "watch" and change.can_watch:
        transition = StatusChange(
            entry.query, entry.status, "watch", "author", decision.reason
        )

    previous = entry.measurement
    measurement = (
        current
        if previous is None
        else previous.model_copy(update=current.model_dump())
    )
    updates = {
        "measurement": measurement,
        "zero_streak": zero_streak,
        "null_streak": null_streak,
    }
    if transition is not None:
        updates.update(
            status=transition.status,
            frequency_baseline=previous if transition.status == "watch" else None,
            excluded_at=today if transition.status == "excluded" else None,
        )
    return entry.model_copy(update=updates), transition


def _clusters(
    entries: tuple[CoreEntry, ...], decisions: Decisions
) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    existing = {
        entry.cluster_id: entry.cluster_name
        for entry in entries
        if entry.cluster_id is not None and entry.cluster_name is not None
    }
    numbered = (re.fullmatch(r"К([0-9]+)", cluster_id) for cluster_id in existing)
    last_number = max((int(match[1]) for match in numbered if match), default=0)
    assigned = {
        phrase_key(phrase): (f"К{number}", proposal.name)
        for number, proposal in enumerate(decisions.clusters, start=last_number + 1)
        for phrase in proposal.phrases
    }
    return existing, assigned


def apply_changes(
    snapshot: CoreSnapshot,
    demand: DemandResult,
    decisions: Decisions,
    settings: DemandSettings,
    today: date,
) -> CoreChanges:
    """Apply the latest validated decisions to a copy of the original entries."""
    entries = {
        phrase_key(entry.query): entry.model_copy(deep=True)
        for entry in snapshot.entries
    }
    seed_changes = compare_seeds(snapshot, demand, settings)
    if demand.quota_exhausted:
        return CoreChanges(tuple(entries.values()), (), (), (), seed_changes)

    transitions: list[StatusChange] = []
    seed_decisions = {phrase_key(item.phrase): item for item in decisions.seeds}
    for change in seed_changes:
        key = phrase_key(change.check.phrase)
        entries[key], transition = _update_seed(
            entries[key], change, seed_decisions.get(key), settings, today
        )
        if transition is not None:
            transitions.append(transition)

    existing, assigned = _clusters(snapshot.entries, decisions)
    accepted: list[Candidate] = []
    rejected: list[CandidateDecision] = []
    candidate_decisions = {
        phrase_key(item.phrase): item for item in decisions.candidates
    }
    for candidate in demand.candidates:
        key = phrase_key(candidate.phrase)
        decision = candidate_decisions[key]
        if decision.verdict == "reject":
            rejected.append(decision)
            continue
        cluster = assigned.get(key)
        if cluster is None:
            cluster = decision.cluster, existing[decision.cluster]
        entries[key] = CoreEntry(
            query=candidate.phrase,
            cluster_id=cluster[0],
            cluster_name=cluster[1],
            status="active",
            source=candidate.source,
            found_via=candidate.found_via,
            measurement=candidate.measurement.model_copy(deep=True),
            added_at=today,
        )
        accepted.append(candidate)

    for hypothesis in demand.hypotheses:
        key = phrase_key(hypothesis.phrase)
        if hypothesis.confirmed is False and key not in entries:
            entries[key] = CoreEntry(
                query=hypothesis.phrase,
                status="excluded",
                source="hypothesis",
                measurement=hypothesis.measurement,
                added_at=today,
                excluded_at=today,
            )
            transitions.append(
                StatusChange(
                    hypothesis.phrase, None, "excluded", "unconfirmed_hypothesis"
                )
            )
    return CoreChanges(
        tuple(entries.values()),
        tuple(accepted),
        tuple(rejected),
        tuple(transitions),
        seed_changes,
    )
