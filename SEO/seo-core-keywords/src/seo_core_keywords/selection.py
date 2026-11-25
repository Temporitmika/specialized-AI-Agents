"""Select measured queries by evidence ID and revise individual decisions."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, SkipValidation, field_validator
from pydantic_core import to_jsonable_python

from .core import phrase_key
from .demand import Candidate
from .model_schemas import AcceptedPhrase, Cluster, PageFacts, Refusal, Selection, Text


def candidate_rows(candidates: Sequence[Candidate]) -> list[dict]:
    """Assign each measured candidate a stable ID for this selection."""
    return [
        {"candidate_id": number, **to_jsonable_python(item)}
        for number, item in enumerate(candidates, 1)
    ]


def page_rows(facts: Sequence[PageFacts]) -> list[dict]:
    """Link page facts to quotes with evidence IDs unique across the request."""
    result = []
    next_id = 1
    for page_id, page in enumerate(facts, 1):
        evidence = []
        row = {"page_id": page_id, "url": page.url, "evidence": evidence}
        ids = {}
        for field in ("offers", "audience", "geography", "visitor_tasks", "hypotheses"):
            label = "query" if field == "hypotheses" else "text"
            row[field] = []
            for item in getattr(page, field):
                key = " ".join(item.quote.split())
                if not any(char.isalnum() for char in key):
                    continue
                if key not in ids:
                    ids[key] = next_id
                    evidence.append({"evidence_id": next_id, "quote": item.quote})
                    next_id += 1
                datum = {"evidence_id": ids[key]}
                value = getattr(item, label)
                if label == "query" or value != item.quote:
                    datum[label] = value
                row[field].append(datum)
        result.append(row)
    return result


class _Reference(BaseModel):
    """Define the reference format for prompted and structured responses."""

    model_config = ConfigDict(extra="forbid", strict=True)


class _PhraseRef(_Reference):
    """Link one candidate to a verified quote."""

    candidate_id: int
    evidence_id: int


class _ClusterRef(_Reference):
    """Identify the visitor task and target page shared by the selected queries."""

    cluster_name: Text
    visitor_task: Text
    explanation: Text
    page_id: int
    phrases: list[_PhraseRef]


class _RefusalRef(_Reference):
    """Explain why one candidate was excluded."""

    candidate_id: int
    reason: Text


class SelectionReply(BaseModel):
    """Author response format. Each decision is validated independently on receipt."""

    clusters: list[SkipValidation[_ClusterRef]] = Field(default_factory=list)
    refusals: list[SkipValidation[_RefusalRef]] = Field(default_factory=list)

    @field_validator("clusters", "refusals", mode="before")
    @classmethod
    def _rows(cls, value):
        return value if isinstance(value, list) else []


@dataclass(frozen=True)
class _Group:
    """Immutable grouping rationale shared by accepted decisions."""

    name: str
    page: int
    task: str
    explanation: str

    def identity(self):
        """Match groups by page, ignoring case and whitespace in the name and task."""
        return phrase_key(self.name), self.page, phrase_key(self.task)


@dataclass(frozen=True)
class _Decision:
    """Store the supporting quote for an accepted query or the reason for refusal."""

    group: _Group | None
    text: str


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _number(value):
    if type(value) is int and value > 0:
        return value
    return None


def _object(value):
    if isinstance(value, BaseModel):
        return value.model_dump()
    return value if isinstance(value, dict) else {}


class SelectionAccumulator:
    """Keep unambiguous decisions and request only the candidate IDs still unresolved."""

    def __init__(
        self,
        candidates: Sequence[Candidate],
        facts: Sequence[PageFacts],
        *,
        previous: Selection | None = None,
        revise_ids: Sequence[int] = (),
    ):
        self._candidates = {i: c.query for i, c in enumerate(candidates, 1)}
        pages = page_rows(facts)
        self._urls = {p["page_id"]: p["url"] for p in pages}
        self._quotes = {
            (p["page_id"], e["evidence_id"]): e["quote"]
            for p in pages
            for e in p["evidence"]
        }
        self._decisions: dict[int, _Decision] = {}
        self.feedback: list[dict] = []
        if previous is not None:
            ids = {phrase_key(q): i for i, q in self._candidates.items()}
            by_url = {url: i for i, url in self._urls.items()}
            revise = set(revise_ids)
            for cluster in previous.clusters:
                group = _Group(
                    cluster.cluster_name,
                    by_url[cluster.target_page],
                    cluster.visitor_task,
                    cluster.explanation,
                )
                for phrase in cluster.phrases:
                    num = ids[phrase_key(phrase.query)]
                    if num not in revise:
                        self._decisions[num] = _Decision(group, phrase.quote)
            for refusal in previous.refusals:
                num = ids[phrase_key(refusal.query)]
                if num not in revise:
                    self._decisions[num] = _Decision(None, refusal.reason)

    @property
    def pending(self) -> tuple[int, ...]:
        """Return unresolved candidate IDs in their original order."""
        return tuple(i for i in self._candidates if i not in self._decisions)

    def _groups(self):
        return {
            phrase_key(d.group.name): d.group
            for d in self._decisions.values()
            if d.group is not None
        }

    @property
    def known_clusters(self) -> list[dict]:
        """Provide existing cluster details so the author can add synonyms."""
        return [
            {
                "cluster_name": group.name,
                "page_id": group.page,
                "visitor_task": group.task,
            }
            for group in self._groups().values()
        ]

    def apply(self, reply: SelectionReply) -> None:
        """Keep valid decisions and identify errors in the current reply."""
        expected = set(self.pending)
        seen = set()
        proposed: dict[int, _Decision] = {}
        errors: dict[int, str] = {}
        self.feedback = []

        def accept(raw, decision, error):
            num = _number(_object(raw).get("candidate_id"))
            if num not in expected:
                reason = "unexpected_candidate_id" if num else "invalid_candidate_id"
                self.feedback.append({"reason": reason, "candidate_id": num})
                return
            if num in seen:
                proposed.pop(num, None)
                errors[num] = "duplicate_decision"
                return
            seen.add(num)
            if decision is None:
                errors[num] = error
            else:
                proposed[num] = decision

        for raw in reply.clusters:
            cluster = _object(raw)
            page = _number(cluster.get("page_id"))
            name, task, explanation = (
                cluster.get(field)
                for field in ("cluster_name", "visitor_task", "explanation")
            )
            phrases = cluster.get("phrases")
            if not isinstance(phrases, list) or not phrases:
                self.feedback.append({"reason": "empty_cluster"})
                continue
            group = None
            if page not in self._urls:
                error = "unknown_page_id"
            elif not all(_text(value) for value in (name, task, explanation)):
                error = "missing_cluster_name_task_or_explanation"
            else:
                group = _Group(name, page, task, explanation)
                error = "evidence_not_on_selected_page"
            for raw_phrase in phrases:
                evidence = _number(_object(raw_phrase).get("evidence_id"))
                quote = self._quotes.get((page, evidence))
                decision = _Decision(group, quote) if group and quote else None
                accept(raw_phrase, decision, error)

        for raw in reply.refusals:
            reason = _object(raw).get("reason")
            decision = _Decision(None, reason) if _text(reason) else None
            accept(raw, decision, "missing_refusal_reason")

        known = self._groups()
        variants = defaultdict(set)
        for item in proposed.values():
            if item.group:
                key, page, task = item.group.identity()
                variants[key].add((page, task))
        for num, item in proposed.items():
            group = item.group
            if group is not None:
                key = phrase_key(group.name)
                previous = known.get(key)
                if (previous and previous.identity() != group.identity()) or (
                    previous is None and len(variants[key]) > 1
                ):
                    errors[num] = "cluster_name_conflicts_with_page_or_task"
                    continue
                group = known.setdefault(key, group)
            self._decisions[num] = _Decision(group, item.text)
        self.feedback.extend(
            {"candidate_id": num, "reason": errors.get(num, "missing_decision")}
            for num in self.pending
        )

    def selection(self) -> Selection:
        """Reconstruct queries and quotes from the verified source data."""
        clusters = {}
        refusals = []
        for num, decision in self._decisions.items():
            query = self._candidates[num]
            group = decision.group
            if group is None:
                refusals.append(Refusal(query=query, reason=decision.text))
                continue
            clusters.setdefault(group, []).append(
                AcceptedPhrase(query=query, quote=decision.text)
            )
        return Selection(
            clusters=[
                Cluster(
                    cluster_name=g.name,
                    target_page=self._urls[g.page],
                    visitor_task=g.task,
                    explanation=g.explanation,
                    phrases=phrases,
                )
                for g, phrases in clusters.items()
            ],
            refusals=refusals,
        )
