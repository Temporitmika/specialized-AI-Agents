"""Validate author and critic responses locally against these schemas."""

from typing import Literal

from pydantic import BaseModel, ConfigDict


def _remove_docstring(schema: dict) -> None:
    # Keep implementation docstrings out of the schema sent to the model.
    schema.pop("description", None)


class _Response(BaseModel):
    """Reject extra fields and type mismatches throughout nested response objects."""

    model_config = ConfigDict(
        extra="forbid", strict=True, json_schema_extra=_remove_docstring
    )


class Gap(_Response):
    """Group proposed search phrases by the gap they address."""

    gap: str
    phrases: list[str]


class Hypotheses(_Response):
    """Collect coverage gaps and the proposed search phrases for each."""

    gaps: list[Gap]


class CandidateDecision(_Response):
    """Associate a measured phrase with the author's decision and rationale."""

    phrase: str
    verdict: Literal["accept", "reject"]
    cluster: str
    reason: str


class SeedDecision(_Response):
    """Describe the proposed status of an existing phrase."""

    phrase: str
    status: Literal["active", "watch", "excluded"]
    reason: str


class ClusterProposal(_Response):
    """List the phrases the author proposes grouping into a new cluster."""

    name: str
    phrases: list[str]
    reason: str


class Decisions(_Response):
    """Collect author decisions for domain validation and review."""

    candidates: list[CandidateDecision]
    seeds: list[SeedDecision]
    clusters: list[ClusterProposal]


class Finding(_Response):
    """Identify the decision addressed by a critic's finding."""

    kind: Literal["candidate", "seed", "cluster"]
    address: str
    note: str


class Critique(_Response):
    """An empty list means the critic has no findings for this version of the decisions."""

    findings: list[Finding]
