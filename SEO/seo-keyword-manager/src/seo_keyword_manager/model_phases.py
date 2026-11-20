"""Prepare author and critic requests, validate responses, and limit reviews."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Generic, Literal, TypeVar

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from .changes import SeedChange, compare_seeds
from .core import CoreEntry, CoreSnapshot, Measurement
from .demand import DemandResult, DemandSettings
from .model_schemas import Critique, Decisions, Hypotheses
from .openrouter import call_model
from .review import (
    Language,
    validate_critique,
    validate_decisions,
    validate_hypotheses,
    validate_revision,
)

if TYPE_CHECKING:
    from .report import ReportDraft

_Output = TypeVar("_Output", bound=BaseModel | str)
_MEASUREMENT_FIELDS = {"value", "date", "regions", "method"}


@dataclass(frozen=True)
class Prompts:
    """The English instructions sent to the models."""

    author: str
    critic: str
    guide: str
    report_template: str

    @classmethod
    def load(cls) -> Prompts:
        """Load the bundled instructions relative to the agent installation."""
        root = Path(__file__).resolve().parents[2]
        return cls(
            (root / "prompts/author.md").read_text(encoding="utf-8"),
            (root / "prompts/critic.md").read_text(encoding="utf-8"),
            (root / "docs/instructions/en/guide.md").read_text(encoding="utf-8"),
            (root / "prompts/report-template.md").read_text(encoding="utf-8"),
        )


@dataclass(frozen=True)
class ModelRequest(Generic[_Output]):
    """Pair phase instructions and data with a response type and validator."""

    phase: str
    role: Literal["author", "critic"]
    instructions: str
    data: dict
    output_type: type[_Output]
    validate_output: Callable[[_Output], None]

    async def run(self, **model_options) -> _Output:
        """Call the configured model and count failed domain checks against its attempt limit."""
        return await call_model(
            phase=self.phase,
            role=self.role,
            instructions=self.instructions,
            data={**self.data, "phase": self.phase},
            output_type=self.output_type,
            validate_output=self.validate_output,
            **model_options,
        )


def _core_data(entry: CoreEntry) -> dict:
    return entry.model_dump(
        mode="json",
        include={
            "query": True,
            "cluster_id": True,
            "cluster_name": True,
            "status": True,
            "measurement": _MEASUREMENT_FIELDS,
        },
    )


def hypothesis_request(
    prompts: Prompts,
    snapshot: CoreSnapshot,
    *,
    language: Language,
    query_language: Language,
    limit: int,
    recent_excluded_limit: int,
) -> ModelRequest[Hypotheses]:
    """Include the working core and a limited number of recent exclusions."""
    if type(limit) is not int or type(recent_excluded_limit) is not int:
        raise ValueError("Пределы выборок задаются целыми числами")
    if limit < 0 or recent_excluded_limit < 0:
        raise ValueError("Пределы выборок не могут быть отрицательными")
    exclusions = sorted(
        (entry for entry in snapshot.entries if entry.status == "excluded"),
        key=lambda entry: entry.excluded_at or date.min,
        reverse=True,
    )
    return ModelRequest(
        "hypotheses",
        "author",
        f"{prompts.author}\n\n{prompts.guide}",
        {
            "language": language,
            "query_language": query_language,
            "hypothesis_limit": limit,
            "profile": snapshot.profile,
            "working_core": [
                _core_data(entry)
                for entry in snapshot.entries
                if entry.status != "excluded"
            ],
            "recent_exclusions": [
                {
                    **_core_data(entry),
                    "excluded_at": to_jsonable_python(entry.excluded_at),
                }
                for entry in exclusions[:recent_excluded_limit]
            ],
        },
        Hypotheses,
        lambda answer: validate_hypotheses(answer, snapshot, limit, query_language),
    )


def _cluster_examples(entries: tuple[CoreEntry, ...]) -> list[dict]:
    clusters: dict[str, dict] = {}
    for entry in entries:
        if entry.cluster_id is None:
            continue
        cluster = clusters.setdefault(
            entry.cluster_id,
            {
                "cluster_id": entry.cluster_id,
                "cluster_name": entry.cluster_name,
                "active_examples": [],
                "watch_examples": [],
            },
        )
        if entry.status != "excluded":
            examples = cluster[f"{entry.status}_examples"]
            if len(examples) < 3:
                examples.append(entry.query)
    return list(clusters.values())


def _measurement_data(measurement: Measurement | None) -> dict | None:
    if measurement is None:
        return None
    return measurement.model_dump(mode="json", include=_MEASUREMENT_FIELDS)


def _seed_data(change: SeedChange, entry: CoreEntry) -> dict:
    return {
        "status": entry.status,
        "check": to_jsonable_python(change.check),
        "previous": _measurement_data(change.previous),
        "comparison": change.comparison,
        "percent": change.percent,
        "significant": change.significant,
        "can_watch": change.can_watch,
    }


@dataclass(frozen=True)
class SelectionContext:
    """Share one set of measurements and examples between selection and review."""

    snapshot: CoreSnapshot
    demand: DemandResult
    settings: DemandSettings
    language: Language
    query_language: Language

    @cached_property
    def seed_changes(self) -> tuple[SeedChange, ...]:
        """Check which seed measurements are comparable before building model input."""
        return compare_seeds(self.snapshot, self.demand, self.settings)

    def data(self) -> dict:
        """Give the author and critic the same evidence and thresholds."""
        entries = {entry.query: entry for entry in self.snapshot.entries}
        return {
            "language": self.language,
            "query_language": self.query_language,
            "profile": self.snapshot.profile,
            "clusters": _cluster_examples(self.snapshot.entries),
            "candidates": to_jsonable_python(self.demand.candidates),
            "seed_changes": [
                _seed_data(change, entries[change.check.phrase])
                for change in self.seed_changes
            ],
            "thresholds": self.settings.model_dump(
                mode="json",
                include={
                    "min_count",
                    "move_pct",
                    "borderline_factor",
                    "low_streak_limit",
                },
            ),
        }

    def validate(self, decisions: Decisions) -> None:
        """Check decisions against the fixed candidates, seeds, and thresholds."""
        validate_decisions(
            decisions,
            snapshot=self.snapshot,
            candidates=self.demand.candidates,
            seed_changes=self.seed_changes,
            query_language=self.query_language,
            min_count=self.settings.min_count,
        )


def selection_request(
    prompts: Prompts, context: SelectionContext
) -> ModelRequest[Decisions]:
    """Build a selection request with a fixed candidate list and rules for status changes."""
    return ModelRequest(
        "selection",
        "author",
        f"{prompts.author}\n\n{prompts.guide}",
        context.data(),
        Decisions,
        context.validate,
    )


def critique_request(
    prompts: Prompts,
    context: SelectionContext,
    decisions: Decisions,
    previous_reviews: tuple[Critique, ...] = (),
) -> ModelRequest[Critique]:
    """Give the critic the current decisions, cluster boundaries, and earlier findings."""
    context.validate(decisions)
    return ModelRequest(
        "review",
        "critic",
        f"{prompts.critic}\n\n{prompts.guide}",
        {
            **context.data(),
            "decisions": decisions.model_dump(mode="json"),
            "version": len(previous_reviews) + 1,
            "previous_reviews": [
                {"version": number, **critique.model_dump(mode="json")}
                for number, critique in enumerate(previous_reviews, start=1)
            ],
        },
        Critique,
        lambda answer: validate_critique(answer, decisions),
    )


def revision_request(
    prompts: Prompts,
    context: SelectionContext,
    decisions: Decisions,
    critique: Critique,
) -> ModelRequest[Decisions]:
    """Request a full replacement and check that changes stay within the permitted scope."""
    context.validate(decisions)
    validate_critique(critique, decisions)

    def validate(answer: Decisions) -> None:
        context.validate(answer)
        validate_revision(answer, decisions, critique)

    return ModelRequest(
        "revision",
        "author",
        f"{prompts.author}\n\n{prompts.guide}",
        {
            **context.data(),
            "decisions": decisions.model_dump(mode="json"),
            "critique": critique.model_dump(mode="json"),
        },
        Decisions,
        validate,
    )


@dataclass(frozen=True)
class ReviewResult:
    """Keep the latest decisions with their reviews in chronological order."""

    decisions: Decisions
    reviews: tuple[Critique, ...]

    @property
    def approved(self) -> bool:
        """Return true if the latest review accepted the current decisions in full."""
        return bool(self.reviews) and not self.reviews[-1].findings


async def review_decisions(
    prompts: Prompts,
    context: SelectionContext,
    decisions: Decisions,
    *,
    review_limit: int,
    review: Callable[[ModelRequest[Critique]], Awaitable[Critique]],
    revise: Callable[[ModelRequest[Decisions]], Awaitable[Decisions]],
    checkpoint: Callable[[str, Critique | Decisions], None] | None = None,
) -> ReviewResult:
    """Count reviews separately from revisions and pass validated responses to the checkpoint."""
    if type(review_limit) is not int or review_limit < 1:
        raise ValueError("Нужна хотя бы одна рецензия")
    reviews: list[Critique] = []
    for number in range(1, review_limit + 1):
        request = critique_request(prompts, context, decisions, tuple(reviews))
        critique = await review(request)
        request.validate_output(critique)
        reviews.append(critique)
        if checkpoint is not None:
            checkpoint("review", critique)
        if not critique.findings or number == review_limit:
            break
        revision = revision_request(prompts, context, decisions, critique)
        decisions = await revise(revision)
        revision.validate_output(decisions)
        if checkpoint is not None:
            checkpoint("revision", decisions)
    return ReviewResult(decisions, tuple(reviews))


def report_request(prompts: Prompts, draft: ReportDraft) -> ModelRequest[str]:
    """Request an explanation of the report facts in the selected language."""

    def validate(answer: str) -> None:
        draft.render(answer)

    return ModelRequest(
        "report",
        "author",
        f"{prompts.author}\n\n{prompts.guide}\n\n{prompts.report_template}",
        draft.model_data,
        str,
        validate,
    )
