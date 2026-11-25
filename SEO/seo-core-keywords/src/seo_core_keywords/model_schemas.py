"""Response schemas for the author and critic during initial keyword selection."""

from typing import Annotated

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SkipValidation,
    StringConstraints,
    field_validator,
)

Text = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]
Query = Annotated[Text, Field(max_length=400)]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Fact(_Answer):
    """A fact about a page with a supporting quote from its main text."""

    text: Text
    quote: Text


class Hypothesis(_Answer):
    """A proposed search query with a supporting quote from the source page."""

    query: Query
    quote: Text


class PageFacts(_Answer):
    """Facts and seed queries extracted from a single page."""

    url: Text
    offers: list[Fact] = Field(default_factory=list)
    audience: list[Fact] = Field(default_factory=list)
    geography: list[Fact] = Field(default_factory=list)
    visitor_tasks: list[Fact] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)

    @property
    def quotes(self) -> tuple[str, ...]:
        """Return supporting quotes in a consistent order across all categories."""
        return tuple(
            item.quote
            for items in (
                self.offers,
                self.audience,
                self.geography,
                self.visitor_tasks,
                self.hypotheses,
            )
            for item in items
        )


class Hypotheses(_Answer):
    """Extraction results for all pages in one batch."""

    model_config = ConfigDict(extra="ignore", strict=True)

    # The schema guides the model. Each entry is validated against its page text separately.
    pages: list[SkipValidation[PageFacts]]

    @field_validator("pages")
    @classmethod
    def _require_identifiable_page(cls, rows):
        if rows and not any(
            isinstance(row, PageFacts)
            or (
                isinstance(row, dict)
                and isinstance(row.get("url"), str)
                and row["url"].strip()
            )
            for row in rows
        ):
            raise ValueError("None of the records contains a page URL")
        return rows


class AcceptedPhrase(_Answer):
    """An accepted query and a verified quote from its target page."""

    query: Query
    quote: Text


class Cluster(_Answer):
    """Queries that share a visitor task and target page, with the reason for grouping them."""

    cluster_name: Text
    visitor_task: Text
    target_page: Text
    explanation: Text
    phrases: list[AcceptedPhrase] = Field(min_length=1)


class Refusal(_Answer):
    """A measured query and the reason it was excluded from the selection."""

    query: Query
    reason: Text


class Selection(_Answer):
    """Decisions for all candidates, including refusals."""

    clusters: list[Cluster]
    refusals: list[Refusal]


class Finding(_Answer):
    """A review finding about a specific query or named cluster."""

    target: Text
    reason: Text


class Critique(_Answer):
    """An empty list of findings signifies approval of the entire reviewed selection."""

    findings: list[Finding]
