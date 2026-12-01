"""Prepare the profile, select sites, and rank them using fetched pages."""

from collections.abc import Collection, Sequence
from dataclasses import asdict
from pathlib import Path

import httpx

from .config import RunConfig
from .crawler import Fetcher, Page
from .evidence import EvidenceIssue, filter_evidence
from .inputs import candidate_domain, host_of, http_url, phrase_key
from .model_schemas import (
    Evidence,
    Fact,
    Finalist,
    FinalRanking,
    Profile,
    Queries,
    Question,
    Ranking,
    Review,
    Selection,
    SourceFact,
    SourceProfile,
)
from .openrouter import ModelError, call_model
from .run_files import append_summary
from .serp import SearchResult


def _finalists_by_domain(
    rows: Sequence[Finalist], known: Collection[str]
) -> dict[str, Finalist]:
    result = {}
    for row in rows:
        domain = candidate_domain(row.domain, known)
        if domain != row.domain:
            row = row.model_copy(update={"domain": domain})
        result.setdefault(domain, row)
    return result


def _source_texts(sources: dict[str, Page]) -> dict[str, dict[str, str]]:
    return {key: {"url": page.url, "text": page.text} for key, page in sources.items()}


def _resolve_fact(fact: SourceFact, sources: dict[str, Page]) -> Fact | None:
    page = sources.get(fact.source_id)
    if page is None:
        return None
    return Fact(text=fact.text, quote=fact.quote, url=page.url)


