"""Verify extracted facts individually and count the reasons for discarded data."""

from collections import Counter
from collections.abc import Sequence

from pydantic import ValidationError

from .crawler import Page
from .model_schemas import Fact, Hypotheses, Hypothesis, PageFacts


def verified_pages(
    answer: Hypotheses, pages: Sequence[Page]
) -> tuple[list[PageFacts], dict[str, str], dict[str, int]]:
    """Check quotes against their source URLs and preserve the order of the crawled pages.

    Return usable records, reasons for skipping entire pages, and validation error counts.
    An empty record is valid when the author supplied no facts or queries.
    """
    texts = {page.url: " ".join(page.text.split()) for page in pages}
    records: dict[str, PageFacts] = {}
    damaged: set[str] = set()
    losses: Counter[str] = Counter()
    for row in answer.pages:
        if isinstance(row, PageFacts):
            row = row.model_dump()
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            losses["invalid_page"] += 1
            continue
        url = row["url"]
        if url not in texts:
            losses["unknown_page"] += 1
            continue
        if url in records:
            losses["duplicate_page"] += 1
        else:
            records[url] = PageFacts(url=url)
        for field in ("offers", "audience", "geography", "visitor_tasks", "hypotheses"):
            items = row.get(field, [])
            if not isinstance(items, list):
                losses["invalid_list"] += 1
                damaged.add(url)
                continue
            kind = Hypothesis if field == "hypotheses" else Fact
            accepted = getattr(records[url], field)
            for item in items:
                try:
                    value = kind.model_validate(item, extra="ignore")
                except ValidationError:
                    losses["invalid_item"] += 1
                    damaged.add(url)
                    continue
                quote = " ".join(value.quote.split())
                if not any(char.isalnum() for char in quote):
                    losses["empty_evidence"] += 1
                    damaged.add(url)
                elif quote not in texts[url]:
                    losses["quote_mismatch"] += 1
                    damaged.add(url)
                elif value not in accepted:
                    accepted.append(value)

    facts, skipped = [], {}
    for url in texts:
        if url not in records:
            losses["missing_page"] += 1
            skipped[url] = "invalid_output"
        elif url in damaged and not records[url].quotes:
            skipped[url] = "invalid_output"
        else:
            facts.append(records[url])
    return facts, skipped, dict(losses)
