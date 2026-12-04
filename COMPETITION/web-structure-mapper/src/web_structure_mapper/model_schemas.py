"""Describes observations, compact model inputs, and validated results."""

from collections import Counter, defaultdict
from typing import Literal
from urllib.parse import urldefrag, urlsplit

from httpx import URL
from pydantic import BaseModel, ConfigDict, Field


class PathItem(BaseModel):
    """A visible path item with its URL, if the site displays one."""

    label: str
    url: str | None = None


class Observation(BaseModel):
    """Records visible evidence with URLs and page context."""

    id: str
    source_url: str
    label: str
    target_url: str | None
    location: Literal[
        "page", "menu", "submenu", "footer", "html_map", "subsections",
        "breadcrumbs", "toc", "content", "sitemap",
    ]
    path: tuple[PathItem, ...] = ()
    title: str = ""
    excerpt: str = ""
    interface_control: bool | None = None


class Page(BaseModel):
    """Stores a fetched page and indicators of its purpose."""

    url: str
    title: str = ""
    excerpt: str = ""
    kind: Literal["page", "html_map", "product", "article", "document"] = "page"
    redirect_from: tuple[str, ...] = ()


class CrawlSkip(BaseModel):
    """Links the original crawl URL to the reason and location of discovery."""

    url: str
    reason: str
    source_url: str | None = None
    observation_ids: tuple[str, ...] = ()
    failed_url: str | None = None


class SiteCrawl(BaseModel):
    """Returns observations, coverage, and both counters for one site."""

    site: str
    pages: list[Page]
    observations: list[Observation]
    skips: list[CrawlSkip]
    unchecked_branches: list[CrawlSkip]
    pages_read: int
    requests_sent: int
    stop_reason: str


class SectionPath(BaseModel):
    """Stores visible path items and observations supporting its links."""

    items: list[PathItem]
    observation_ids: list[str]


class Section(BaseModel):
    """Groups entries into one section and stores validated paths to it."""

    id: str
    label: str
    url: str | None
    paths: list[SectionPath] = []
    entry_ids: list[str] = []
    evidence_ids: list[str] = []
    parent_status: Literal["родитель установлен", "родитель не установлен"] = "родитель не установлен"


class RowDraft(BaseModel):
    """Matches observed sections and mentions by purpose."""

    purpose: str
    section_ids: list[str]
    evidence_ids: list[str]
    checked_absent: list[str] = []


class Advice(BaseModel):
    """Describes a change and links it to a row and observations from two sites."""

    row_number: int
    kind: Literal["change", "create"]
    change: str
    place: str
    benefit: str
    competitor: str
    difference: str
    evidence_ids: list[str]


class CompareAnswer(BaseModel):
    """Separates comparison results from proposed site changes."""

    rows: list[RowDraft]
    recommendations: list[Advice]


class RejectedRecommendation(BaseModel):
    """Stores a rejected recommendation, the author call number, and the reason for rejection."""

    author_call_id: int
    draft: Advice
    reason: str


class Cell(BaseModel):
    """Identifies sections, evidence, and limits of a conclusion that no counterpart exists."""

    status: Literal["сопоставлено", "не сопоставлено", "не найден в просмотренной части", "недостаточно данных"] = "не сопоставлено"
    section_ids: list[str] = []
    evidence_ids: list[str] = []


class ComparisonRow(BaseModel):
    """Stores a stable row number and supporting evidence for each specified site."""

    number: int
    purpose: str
    cells: dict[str, Cell]
    author_call_ids: list[int]


class KeepAdvice(BaseModel):
    """Justifies retaining a recommendation with references to supplied observations."""

    model_config = ConfigDict(extra="forbid")

    reason: str
    evidence_ids: list[str]


class AuthorDecision(KeepAdvice):
    """Stores the author’s objection to a remark about a specific recommendation version."""

    version: int
    call_id: int


class AuthorResponse(BaseModel):
    """Stores the author’s decision on a remark and the result of revision."""

    action: Literal["revise", "keep", "withdraw"]
    call_id: int
    reason: str | None = None
    evidence_ids: list[str] = []
    advice: Advice | None = None
    result_version: int | None = None


class ReviewRound(BaseModel):
    """Links the reviewed version, critic’s decision, and author’s response."""

    round_number: int
    version: int
    review_call_id: int
    objection: str | None
    author_response: AuthorResponse | None = None
    withdrawal: bool = False
    advice: Advice | None = None


