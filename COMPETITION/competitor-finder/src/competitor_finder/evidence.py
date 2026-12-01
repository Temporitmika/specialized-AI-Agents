"""Check finalist evidence against fetched candidate pages."""

from dataclasses import dataclass

from competitor_finder.crawler import Page
from competitor_finder.inputs import candidate_domain, host_of, http_url
from competitor_finder.model_schemas import Finalist


@dataclass(frozen=True)
class EvidenceIssue:
    """The rejection reason and the evidence data that caused it."""

    message: str
    url: str | None = None
    quote: str | None = None


def filter_evidence(
    row: Finalist, pages_by_domain: dict[str, list[Page]]
) -> tuple[Finalist, EvidenceIssue | None]:
    """Keep available candidate evidence or return a record with the rejection reason."""
    domain = candidate_domain(row.domain, pages_by_domain)
    if domain not in pages_by_domain:
        evidence = row.evidence[0] if row.evidence else None
        return row, EvidenceIssue(
            f"Домен {row.domain} не совпадает с каноническим доменом открытого кандидата",
            evidence.url if evidence else None,
            " ".join(evidence.quote.split()) if evidence else None,
        )
    if not row.evidence:
        return row, EvidenceIssue(f"У кандидата {row.domain} нет основания по прочитанной странице")

    read_urls = {
        page.url
        for page in pages_by_domain[domain]
        if page.reason is None and page.text.strip()
    }
    valid = []
    first_issue = None
    for evidence in row.evidence:
        if not http_url(evidence.url) or host_of(evidence.url) != domain:
            message = f"Адрес {evidence.url} не принадлежит домену {row.domain}"
        elif evidence.url not in read_urls:
            message = f"Страница {evidence.url} не была успешно прочитана или пуста"
        else:
            valid.append(evidence)
            continue
        if first_issue is None:
            first_issue = EvidenceIssue(
                message, evidence.url, " ".join(evidence.quote.split())
            )

    if first_issue is None:
        return row, None
    if valid:
        return row.model_copy(update={"evidence": valid}), None
    return row, first_issue
