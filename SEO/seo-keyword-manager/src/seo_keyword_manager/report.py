"""Build an English or Russian report from the results and the author's explanation."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from html import escape
from typing import Literal

from .changes import CoreChanges
from .core import CoreEntry, CoreSnapshot, Measurement
from .demand import DemandCheck, DemandResult, DemandSettings
from .model_schemas import Critique, Decisions

_LABELS = {
    "title": ("Keyword core", "Семантическое ядро"),
    "summary": ("Run summary", "Итог прогона"),
    "calculated": (
        "The report shows the calculated state of the core.",
        "Отчёт показывает рассчитанное состояние ядра.",
    ),
    "quota_block": (
        "The Wordstat quota was exhausted. Selection and application were skipped.",
        "Квота Wordstat исчерпана. Отбор и применение пропущены.",
    ),
    "review_block": (
        "The current decisions lack critic approval. The core will stay unchanged.",
        "У текущих решений нет одобрения критика. Рабочее ядро сохранится.",
    ),
    "measurement_block": (
        "Wordstat returned no usable responses. The core will stay unchanged.",
        "Wordstat не дал пригодных ответов. Рабочее ядро сохранится.",
    ),
    "totals": (
        (
            "Working phrases {before} → {after} · added {added} · excluded {excluded}"
            " · seeds measured {measured} of {seeds}"
        ),
        (
            "Рабочих фраз {before} → {after} · добавлено {added} · исключено {excluded}"
            " · измерено семян {measured} из {seeds}"
        ),
    ),
    "regions": ("Regions", "Регионы"),
    "seed_measurements": ("Seed measurements", "Замеры семян"),
    "added": ("Added phrases", "Добавленные фразы"),
    "status_changes": ("Status changes", "Смены статуса"),
    "hypotheses": ("Coverage gaps and hypotheses", "Пробелы и гипотезы"),
    "new_clusters": ("New clusters", "Новые кластеры"),
    "rejections": ("Substantial rejections", "Существенные отказы"),
    "review_findings": ("Outstanding review findings", "Неснятые замечания критика"),
    "clusters": ("Core clusters", "Кластеры ядра"),
    "none": ("None.", "Нет."),
    "review_unavailable": ("Review unavailable.", "Рецензия недоступна."),
    "phrase": ("Phrase", "Фраза"),
    "previous": ("Previous measurement", "Прежний замер"),
    "current": ("Current measurement", "Текущий замер"),
    "outcome": ("Outcome", "Исход"),
    "movement": ("Movement", "Движение"),
    "cluster": ("Cluster ID", "Идентификатор кластера"),
    "name": ("Name", "Название"),
    "frequency": ("Measurement", "Замер"),
    "reason": ("Reason", "Основание"),
    "status": ("Previous → new", "Было → стало"),
    "gap": ("Coverage gap", "Пробел в охвате"),
    "accepted_into_core": ("Accepted into the core", "Принята в ядро"),
    "phrases": ("Phrases", "Фразы"),
    "record": ("Record", "Запись"),
    "finding": ("Finding", "Замечание"),
    "head": ("Head phrase", "Головная фраза"),
    "working": ("Working phrases", "Рабочих фраз"),
    "yes": ("Yes", "Да"),
    "no": ("No", "Нет"),
    "measured": ("Measured", "Измерено"),
    "no_value": ("No value returned", "Значение отсутствует"),
    "error": ("Request failed", "Ошибка запроса"),
    "quota_exhausted": ("Quota exhausted", "Квота исчерпана"),
    "quota_skipped": ("Skipped due to quota", "Пропущено из-за квоты"),
    "confirmed": ("Demand confirmed", "Спрос подтверждён"),
    "unconfirmed": ("Demand below threshold", "Спрос ниже порога"),
    "no_previous": ("No numeric baseline", "Нет числовой базы"),
    "incomparable": (
        "Measurement conditions differ or are unknown",
        "Условия замеров различаются или неизвестны",
    ),
    "emerged": ("Demand reached the threshold", "Спрос достиг порога"),
    "active": ("Active", "Активна"),
    "watch": ("Watch", "Наблюдение"),
    "excluded": ("Excluded", "Исключена"),
    "low_streak": (
        "Repeated measurements below threshold",
        "Серия замеров ниже порога",
    ),
    "recovered": ("Frequency recovered", "Частотность восстановилась"),
    "unconfirmed_hypothesis": ("Demand below threshold", "Спрос ниже порога"),
}

_BLOCK = re.compile(
    r"^(?: {4}\S|\t\S|\s*(?:#{1,6}(?:\s|$)|[|>]|`{3}|~{3}|[-+*]\s|\d+[.)]\s|[-=*]+\s*$))"
)
_INLINE = re.compile(r"([\\|`*_[\]])")


def _cell(value: object) -> str:
    if value is None:
        return "—"
    return (
        _INLINE.sub(r"\\\1", escape(str(value), quote=False))
        .replace("\r\n", "\n")
        .replace("\n", "<br>")
        .replace("\r", "<br>")
    )


def _measurement(measurement: Measurement | None) -> dict | None:
    if measurement is None:
        return None
    return measurement.model_dump(
        mode="json", include={"value", "date", "regions", "method"}
    )


def _measurement_text(measurement: dict | None) -> str | None:
    if measurement is None:
        return None
    value = measurement["value"] if measurement["value"] is not None else "null"
    return f"{value} ({measurement['date']})"


def _check_data(check: DemandCheck) -> dict:
    return {
        "phrase": check.phrase,
        "outcome": check.outcome,
        "measurement": _measurement(check.measurement),
        "error_code": check.error_code,
    }


def _clusters(entries: tuple[CoreEntry, ...]) -> list[dict]:
    working: dict[str, list[CoreEntry]] = {}
    for entry in entries:
        if entry.status != "excluded" and entry.cluster_id is not None:
            working.setdefault(entry.cluster_id, []).append(entry)

    clusters = []
    for cluster_id, members in working.items():
        measured = [
            (entry.measurement.value, entry)
            for entry in members
            if entry.status == "active"
            and entry.measurement is not None
            and entry.measurement.value is not None
        ]
        best = max(measured, key=lambda item: item[0], default=None)
        head = best[1] if best is not None else None
        clusters.append(
            {
                "cluster_id": cluster_id,
                "cluster_name": members[0].cluster_name,
                "head": head.query if head is not None else None,
                "measurement": _measurement(head.measurement)
                if head is not None
                else None,
                "working_phrases": len(members),
            }
        )
    return clusters


@dataclass(frozen=True)
class ReportDraft:
    """Hold the facts shared by the author request and the final report."""

    model_data: dict

    def render(self, explanation: str) -> str:
        """Insert the explanation and build each table from the calculated results."""
        paragraphs = explanation.strip().splitlines()
        if not paragraphs or any(_BLOCK.match(line) for line in paragraphs):
            raise ValueError("Пояснение отчёта должно состоять из обычных абзацев")
        data = self.model_data
        language_index = ("en", "ru").index(data["language"])

        def label(key: str) -> str:
            return _LABELS[key][language_index]

        def table(
            heading: str,
            columns: Sequence[str],
            rows: Iterable[Sequence[object]],
            empty: str = "none",
        ) -> str:
            lines = ["| " + " | ".join(map(_cell, row)) + " |" for row in rows]
            if not lines:
                return f"## {label(heading)}\n\n{label(empty)}"
            header = "| " + " | ".join(map(label, columns)) + " |"
            separator = "| " + " | ".join(["---"] * len(columns)) + " |"
            return "\n".join([f"## {label(heading)}", "", header, separator, *lines])

        def movement(item: dict) -> str | None:
            comparison = item["comparison"]
            if comparison in {"no_previous", "incomparable", "emerged"}:
                return label(comparison)
            if item["significant"] and item["percent"] is not None:
                return f"{item['percent']:+.6g}%"
            return None

        def hypothesis_outcome(item: dict) -> str:
            if item["confirmed"] is None:
                return label(item["outcome"])
            return label("confirmed" if item["confirmed"] else "unconfirmed")

        site = _cell(data["site"])
        region_codes = ", ".join(data["regions"])
        totals = label("totals").format(**data["totals"])
        date_and_regions = f"{data['date']} · {label('regions')} {region_codes}"
        calculation = label("calculated")
        if data["application_block"] is not None:
            calculation += "\n\n" + label(data["application_block"])
        sections = [
            (
                f"# {label('title')} {site}\n\n"
                f"*{date_and_regions} · {totals}*\n\n{calculation}"
            ),
            f"## {label('summary')}\n\n"
            + "\n".join(_cell(line) for line in paragraphs),
            table(
                "seed_measurements",
                ("phrase", "previous", "current", "outcome", "movement"),
                (
                    (
                        item["phrase"],
                        _measurement_text(item["previous"]),
                        _measurement_text(item["measurement"]),
                        label(item["outcome"]),
                        movement(item),
                    )
                    for item in data["seeds"]
                ),
            ),
            table(
                "added",
                ("phrase", "cluster", "frequency", "reason"),
                (
                    (
                        item["phrase"],
                        item["cluster_id"],
                        _measurement_text(item["measurement"]),
                        item["reason"],
                    )
                    for item in data["added"]
                ),
            ),
            table(
                "status_changes",
                ("phrase", "status", "reason"),
                (
                    (
                        item["query"],
                        f"{label(item['previous']) if item['previous'] else '—'} → {label(item['status'])}",
                        item["reason"]
                        if item["cause"] == "author"
                        else label(item["cause"]),
                    )
                    for item in data["status_changes"]
                ),
            ),
            table(
                "hypotheses",
                ("gap", "phrase", "outcome", "frequency", "accepted_into_core"),
                (
                    (
                        item["gap"],
                        item["phrase"],
                        hypothesis_outcome(item),
                        _measurement_text(item["measurement"]),
                        label("yes" if item["accepted"] else "no"),
                    )
                    for item in data["hypotheses"]
                ),
            ),
            table(
                "new_clusters",
                ("cluster", "name", "phrases", "reason"),
                (
                    (
                        item["cluster_id"],
                        item["name"],
                        ", ".join(item["phrases"]),
                        item["reason"],
                    )
                    for item in data["new_clusters"]
                ),
            ),
            table(
                "rejections",
                ("phrase", "frequency", "reason"),
                (
                    (
                        item["phrase"],
                        _measurement_text(item["measurement"]),
                        item["reason"],
                    )
                    for item in data["rejections"]
                ),
            ),
            table(
                "review_findings",
                ("record", "finding"),
                (
                    (item["address"], item["note"])
                    for item in data["review_findings"] or ()
                ),
                "review_unavailable" if data["review_findings"] is None else "none",
            ),
            table(
                "clusters",
                ("cluster", "name", "head", "frequency", "working"),
                (
                    (
                        item["cluster_id"],
                        item["cluster_name"],
                        item["head"],
                        _measurement_text(item["measurement"]),
                        item["working_phrases"],
                    )
                    for item in data["clusters"]
                ),
            ),
        ]
        return "\n\n".join(sections) + "\n"


def prepare_report(
    *,
    site: str,
    today: date,
    snapshot: CoreSnapshot,
    demand: DemandResult,
    changes: CoreChanges,
    decisions: Decisions,
    critique: Critique | None,
    language: Literal["en", "ru"],
    settings: DemandSettings,
    application_block: Literal["quota_block", "review_block", "measurement_block"]
    | None = None,
) -> ReportDraft:
    """Assemble the report data in memory without writing the updated core."""
    entries = {entry.query: entry for entry in changes.entries}
    candidates = {candidate.phrase: candidate for candidate in demand.candidates}
    reasons = {decision.phrase: decision.reason for decision in decisions.candidates}
    accepted = {candidate.phrase for candidate in changes.accepted}
    return ReportDraft(
        {
            "language": language,
            "site": site,
            "date": today.isoformat(),
            "regions": list(settings.regions),
            "application_block": application_block,
            "quota_exhausted": demand.quota_exhausted,
            "totals": {
                "before": sum(entry.status != "excluded" for entry in snapshot.entries),
                "after": sum(entry.status != "excluded" for entry in changes.entries),
                "added": len(accepted),
                "excluded": sum(
                    change.status == "excluded" for change in changes.transitions
                ),
                "measured": sum(check.outcome == "measured" for check in demand.seeds),
                "seeds": len(demand.seeds),
            },
            "seeds": [
                {
                    **_check_data(change.check),
                    "previous": _measurement(change.previous),
                    "comparison": change.comparison,
                    "percent": change.percent if change.significant else None,
                    "significant": change.significant,
                }
                for change in changes.seed_changes
            ],
            "added": [
                {
                    "phrase": candidate.phrase,
                    "measurement": _measurement(candidate.measurement),
                    "cluster_id": entries[candidate.phrase].cluster_id,
                    "source": candidate.source,
                    "found_via": candidate.found_via,
                    "reason": reasons[candidate.phrase],
                }
                for candidate in changes.accepted
            ],
            "status_changes": [asdict(change) for change in changes.transitions],
            "hypotheses": [
                {
                    **_check_data(check),
                    "gap": check.gap,
                    "confirmed": check.confirmed,
                    "accepted": check.phrase in accepted,
                }
                for check in demand.hypotheses
            ],
            "new_clusters": [
                {
                    "cluster_id": entries[proposal.phrases[0]].cluster_id,
                    "name": proposal.name,
                    "phrases": proposal.phrases,
                    "reason": proposal.reason,
                }
                for proposal in decisions.clusters
                if proposal.phrases and proposal.phrases[0] in accepted
            ],
            "rejections": [
                {
                    **decision.model_dump(mode="json"),
                    "measurement": _measurement(
                        candidates[decision.phrase].measurement
                    ),
                }
                for decision in changes.rejected
                # Candidates already met the threshold when the list was built.
            ],
            "review_findings": (
                critique.model_dump(mode="json")["findings"]
                if critique is not None
                else None
            ),
            "clusters": _clusters(changes.entries),
        }
    )