class Recommendation(Advice):
    """Stores the current recommendation version and its discussion history."""

    number: int
    version: int = 1
    links: dict[str, str]
    author_call_ids: list[int]
    last_reviewed_version: int | None = None
    decision: Literal["принята", "замечание"] | None = None
    objection: str | None = None
    review_call_id: int | None = None
    status: Literal[
        "принята", "замечание", "не проверена", "оставлена автором", "исправлена автором",
    ] = "не проверена"
    skip_reason: str | None = None
    author_decision: AuthorDecision | None = None
    review_history: list[ReviewRound] = []

    @property
    def is_final(self) -> bool:
        """Checks whether review of the current recommendation version is complete."""
        last = self.review_history[-1] if self.review_history else None
        if self.status == "исправлена автором":
            response = last.author_response if last else None
            return (
                self.decision == "замечание"
                and bool(self.objection and self.objection.strip())
                and last is not None
                and last.round_number == 3
                and last.objection == self.objection
                and last.review_call_id == self.review_call_id
                and last.version == self.last_reviewed_version == self.version - 1
                and response is not None
                and response.action == "revise"
                and response.call_id in self.author_call_ids
                and response.result_version == self.version
                and bool(response.evidence_ids)
                and response.advice is not None
                and response.advice.model_dump() == self.model_dump(include=set(Advice.model_fields))
            )
        if self.last_reviewed_version != self.version:
            return False
        if self.decision == "принята":
            return self.status == "принята"
        author = self.author_decision
        return (
            self.status == "оставлена автором"
            and self.decision == "замечание"
            and bool(self.objection and self.objection.strip())
            and author is not None
            and author.version == self.version
            and bool(author.reason.strip() and author.evidence_ids)
            and (last is None or (
                last.round_number == 3
                and last.version == self.version
                and last.objection == self.objection
                and last.review_call_id == self.review_call_id
                and last.author_response is not None
                and last.author_response.action == "keep"
                and last.author_response.call_id == author.call_id
            ))
        )


class Decision(BaseModel):
    """Links a recommendation number to a remark or acceptance without a remark."""

    number: int
    objection: str | None


class EmptyReview(BaseModel):
    """Confirms an empty result or links an omission to a supplied row."""

    objection: str | None
    row_number: int | None = None
    evidence_ids: list[str] = []


class ReviewAnswer(BaseModel):
    """Returns decisions on recommendations or a review of an empty result."""

    decisions: list[Decision]
    empty_result: EmptyReview | None = Field(default=None, exclude_if=lambda value: value is None)


class Revision(BaseModel):
    """Revises, withdraws, or justifiably retains a recommendation by number."""

    model_config = ConfigDict(extra="forbid")

    number: int
    advice: Advice | None
    keep: KeepAdvice | None = Field(default=None, exclude_if=lambda value: value is None)
    withdraw: str | None = Field(default=None, exclude_if=lambda value: value is None)
    reason: str | None = Field(default=None, exclude_if=lambda value: value is None)


class EmptyRevision(BaseModel):
    """Proposes a recommendation in response to a remark on an empty result or justifies declining."""

    advice: Advice | None
    reason: str
    evidence_ids: list[str] = []


class ReviseAnswer(BaseModel):
    """Contains the author’s responses on recommendations or an empty result."""

    revisions: list[Revision]
    empty_result: EmptyRevision | None = Field(default=None, exclude_if=lambda value: value is None)


class EmptyReviewRound(BaseModel):
    """Stores the exchange of remarks while the author has no recommendation."""

    round_number: int
    review_call_id: int
    review: EmptyReview
    author_call_id: int | None = None
    author_response: EmptyRevision | None = None


class Limitation(BaseModel):
    """Identifies the phase, sites, and omitted objects for coverage assessment."""

    phase: str
    sites: list[str]
    reason: str
    items: list[str]


class ComparisonPart(BaseModel):
    """Records actual coverage of an incomplete map in one comparison call."""

    section_ids: list[str]
    total_sections: int
    observation_ids: list[str]


class AnalysisData(BaseModel):
    """Stores observations, validated maps, matches, and recommendation versions."""

    crawls: list[SiteCrawl]
    maps: dict[str, list[Section]]
    comparison_parts: dict[int, dict[str, ComparisonPart]] = {}
    rows: list[ComparisonRow] = []
    recommendations: list[Recommendation] = []
    rejected_recommendations: list[RejectedRecommendation] = []
    withdrawn_recommendations: list[Recommendation] = []
    empty_result_history: list[EmptyReviewRound] = []
    limitations: list[Limitation] = []