class ModelPhases:
    """Execute the phases of one run with a separate budget for each role."""

    def __init__(
        self, config: RunConfig, api_key: str, attempts_path: Path, *, transport=None
    ):
        self.config = config
        self._api_key = api_key
        self._attempts = attempts_path
        self._transport = transport
        self.calls = {"author": 0, "critic": 0, "profile_review": 0}
        self._clarified_phases: set[str] = set()
        self._requested_pages: dict[tuple[str, str], Page] = {}
        self._page_ids: dict[str, str] = {}
        self._ranking_stop: str | None = None

    def _index_pages(self, pages: Sequence[Page], domain: str) -> dict[str, Page]:
        sources = {}
        for page in pages:
            if (
                page.reason or not page.text.strip()
                or not http_url(page.url) or host_of(page.url) != domain
            ):
                continue
            source_id = self._page_ids.setdefault(page.url, f"P{len(self._page_ids) + 1}")
            sources[source_id] = page
        return sources

    def _evidence_refs(self, row: Finalist) -> list[dict[str, str]]:
        return [
            {"source_id": self._page_ids[item.url], "quote": item.quote}
            for item in row.evidence
            if item.url in self._page_ids
        ]

    async def _call(self, phase, data, output, *, role="author"):
        budget = role
        settings = getattr(self.config.models, role)
        limit = getattr(self.config.models, f"{role}_max_calls")
        if phase == "profile_review":
            budget = phase
            limit = 1
            settings = settings.model_copy(update={"model_retries": 0})

        def count():
            if self.calls[budget] >= limit:
                raise ModelError(f"{budget}_max_calls")
            # A network retry can also be the author’s final submission.
            if output is Ranking and self.calls[budget] + 1 == limit:
                raise ModelError("final_ranking_required")
            self.calls[budget] += 1

        instructions = (self.config.resources / "prompts" / f"{role}.md").read_text(
            encoding="utf-8"
        )
        return await call_model(
            role=role,
            phase=phase,
            settings=settings,
            api_key=self._api_key,
            instructions=instructions,
            data={
                "task": phase,
                "region": {
                    "yandex_id": self.config.site.region,
                    "name": self.config.site.region_name,
                },
                **data,
            },
            output_type=output,
            attempts_path=self._attempts,
            on_attempt=count,
            transport=self._transport,
        )

    async def profile(self, pages: Sequence[Page]) -> Profile:
        """Pass the draft profile and fetched site page texts to the critic."""
        domain = host_of(str(httpx.URL(self.config.site.url)))
        sources = self._index_pages(pages, domain)
        if not sources:
            return Profile(
                purpose=None,
                directions=[],
                audience=[],
                geography=[],
                reason="На исходном сайте не удалось прочитать содержательные страницы.",
            )
        data = {"site": self.config.site.url, "pages": _source_texts(sources)}
        draft = await self._call(
            "profile",
            {**data, "profile": self.config.profile_text},
            SourceProfile,
        )

        reviewed = await self._call(
            "profile_review",
            {**data, "draft": draft.model_dump()},
            SourceProfile,
            role="critic",
        )
        purpose = _resolve_fact(reviewed.purpose, sources) if reviewed.purpose else None
        reason = None
        if reviewed.purpose is None:
            reason = reviewed.reason or "Критик оставил назначение пустым без объяснения причины."
        elif purpose is None:
            reason = (
                "Критик указал неизвестный номер источника для назначения сайта: "
                f"{reviewed.purpose.source_id}."
            )
        sections = {}
        for field in ("directions", "audience", "geography"):
            facts = {}
            for item in getattr(reviewed, field):
                fact = _resolve_fact(item, sources)
                if fact is not None:
                    facts.setdefault(phrase_key(fact.text), fact)
            sections[field] = list(facts.values())
        return Profile(purpose=purpose, reason=reason, **sections)

    async def queries(self, profile: Profile) -> list[str]:
        """Generate queries from the verified profile."""
        core = [
            row.model_dump(include={"query", "target_page"})
            for row in self.config.core_entries
        ]
        answer = await self._call(
            "queries", {"profile": profile.model_dump(), "core": core}, Queries
        )
        return answer.queries

    async def select(
        self, profile: Profile, results: Sequence[SearchResult]
    ) -> list[SearchResult]:
        """Select discovered domains before the first fetch attempt."""
        found = {}
        for doc in results:
            found.setdefault(doc.domain, doc)
        if not found:
            return []
        candidates = [
            {
                "domain": key,
                "url": found[key].url,
                "title": found[key].title,
                "snippet": found[key].snippet,
            }
            for key in sorted(found)
        ]

        answer = await self._call(
            "select",
            {
                "profile": profile.model_dump(),
                "candidates": candidates,
                "max_sites": self.config.max_candidate_sites,
            },
            Selection,
        )
        domains = dict.fromkeys(candidate_domain(domain, found) for domain in answer.domains)
        return [found[key] for key in domains if key in found][: self.config.max_candidate_sites]

    def _read_clarifications(
        self,
        questions: Sequence[Question],
        domains: set[str],
        pages_by_domain: dict[str, list[Page]],
        fetcher: Fetcher,
    ) -> list[dict]:
        # A link discovered during the round was not yet available to the author.
        known_links = {
            (domain, url)
            for domain in domains
            for page in pages_by_domain[domain]
            if not page.reason
            for url in page.links
        }
        for domain in domains:
            for page in pages_by_domain[domain]:
                self._requested_pages.setdefault((domain, page.url), page)

        notes = []
        for question in questions:
            domain, url = candidate_domain(question.domain, domains), question.url
            key = (domain, url)
            note = question.model_dump()
            note["domain"] = domain
            notes.append(note)
            if key not in known_links or host_of(url) != domain:
                note["reason"] = "outside_scope"
                continue
            if key not in self._requested_pages:
                page = fetcher.read_page(url, candidate=domain)
                self._requested_pages[key] = page
                self._requested_pages.setdefault((domain, page.url), page)
                pages_by_domain[domain].append(page)
            page = self._requested_pages[key]
            if page.reason:
                note["reason"] = page.reason
            else:
                note["final_url"] = page.url
        return notes

    async def rank(
        self,
        profile: Profile,
        pages_by_domain: dict[str, list[Page]],
        fetcher: Fetcher,
        *,
        previous: list[Finalist] | None = None,
        issues: dict[str, str] | None = None,
        clarification_domains: set[str] | None = None,
    ) -> list[Finalist]:
        """Rank or revise finalists with one shared round of page requests per phase."""
        phase = "rank" if previous is None else "revise"
        data = {"profile": profile.model_dump(), "top_n": self.config.top_n}
        domains = set(pages_by_domain)
        if previous is not None:
            domains.intersection_update(clarification_domains or ())
            data.update(
                issues=issues,
                clarification_domains=sorted(domains),
            )
        allow_clarification = (
            bool(domains)
            and phase not in self._clarified_phases
            and self.calls["author"] + 1 < self.config.models.author_max_calls
        )
        ready: dict[str, Finalist] = {}
        while True:
            indexed = {}
            data["pages"] = {}
            for domain, pages in sorted(pages_by_domain.items()):
                sources = self._index_pages(pages, domain)
                indexed[domain] = sources
                records = [
                    {**asdict(page), "source_id": key} for key, page in sources.items()
                ]
                records.extend(asdict(page) for page in pages if page.reason)
                data["pages"][domain] = records
            if previous is not None:
                data["previous"] = [
                    {
                        **row.model_dump(exclude={"evidence"}),
                        "evidence": self._evidence_refs(row),
                    }
                    for row in previous
                ]
            data["clarification_allowed"] = allow_clarification
            try:
                answer = await self._call(
                    phase, data, Ranking if allow_clarification else FinalRanking
                )
            except ModelError as error:
                if error.code == "final_ranking_required":
                    allow_clarification = False
                    continue
                if ready:
                    self._ranking_stop = f"Автор не завершил уточнение кандидатов ({error.code})."
                    return list(ready.values())
                raise
            current = {}
            for item in answer.finalists:
                domain = candidate_domain(item.domain, indexed)
                if domain not in indexed or domain in current:
                    continue
                sources = indexed[domain]
                evidence = [
                    Evidence(url=sources[ref.source_id].url, quote=ref.quote)
                    for ref in item.evidence
                    if ref.source_id in sources
                ]
                current[domain] = Finalist(
                    domain=domain, name=item.name, situation=item.situation, evidence=evidence
                )
            ready.update(current)
            if not answer.clarify:
                return list(ready.values())
            self._clarified_phases.add(phase)
            data["clarifications"] = self._read_clarifications(
                answer.clarify, domains, pages_by_domain, fetcher
            )
            data["ready_domains"] = list(ready)
            allow_clarification = False

    async def _decisions(self, profile, pending, pages_by_domain):
        sources = {}
        for row in pending:
            urls = {source.url for source in row.evidence}
            cited = [page for page in pages_by_domain[row.domain] if page.url in urls]
            sources.update(self._index_pages(cited, row.domain))
        data = {
            "profile": profile.model_dump(exclude={"reason"}),
            "pages": _source_texts(sources),
            "finalists": [
                {
                    "domain": row.domain,
                    "situation": row.situation,
                    "evidence": self._evidence_refs(row),
                }
                for row in pending
            ],
        }
        domains = {row.domain for row in pending}
        reply = await self._call("review", data, Review, role="critic")
        decisions: dict[str, list[str | None]] = {}
        for item in reply.decisions:
            domain = candidate_domain(item.domain, domains)
            if domain in domains:
                decisions.setdefault(domain, []).append(item.objection)
        resolved = {}
        for domain, votes in decisions.items():
            objections = dict.fromkeys(vote for vote in votes if vote is not None)
            if not objections:
                resolved[domain] = None
            elif None not in votes:
                resolved[domain] = " ".join(objections)
        return resolved

    def _log_objection(
        self,
        row: Finalist,
        reason: str,
        action: str,
        issue: EvidenceIssue | None = None,
    ) -> None:
        path = self._attempts.with_name("review.jsonl")
        record = {"domain": row.domain, "reason": reason, "action": action}
        if issue is not None:
            record.update(stage="evidence", url=issue.url, quote=issue.quote)
            append_summary(path, record)
        else:
            for url in dict.fromkeys(item.url for item in row.evidence):
                append_summary(path, {**record, "stage": "critic", "url": url})

    async def review(
        self,
        profile: Profile,
        finalists: list[Finalist],
        pages_by_domain: dict[str, list[Page]],
        fetcher: Fetcher,
    ) -> tuple[list[Finalist], str | None]:
        """Lock approved records and correct disputed ones within the original list."""
        candidates = _finalists_by_domain(finalists, pages_by_domain)
        original_order = tuple(candidates)
        approved: dict[str, Finalist] = {}
        objections: dict[str, tuple[Finalist, str]] = {}
        seen_failures = set()
        stop_reason = None
        try:
            while candidates:
                previous_objections, objections = objections, {}
                issues = {}
                pending = []
                for domain, row in candidates.items():
                    row, issue = filter_evidence(row, pages_by_domain)
                    candidates[domain] = row
                    if issue is not None:
                        # Only new information about the candidate itself justifies another correction.
                        sources = frozenset(
                            (page.url, page.text)
                            for page in pages_by_domain.get(domain, ())
                            if page.reason is None and page.text.strip()
                        )
                        failure = (domain, issue.url, issue.message, sources)
                        repeated = failure in seen_failures
                        seen_failures.add(failure)
                        reason = issue.message
                    elif domain in previous_objections:
                        rejected, reason = previous_objections[domain]
                        repeated = (
                            row.situation == rejected.situation
                            and row.evidence == rejected.evidence
                        )
                        if not repeated:
                            pending.append(row)
                            continue
                    else:
                        pending.append(row)
                        continue
                    self._log_objection(
                        row, reason, "exclude" if repeated else "revise", issue
                    )
                    if not repeated:
                        issues[domain] = reason
                while pending:
                    decisions = await self._decisions(profile, pending, pages_by_domain)
                    for row in pending:
                        if row.domain not in decisions:
                            continue
                        objection = decisions[row.domain]
                        if objection is None:
                            approved[row.domain] = row
                        else:
                            issues[row.domain] = objection
                            objections[row.domain] = (row, objection)
                            self._log_objection(row, objection, "revise")
                    pending = [row for row in pending if row.domain not in decisions]
                    if pending and self.calls["critic"] >= self.config.models.critic_max_calls:
                        raise ModelError("critic_max_calls")
                if not issues or self._ranking_stop:
                    break
                if self.calls["critic"] >= self.config.models.critic_max_calls:
                    raise ModelError("critic_max_calls")
                disputed = {
                    domain: row for domain, row in candidates.items() if domain in issues
                }
                disputed_pages = {
                    domain: pages_by_domain[domain]
                    for domain in disputed
                    if domain in pages_by_domain
                }
                revised = await self.rank(
                    profile,
                    disputed_pages,
                    fetcher,
                    previous=list(disputed.values()),
                    issues=issues,
                    clarification_domains=set(objections),
                )
                corrected = _finalists_by_domain(revised, disputed_pages)
                candidates = {
                    domain: corrected[domain]
                    for domain in disputed
                    if domain in corrected
                }
        except ModelError as error:
            stop_reason = {
                "critic_max_calls": "Проверка списка не завершена: исчерпан лимит обращений к критику.",
                "author_max_calls": "Проверка списка не завершена: исчерпан лимит автора на исправления.",
            }.get(error.code, f"Проверка списка не завершена ({error.code}).")
        confirmed = [approved[domain] for domain in original_order if domain in approved]
        return confirmed[: self.config.top_n], stop_reason or self._ranking_stop
