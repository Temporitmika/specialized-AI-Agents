"""Formats for author responses and records passed between phases."""

from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    ValidatorFunctionWrapHandler,
    field_validator,
)
from pydantic.types import OnErrorOmit

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Answer(BaseModel):
    """Validate required fields and reject extra model data."""

    model_config = ConfigDict(extra="forbid", strict=True)


class Evidence(Answer):
    """Associate evidence with the final page URL."""

    url: Text
    quote: Text


class Fact(Evidence):
    """Describe a verified property of the source site."""

    text: Text


class Profile(Answer):
    """Associate source site information with evidence from its pages."""

    purpose: Fact | None
    directions: list[Fact]
    audience: list[Fact]
    geography: list[Fact]
    reason: Text | None = None


class SourceEvidence(Answer):
    """Cite evidence by the source ID of a fetched page."""

    source_id: Text
    quote: Text


class SourceFact(SourceEvidence):
    """Describe a fact about the source site and cite the page by source ID."""

    text: Text


class SourceProfile(Answer):
    """Collect facts about the source site with their supporting page IDs."""

    purpose: SourceFact | None
    directions: list[OnErrorOmit[SourceFact]]
    audience: list[OnErrorOmit[SourceFact]]
    geography: list[OnErrorOmit[SourceFact]]
    reason: Text | None = None

    @field_validator("purpose", mode="wrap")
    @classmethod
    def _purpose_or_none(
        cls, value: object, validate: ValidatorFunctionWrapHandler
    ) -> SourceFact | None:
        try:
            return validate(value)
        except ValidationError:
            return None


class Queries(Answer):
    """List search queries based on actual areas of activity."""

    queries: list[Annotated[Text, Field(max_length=400)]] = Field(min_length=1)


class Selection(Answer):
    """Specify domains suitable for reading in order of preference."""

    domains: list[OnErrorOmit[Text]]


class Finalist(Answer):
    """Justify candidate selection using the content of fetched pages."""

    domain: Text
    name: Text
    situation: Text
    evidence: list[Evidence]


class SourceFinalist(Answer):
    """Record a conclusion about a candidate with supporting page IDs."""

    domain: Text
    name: Text
    situation: Text
    evidence: list[OnErrorOmit[SourceEvidence]]


class Question(Answer):
    """Request a page that can clarify the terms offered by one candidate."""

    domain: Text
    question: Text
    url: Text


class Ranking(Answer):
    """Propose a final ranking or request missing information."""

    finalists: list[SourceFinalist]
    clarify: list[Question] = Field(default_factory=list)


class FinalRanking(Ranking):
    """Accept finalists based on previously fetched pages after clarification is complete."""

    clarify: list[Question] = Field(default_factory=list, max_length=0)


class Decision(Answer):
    """Record approval or a specific unsupported conclusion for a domain."""

    domain: Text
    objection: Text | None


class Review(Answer):
    """Return an explicit decision for each received record."""

    decisions: list[OnErrorOmit[Decision]]
