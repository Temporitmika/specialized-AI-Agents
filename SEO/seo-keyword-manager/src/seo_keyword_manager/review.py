"""Validate model responses against the data for the current run."""

from collections.abc import Iterable
from typing import Literal, TypeVar
from unicodedata import name

from .changes import SeedChange
from .core import CoreSnapshot, phrase_key
from .demand import Candidate
from .model_schemas import Critique, Decisions, Hypotheses

Language = Literal["en", "ru"]
_Item = TypeVar("_Item")


def _query_matches(phrase: str, language: Language) -> bool:
    # For short queries the script check catches only obvious language mismatches.
    scripts = {
        name(char, "OTHER").partition(" ")[0] for char in phrase if char.isalpha()
    }
    if language == "en":
        return scripts == {"LATIN"}
    return "CYRILLIC" in scripts and scripts <= {"CYRILLIC", "LATIN"}


def validate_hypotheses(
    answer: Hypotheses, snapshot: CoreSnapshot, limit: int, query_language: Language
) -> None:
    """Check hypothesis count, spelling, script and uniqueness across the core and response."""
    seen = {phrase_key(entry.query) for entry in snapshot.entries}
    gaps: set[str] = set()
    if sum(len(gap.phrases) for gap in answer.gaps) > limit:
        raise ValueError("Превышен предел гипотез")
    for gap in answer.gaps:
        gap_key = phrase_key(gap.gap)
        if not gap_key or gap_key in gaps or not gap.phrases:
            raise ValueError("Нужны разные пробелы охвата с пояснением и фразами")
        gaps.add(gap_key)
        for phrase in gap.phrases:
            key = phrase_key(phrase)
            if (
                key in seen
                or not _query_matches(phrase, query_language)
                or len(phrase) > 400
                or phrase != phrase.strip()
                or phrase != phrase.lower()
                or not phrase.isprintable()
                or any(char in phrase for char in '!+[]"')
            ):
                raise ValueError("Повторная или недопустимая гипотеза")
            seen.add(key)


def _exact_set(addresses: Iterable[str], allowed: Iterable[str]) -> set[str]:
    values = list(addresses)
    unique = set(values)
    if len(values) != len(unique) or not unique.issubset(allowed):
        raise ValueError("Повторный или посторонний адрес решения")
    return unique


def validate_decisions(
    decisions: Decisions,
    *,
    snapshot: CoreSnapshot,
    candidates: tuple[Candidate, ...],
    seed_changes: tuple[SeedChange, ...],
    query_language: Language,
    min_count: int,
) -> None:
    """Check selection coverage, references, new cluster membership and seed status changes."""
    pool = {candidate.phrase: candidate for candidate in candidates}
    if _exact_set((item.phrase for item in decisions.candidates), pool) != pool.keys():
        raise ValueError("Нужно ровно одно решение на каждого кандидата")

    existing = {entry.cluster_id for entry in snapshot.entries if entry.cluster_id}
    reserved = {phrase_key(cluster) for cluster in existing}
    assigned: dict[str, str] = {}
    for cluster in decisions.clusters:
        key = phrase_key(cluster.name)
        if not key or key in reserved or not cluster.reason.strip():
            raise ValueError("Имя и обоснование нового кластера должны быть однозначны")
        reserved.add(key)
        members = _exact_set(cluster.phrases, pool)
        if len(members) < 3 or assigned.keys() & members:
            raise ValueError("Новому кластеру нужны три или более отдельных кандидата")
        assigned.update(dict.fromkeys(members, cluster.name))

    for item in decisions.candidates:
        if not item.reason.strip():
            raise ValueError("У решения по кандидату отсутствует основание")
        proposal = assigned.get(item.phrase)
        if item.verdict == "reject":
            if item.cluster or proposal is not None:
                raise ValueError("Отклонённый кандидат не входит в кластер")
            continue
        if (proposal is not None and item.cluster != proposal) or (
            proposal is None and item.cluster not in existing
        ):
            raise ValueError("Принятый кандидат должен ссылаться на свой кластер")
        value = pool[item.phrase].measurement.value
        if (
            value is None
            or value < min_count
            or not _query_matches(item.phrase, query_language)
        ):
            raise ValueError("Принятая фраза не прошла проверку языка или частотности")

    eligible = {
        item.check.phrase: item
        for item in seed_changes
        if item.check.outcome == "measured"
        and item.check.measurement is not None
        and item.check.measurement.value is not None
    }
    _exact_set((item.phrase for item in decisions.seeds), eligible)
    status = {entry.query: entry.status for entry in snapshot.entries}
    for item in decisions.seeds:
        if not item.reason.strip() or not (
            (item.status == "watch" and eligible[item.phrase].can_watch)
            or (
                item.status == "excluded" and status[item.phrase] in {"active", "watch"}
            )
        ):
            raise ValueError("Недопустимый переход статуса семени")


def _index(decisions: Decisions) -> dict[str, dict]:
    return {
        "candidate": {item.phrase: item for item in decisions.candidates},
        "seed": {item.phrase: item for item in decisions.seeds},
        "cluster": {item.name: item for item in decisions.clusters},
    }


def validate_critique(critique: Critique, decisions: Decisions) -> None:
    """Check that each finding refers to a decision in the version under review."""
    records = _index(decisions)
    for finding in critique.findings:
        if finding.address not in records[finding.kind] or not finding.note.strip():
            raise ValueError("У замечания нет основания или адреса в текущих решениях")


def _changed(before: dict[str, _Item], after: dict[str, _Item]) -> set[str]:
    return {
        key for key in before.keys() | after.keys() if before.get(key) != after.get(key)
    }


def validate_revision(
    revised: Decisions, previous: Decisions, critique: Critique
) -> None:
    """Allow changes only to the decisions cited in the critique and their direct dependencies."""
    validate_critique(critique, previous)
    before = _index(previous)
    after = _index(revised)
    addressed = {kind: set() for kind in before}
    for finding in critique.findings:
        addressed[finding.kind].add(finding.address)

    allowed_candidates = addressed["candidate"].copy()
    for cluster, proposal in before["cluster"].items():
        members = set(proposal.phrases)
        departed = {
            phrase
            for phrase in members & addressed["candidate"]
            if after["candidate"][phrase].cluster != cluster
        }
        if cluster in addressed["cluster"] or (
            departed and len(members - departed) < 3 and cluster not in after["cluster"]
        ):
            allowed_candidates.update(members)

    for phrase in _changed(before["candidate"], after["candidate"]):
        if phrase in addressed["candidate"]:
            continue
        if (
            phrase not in allowed_candidates
            or before["candidate"][phrase].cluster == after["candidate"][phrase].cluster
        ):
            raise ValueError("Правка меняет кандидата вне области замечания")
    if _changed(before["seed"], after["seed"]) - addressed["seed"]:
        raise ValueError("Правка меняет статус вне области замечания")

    for cluster in _changed(before["cluster"], after["cluster"]):
        if cluster in addressed["cluster"]:
            continue
        old = before["cluster"].get(cluster)
        new = after["cluster"].get(cluster)
        old_members = set(old.phrases) if old is not None else set()
        new_members = set(new.phrases) if new is not None else set()
        if (
            not old_members ^ new_members
            or (old_members ^ new_members) - allowed_candidates
        ):
            raise ValueError("Правка меняет кластер вне области замечания")
        if old is not None and new is not None and old.reason != new.reason:
            raise ValueError("Правка меняет основание кластера вне области замечания")