_SHARED_NAVIGATION = {"menu", "submenu", "footer"}
_NAVIGATION = _SHARED_NAVIGATION | {"html_map", "subsections", "breadcrumbs"}
_CONTROL_FRAGMENTS = {"opencart", "openmembersbar", "submenu"}
_DOCUMENT_EXTENSIONS = (".pdf", ".doc", ".docx", ".odt")
_PathKey = tuple[tuple[str, str | None], ...]
_ControlKey = tuple[str, str]


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".").removeprefix("www.")


def _control_key(obs: Observation) -> _ControlKey | None:
    if not obs.target_url or not obs.label.strip() or obs.interface_control is False:
        return None
    base, fragment = urldefrag(obs.target_url)
    if base == obs.source_url and fragment and (obs.interface_control or fragment in _CONTROL_FRAGMENTS):
        return fragment, " ".join(obs.label.casefold().split())
    return None


def build_site_map(crawl: SiteCrawl) -> list[Section]:
    """Builds sections and their supporting evidence from observations of one site."""
    addresses = {
        alias: page.url for page in crawl.pages for alias in (page.url, *page.redirect_from)
    }
    pages = {page.url: page for page in crawl.pages}
    seed = URL(crawl.site)
    home = urldefrag(str(seed if urlsplit(crawl.site).path else seed.copy_with(path="/")))[0]
    domain = _host(home)
    home = addresses.get(home, home)

    def canonical(url: str) -> str:
        base, fragment = urldefrag(url)
        page = addresses.get(base, base)
        return f"{page}#{fragment}" if fragment else page

    # The item label “Guides” may cause the page to be classified as document.
    # A link from this item to a child page confirms its role in the menu.
    menu_parents = {
        canonical(parent.url)
        for obs in crawl.observations
        if obs.location in _SHARED_NAVIGATION and obs.target_url
        for parent in obs.path[:-1]
        if parent.url and urldefrag(canonical(parent.url))[0] != urldefrag(canonical(obs.target_url))[0]
    }

    def is_material(url: str) -> bool:
        base = urldefrag(url)[0]
        page = pages.get(base)
        if urlsplit(base).path.lower().endswith(_DOCUMENT_EXTENSIONS):
            return True
        if base == home or page is None:
            return False
        if page.kind == "document":
            return url not in menu_parents
        return page.kind in {"article", "product"}

    def path_identity(items: tuple[PathItem, ...]) -> _PathKey:
        return tuple((item.label, canonical(item.url) if item.url else None) for item in items)

    def priority(obs: Observation) -> int:
        if obs.location == "page":
            return 0
        if obs.location in _NAVIGATION:
            return 1
        return 2

    control_pages: dict[tuple[_ControlKey, str], set[str]] = defaultdict(set)
    for obs in crawl.observations:
        if obs.location in _SHARED_NAVIGATION and (control := _control_key(obs)) is not None:
            control_pages[control, obs.location].add(canonical(obs.source_url))
    controls = {key for (key, _), sources in control_pages.items() if len(sources) > 1}

    sections: dict[str | _PathKey | _ControlKey, Section] = {}
    paths: dict[str, dict[_PathKey, SectionPath]] = defaultdict(dict)
    control_targets: dict[tuple[str, str], _ControlKey] = {}
    for obs in sorted(crawl.observations, key=priority):
        navigation = obs.location in _NAVIGATION
        target = canonical(obs.target_url) if obs.target_url else None
        items = tuple((item.label, item.url) for item in obs.path)
        control = _control_key(obs) if obs.location in _SHARED_NAVIGATION else None
        if target is None:
            if not navigation:
                continue
            identity = path_identity(obs.path) or ((obs.label, None),)
        else:
            if _host(target) != domain or (control not in controls and is_material(target)):
                continue
            if not (navigation or obs.location == "page" and target == home
                    or obs.location == "sitemap" and target in pages):
                continue
            if control is not None and control in controls:
                identity = control
                control_targets[target, obs.label] = control
            else:
                identity = target
        label = obs.label or (pages[target].title if target in pages else "") or ("Главная" if target == home else "")
        if not label:
            continue
        section = sections.setdefault(identity, Section(id=obs.id, label=label, url=target))
        section.entry_ids.append(obs.id)
        if navigation and items and items[-1] == (obs.label, obs.target_url):
            if items not in paths[section.id]:
                path = SectionPath(items=list(obs.path), observation_ids=[])
                paths[section.id][items] = path
                section.paths.append(path)
            paths[section.id][items].observation_ids.append(obs.id)
            if len(items) > 1:
                section.parent_status = "родитель установлен"

    material_links: dict[str, set[str]] = {}
    material_owners: dict[str, set[str]] = defaultdict(set)
    for obs in crawl.observations:
        if not obs.target_url:
            continue
        target = canonical(obs.target_url)
        if not is_material(target) or _control_key(obs) in controls:
            continue
        sources: list[str | _PathKey | _ControlKey] = [canonical(obs.source_url)]
        for index, item in enumerate(obs.path[:-1], 1):
            if item.url:
                url = canonical(item.url)
                sources.append(url)
                if (url, item.label) in control_targets:
                    sources.append(control_targets[url, item.label])
            else:
                sources.append(path_identity(obs.path[:index]))
        owners = {sections[key].id for key in sources if key in sections}
        material_links[obs.id] = owners
        material_owners[urldefrag(target)[0]].update(owners)

    evidence = {section.id: dict.fromkeys(section.entry_ids) for section in sections.values()}
    for obs in crawl.observations:
        owners = set(material_links.get(obs.id, ()))
        if obs.location in {"page", "toc", "content"}:
            source = canonical(obs.source_url)
            owners.update(material_owners.get(source, ()))
            if source in sections:
                owners.add(sections[source].id)
            if obs.target_url:
                target = canonical(obs.target_url)
                control = None
                if obs.location == "content" and obs.interface_control is not False:
                    control = control_targets.get((target, obs.label)) or _control_key(obs)
                if control is not None and control in sections:
                    owners.add(sections[control].id)
                elif target in sections:
                    owners.add(sections[target].id)
        for key in owners:
            evidence[key][obs.id] = None
    for section in sections.values():
        section.evidence_ids = list(evidence[section.id])
    return list(sections.values())


