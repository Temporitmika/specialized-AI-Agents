"""Extract page facts, select queries, and review the full selection within the run budget."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache, partial
from pathlib import Path

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from .core import CoreEntry, build_core, phrase_key
from .crawler import Page
from .demand import Candidate
from .model_schemas import Critique, Finding, Hypotheses, PageFacts, Selection
from .openrouter import (
    RETRYABLE_ERRORS,
    ModelError,
    OutputIssue,
    call_model,
    input_size,
    log_preflight,
)
from .page_facts import verified_pages
from .run_files import append_summary
from .selection import SelectionAccumulator, SelectionReply, candidate_rows, page_rows


@dataclass(frozen=True)
class RoleSettings:
    """Context and per-request limits for one model."""

    model: str
    context_tokens: int = 221_184
    max_input_tokens: int = 196_608
    max_output_tokens: int = 24_576
    timeout: float = 270
    model_retries: int = 6
    structured_output: bool = False

    def __post_init__(self) -> None:
        sizes = self.context_tokens, self.max_input_tokens, self.max_output_tokens
        if not self.model.strip() or any(type(n) is not int or n < 1 for n in sizes):
            raise ValueError("A model ID and positive token limits are required")
        if self.max_output_tokens >= self.context_tokens:
            raise ValueError("The output token limit must be smaller than the model context")
        if type(self.model_retries) is not int or self.model_retries < 0:
            raise ValueError("The retry count must be a nonnegative integer")
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("The timeout must be a finite positive number")

    @property
    def available_input(self) -> int:
        """Reserve space in the context for the largest allowed response."""
        return min(self.max_input_tokens, self.context_tokens - self.max_output_tokens)


@dataclass(frozen=True)
class ModelSettings:
    """Run-wide call limits for the author and critic."""

    author: RoleSettings
    critic: RoleSettings
    max_calls: int = 36
    review_limit: int = 9

    def __post_init__(self) -> None:
        if type(self.max_calls) is not int or self.max_calls < 1:
            raise ValueError("The model call budget must be a positive integer")
        if type(self.review_limit) is not int or not 1 <= self.review_limit <= 9:
            raise ValueError("The critic call limit must be between 1 and 9")


@dataclass
class Extraction:
    """Verified facts and reasons for skipping pages before measuring demand."""

    facts: list[PageFacts] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ReviewResult:
    """The latest validated selection and the outcome of its review."""

    selection: Selection | None = None
    entries: tuple[CoreEntry, ...] = ()
    approved: bool = False
    reason: str | None = None
    findings: tuple[Finding, ...] = ()
    omitted: tuple[Candidate, ...] = ()
    unresolved: tuple[Candidate, ...] = ()


@cache
def _schema_size(output: type[BaseModel]) -> int:
    return input_size(output.model_json_schema())


def _check_critique(answer: Critique, selection: Selection) -> None:
    targets = {phrase_key(item.query) for item in selection.refusals}
    for cluster in selection.clusters:
        targets.add(phrase_key(cluster.cluster_name))
        targets.update(phrase_key(item.query) for item in cluster.phrases)
    for index, item in enumerate(answer.findings, 1):
        if phrase_key(item.target) not in targets:
            raise OutputIssue("unknown_review_target", index=index)


def _revision_ids(findings, selection, candidates) -> list[int]:
    targets = {phrase_key(finding.target) for finding in findings}
    phrases = targets.copy()
    for cluster in selection.clusters:
        if phrase_key(cluster.cluster_name) in targets:
            phrases.update(phrase_key(item.query) for item in cluster.phrases)
    return [
        i for i, item in enumerate(candidates, 1) if phrase_key(item.query) in phrases
    ]


def _previous_decisions(selection: Selection, queries: set[str]) -> dict:
    clusters = []
    for cluster in selection.clusters:
        phrases = [
            p.model_dump() for p in cluster.phrases if phrase_key(p.query) in queries
        ]
        if phrases:
            clusters.append(
                {**cluster.model_dump(exclude={"phrases"}), "phrases": phrases}
            )
    refusals = [
        r.model_dump() for r in selection.refusals if phrase_key(r.query) in queries
    ]
    return {"clusters": clusters, "refusals": refusals}


class ModelPhases:
    """Share the HTTP attempt budget across the sequential phases of a run."""

    def __init__(
        self,
        settings: ModelSettings,
        *,
        api_key: str,
        attempts_path: Path,
        site: str,
        region: int | str,
        language: str = "ru",
        query_language: str = "ru",
        priorities: Sequence[str] = (),
        stop_topics: Sequence[str] = (),
        client=call_model,
    ):
        prompts = Path(__file__).resolve().parents[2] / "prompts"
        self.instructions = {
            role: (prompts / f"{role}.md").read_text(encoding="utf-8")
            for role in ("author", "critic")
        }
        self.settings = settings
        self.api_key = api_key
        self.attempts_path = attempts_path
        self.site = site
        self.region = region
        self.owner = {
            "site": site,
            "region": region,
            "language": language,
            "query_language": query_language,
            "priorities": list(priorities),
            "stop_topics": list(stop_topics),
        }
        self.client = client
        self.calls = 0
        self.critic_calls = 0

    def _input_estimate(self, role: str, data: dict, output: type[BaseModel]) -> int:
        return (
            input_size(self.instructions[role])
            + _schema_size(output)
            + input_size(data)
            + 256
        )

    def _log_limit(self, data: dict, reason: str, size: int, **limits: int) -> None:
        role = "critic" if data["phase"] == "review" else "author"
        settings = self.settings.critic if role == "critic" else self.settings.author
        model = settings.model
        log_preflight(
            self.attempts_path,
            phase=data["phase"],
            role=role,
            model="[redacted]" if self.api_key and self.api_key in model else model,
            reason=reason,
            estimated_input_tokens=size,
            max_input_tokens=settings.available_input,
            **limits,
        )

    def _fits(
        self,
        data: dict,
        output: type[BaseModel],
        *,
        extra_input: int = 0,
        expected_output: int = 0,
        diagnostic: dict[str, int] | None = None,
    ) -> bool:
        role = "critic" if data["phase"] == "review" else "author"
        settings = self.settings.critic if role == "critic" else self.settings.author
        size = self._input_estimate(role, data, output) + extra_input
        if (
            size <= settings.available_input
            and expected_output <= settings.max_output_tokens
        ):
            return True
        if diagnostic is not None:
            self._log_limit(
                data,
                "context_length",
                size,
                estimated_output_tokens=expected_output,
                max_output_tokens=settings.max_output_tokens,
                **diagnostic,
            )
        return False

    async def _call(
        self,
        phase: str,
        data: dict,
        output: type[BaseModel],
        validate: Callable | None = None,
        *,
        reserve: int = 0,
        retries_left: int | None = None,
    ):
        critic = phase == "review"
        role = "critic" if critic else "author"
        settings = self.settings.critic if critic else self.settings.author
        if not self._fits(data, output, diagnostic={}):
            raise ModelError("context_length")

        def check_budget() -> None:
            if self.settings.max_calls - self.calls <= reserve:
                self._log_limit(
                    data,
                    "model_budget",
                    self._input_estimate(role, data, output),
                    used_calls=self.calls,
                    max_calls=self.settings.max_calls,
                    reserved_calls=reserve,
                )
                raise ModelError("model_budget")
            if critic and self.critic_calls >= self.settings.review_limit:
                self._log_limit(
                    data,
                    "review_limit",
                    self._input_estimate(role, data, output),
                    used_reviews=self.critic_calls,
                    review_limit=self.settings.review_limit,
                )
                raise ModelError("review_limit")

        def count() -> None:
            check_budget()
            self.calls += 1
            if critic:
                self.critic_calls += 1

        check_budget()
        retries = min(
            settings.model_retries, self.settings.max_calls - self.calls - reserve - 1
        )
        if retries_left is not None:
            retries = min(retries, retries_left)
        return await self.client(
            model=settings.model,
            api_key=self.api_key,
            attempts_path=self.attempts_path,
            instructions=self.instructions[role],
            data=data,
            phase=phase,
            role=role,
            output_type=output,
            structured_output=settings.structured_output,
            model_retries=0 if critic else retries,
            timeout=settings.timeout,
            max_output_tokens=settings.max_output_tokens,
            max_input_tokens=settings.available_input,
            validate_output=validate,
            on_attempt=count,
        )

    def _author_call_limit(self, reserve: int) -> int:
        return min(
            self.settings.max_calls - reserve,
            self.calls + 1 + self.settings.author.model_retries,
        )

    def _page_request(self, pages: Sequence[Page]) -> dict:
        return {**self.owner, "phase": "hypotheses", "pages": to_jsonable_python(pages)}

    def _group_fits(self, pages: Sequence[Page], *, single: bool = False) -> bool:
        # Reserve up to 1,500 tokens per page for facts and quotes, plus the response overhead.
        expected = sum(
            96 + input_size(p.url) + min(input_size(p.text), 1500) for p in pages
        )
        return self._fits(
            self._page_request(pages),
            Hypotheses,
            expected_output=expected,
            diagnostic={"skipped_pages": 1} if single else None,
        )

    async def extract(self, pages: Sequence[Page]) -> Extraction:
        """Keep independently verified facts and retry only pages without a usable record."""
        result = Extraction()
        reserve = 2
        if self.settings.author.model_retries and self.settings.max_calls >= 4:
            reserve += 1

        async def submit(batch: list[Page]) -> None:
            pending = batch
            limit = self._author_call_limit(reserve)
            keep = {}
            rejected = {}
            feedback = {}
            while pending:
                before = self.calls
                try:
                    data = self._page_request(pending)
                    if feedback:
                        data["feedback"] = feedback
                    response = await self._call(
                        "hypotheses",
                        data,
                        Hypotheses,
                        reserve=reserve,
                        retries_left=limit - self.calls - 1,
                    )
                except ModelError as error:
                    rejected = {page.url: error.code for page in pending}
                    break
                valid, rejected, issues = verified_pages(response, pending)
                keep.update((page.url, page) for page in valid)
                if issues:
                    append_summary(
                        self.attempts_path.with_name("diagnostics.jsonl"),
                        {
                            "phase": "hypotheses",
                            "reason": "page_validation",
                            "issues": issues,
                        },
                    )
                if not rejected or self.calls == before or self.calls >= limit:
                    break
                pending = [p for p in pending if p.url in rejected]
                feedback = {
                    "issues": issues,
                    "instruction": "Return one record per listed URL. Copy evidence from its own main text.",
                }
            result.facts.extend(keep[p.url] for p in batch if p.url in keep)
            result.skipped.update(rejected)

        group: list[Page] = []
        for page in pages:
            if group and not self._group_fits([*group, page]):
                await submit(group)
                group = []
            if self._group_fits([page], single=True):
                group.append(page)
            else:
                result.skipped[page.url] = "context_length"
        if group:
            await submit(group)
        return result

    def _candidate_count(self, rows: list[dict], common: dict) -> int:
        # Estimate the selection size now and check its actual size once the author replies.
        def fits(count: int, diagnostic: dict[str, int] | None = None) -> bool:
            selected = rows[:count]
            expected = sum(160 + input_size(row["query"]) for row in selected)
            data = {**common, "candidates": selected, "phase": "selection"}
            # The serialized core also carries the original query and its full measurement.
            estimated_core = [
                {
                    "query": row["query"],
                    "measurement": row["measurement"],
                    "source": row["source"],
                    "found_via": row["found_via"],
                    "target_page": next(iter(row["pages"]), self.site),
                    "status": "active",
                    "cluster_id": f"К{number}",
                    "cluster_name": row["query"],
                }
                for number, row in enumerate(selected, 1)
            ]
            return self._fits(
                data, SelectionReply, expected_output=expected, diagnostic=diagnostic
            ) and self._fits(
                {**data, "phase": "review", "core": estimated_core},
                Critique,
                extra_input=expected,
                diagnostic=diagnostic,
            )

        low, high = 0, len(rows)
        while low < high:
            mid = (low + high + 1) // 2
            if fits(mid):
                low = mid
            else:
                high = mid - 1
        # A single query can still produce a draft if the review exceeds the context limit.
        kept = max(1, low) if rows else 0
        if kept < len(rows):
            fits(
                len(rows),
                {"omitted_candidates": len(rows) - kept, "total_candidates": len(rows)},
            )
        return kept

    async def select_and_review(
        self,
        candidates: Sequence[Candidate],
        facts: Sequence[PageFacts],
    ) -> ReviewResult:
        """Validate each version and submit the entire selection, including refusals, for review."""
        if not candidates:
            return ReviewResult(reason="no_candidates")
        rows = candidate_rows(candidates)
        common = {**self.owner, "pages": page_rows(facts)}
        count = self._candidate_count(rows, common)
        offered, omitted = candidates[:count], tuple(candidates[count:])
        common["candidates"] = rows[:count]

        def build(answer, subset=offered):
            return build_core(answer, subset, facts, site=self.site, region=self.region)

        def review_data(answer, entries):
            return {
                **common,
                "phase": "review",
                "selection": answer.model_dump(mode="json"),
                "core": [e.model_dump(mode="json", exclude_none=True) for e in entries],
            }

        async def decide(state, phase, findings=(), previous=None):
            limit = self._author_call_limit(reserve=1)
            while state.pending:
                pending = set(state.pending)
                data = {
                    **common,
                    "phase": phase,
                    "candidates": [
                        row
                        for row in common["candidates"]
                        if row["candidate_id"] in pending
                    ],
                }
                if state.known_clusters:
                    data["known_clusters"] = state.known_clusters
                if findings:
                    data["findings"] = to_jsonable_python(findings)
                    queries = {phrase_key(row["query"]) for row in data["candidates"]}
                    data["previous_decisions"] = _previous_decisions(previous, queries)
                if state.feedback:
                    data["feedback"] = state.feedback
                before = self.calls
                retries = limit - self.calls - 1
                reply = await self._call(
                    phase, data, SelectionReply, reserve=1, retries_left=retries
                )
                state.apply(reply)
                if state.feedback:
                    append_summary(
                        self.attempts_path.with_name("diagnostics.jsonl"),
                        {
                            "phase": phase,
                            "reason": "decision_validation",
                            "issues": state.feedback,
                        },
                    )
                if state.pending and (self.calls == before or self.calls >= limit):
                    raise ModelError("invalid_output")
            return state.selection()

        state = SelectionAccumulator(offered, facts)
        try:
            selection = await decide(state, "selection")
        except ModelError as error:
            pending = set(state.pending)
            known = [c for i, c in enumerate(offered, 1) if i not in pending]
            unresolved = tuple(c for i, c in enumerate(offered, 1) if i in pending)
            partial_selection = state.selection()
            return ReviewResult(
                partial_selection,
                build(partial_selection, known),
                reason=error.code,
                omitted=omitted,
                unresolved=unresolved,
            )

        entries = build(selection)
        findings: tuple[Finding, ...] = ()
        retry_count = 0
        critic_feedback = None
        while True:
            previous_calls = self.critic_calls
            review = review_data(selection, entries)
            if critic_feedback:
                review["validation_issue"] = critic_feedback
            try:
                critique = await self._call(
                    "review",
                    review,
                    Critique,
                    partial(_check_critique, selection=selection),
                )
            except ModelError as error:
                if (
                    error.code in RETRYABLE_ERRORS
                    and self.critic_calls > previous_calls
                    and self.critic_calls < self.settings.review_limit
                    and self.calls < self.settings.max_calls
                    and retry_count < self.settings.critic.model_retries
                ):
                    retry_count += 1
                    critic_feedback = error.detail
                    continue
                reason = error.code
                break

            findings = tuple(critique.findings)
            if not findings:
                return ReviewResult(
                    selection,
                    entries,
                    bool(entries),
                    None if entries else "empty_selection",
                    omitted=omitted,
                )
            if (
                self.critic_calls >= self.settings.review_limit
                or self.settings.max_calls - self.calls < 2
            ):
                reason = (
                    "review_limit"
                    if self.critic_calls >= self.settings.review_limit
                    else "model_budget"
                )
                self._log_limit(
                    review,
                    reason,
                    self._input_estimate("critic", review, Critique),
                    used_calls=self.calls,
                    max_calls=self.settings.max_calls,
                    used_reviews=self.critic_calls,
                    review_limit=self.settings.review_limit,
                )
                break
            state = SelectionAccumulator(
                offered,
                facts,
                previous=selection,
                revise_ids=_revision_ids(findings, selection, offered),
            )
            try:
                revised = await decide(state, "revision", findings, selection)
                revised_entries = build(revised)
                if not self._fits(
                    review_data(revised, revised_entries), Critique, diagnostic={}
                ):
                    raise ModelError("context_length")
            except ModelError as error:
                reason = error.code
                break
            selection, entries = revised, revised_entries
            findings = ()
            retry_count = 0
            critic_feedback = None
        return ReviewResult(selection, entries, False, reason, findings, omitted)