def _observation_key(observation: Observation, control: _ControlKey | None) -> tuple:
    target = observation.target_url
    path = tuple((item.label, item.url) for item in observation.path)
    shared_navigation = observation.location in _SHARED_NAVIGATION
    if shared_navigation and control is not None and _control_key(observation) == control:
        if path and path[-1] == (observation.label, target):
            path = (*path[:-1], (observation.label, control[0]))
        target = control[0]
    structure = (
        observation.location,
        observation.label,
        target,
        path,
    )
    if shared_navigation:
        # A site-wide item on different pages follows the same path.
        return structure
    return (*structure, observation.source_url, observation.title, observation.excerpt)


def compact_observations(observations: dict[str, dict] | list[dict]) -> dict:
    """Replaces duplicate excerpts with references within one model input."""
    items = observations.values() if isinstance(observations, dict) else observations
    counts = Counter(item["excerpt"] for item in items if item.get("excerpt"))
    ids = {
        excerpt: f"e{number}"
        for number, excerpt in enumerate((text for text in counts if counts[text] > 1), 1)
    }

    def compact(item: dict) -> dict:
        excerpt_id = ids.get(item.get("excerpt", ""))
        if excerpt_id is None:
            return item.copy()
        result = item.copy()
        del result["excerpt"]
        result["excerpt_id"] = excerpt_id
        return result

    result = {
        "observations": (
            {key: compact(item) for key, item in observations.items()}
            if isinstance(observations, dict)
            else [compact(item) for item in observations]
        ),
    }
    if ids:
        result["excerpts"] = {key: excerpt for excerpt, key in ids.items()}
    return result


def compact_section(section: Section, sources: dict[str, Observation]) -> Section:
    """Reduces repeated entries while preserving distinct paths and evidence references."""
    representatives = {}
    control = _control_key(sources[section.id])

    def unique(keys: list[str]) -> list[str]:
        return list(dict.fromkeys(
            representatives.setdefault(_observation_key(sources[key], control), key) for key in keys
        ))

    unique([section.id])
    entry_ids = unique(section.entry_ids)
    compact_paths: list[SectionPath] = []
    paths: dict[_PathKey, SectionPath] = {}
    for path in section.paths:
        keys = unique(path.observation_ids)
        if control is None or not keys:
            compact_paths.append(path.model_copy(update={"observation_ids": keys}))
            continue
        for key in keys:
            observed = sources[key].path
            items = tuple((item.label, item.url) for item in observed)
            if (compact_path := paths.get(items)) is None:
                compact_path = SectionPath(items=list(observed), observation_ids=[])
                paths[items] = compact_path
                compact_paths.append(compact_path)
            if key not in compact_path.observation_ids:
                compact_path.observation_ids.append(key)
    return section.model_copy(update={
        "entry_ids": entry_ids,
        "paths": compact_paths,
        "evidence_ids": unique(section.evidence_ids),
    })
