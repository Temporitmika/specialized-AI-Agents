"""Selectively reads site pages and records observed navigation."""

from __future__ import annotations

import gzip
import io
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Self
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

import httpx
from lxml import etree, html
from protego import Protego

from .config import CrawlSettings
from .model_schemas import _CONTROL_FRAGMENTS, CrawlSkip, Observation, Page, PathItem, SiteCrawl

_USER_AGENT = "WebStructureMapper"
_MAX_BYTES = 2 * 1024 * 1024
_MAX_REDIRECTS = 20
_LIMITS = {"max_pages", "max_requests"}
_HIDDEN = {"head", "script", "style", "template", "svg", "noscript", "iframe"}
_BREADCRUMB = re.compile(r"breadcrumb|хлебные крошки|навигационная цепочка")
_TOC = re.compile(r"\btoc\b|table[-_ ]of[-_ ]contents|оглавление|содержание")
_MENU = re.compile(r"\b(menu|nav|navigation|navbar|меню)\b")
_MAP = re.compile(r"\bsitemap\b|site[-_ ]map|карта сайта")
_SUBSECTIONS = re.compile(
    r"\b(subsections?|subcategories|subcategory|categories|категории|подкатегории|разделы|подразделы)\b"
)
_PRODUCT = re.compile(
    r"/(?:products?|items?|sku|goods|tovar|товар)/|\b(product|product-card|товар)\b"
)
_ARTICLE = re.compile(r"/(?:articles?|posts?|news)/[^/#?]+|\b(article-card|post-card)\b")
_DOCUMENT_FILE = re.compile(r"\.(?:pdf|docx?|odt)$")
_DOCUMENT = re.compile(r"\b(?:manual|инструкци\w*|руководств\w*|паспорт\w*)\b")
_LIST = {"ol", "ul"}


def _address(base: str, ref: str) -> str:
    ref = ref.strip()
    if not ref or any(c.isspace() or ord(c) < 32 or c in "\\\x7f" for c in ref):
        return ""
    try:
        url = urljoin(base, ref)
        parts = urlsplit(url)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.netloc.endswith(":")
            or parts.port == 0
        ):
            return ""
        path = unquote(parts.path)
        if "\\" in path or any(part in {".", ".."} for part in path.split("/")):
            return ""
        parsed = httpx.URL(url)
        return str(parsed.copy_with(path="/")) if not parts.path else str(parsed)
    except (ValueError, UnicodeError, httpx.InvalidURL):
        return ""


def _key(url: str) -> str:
    return urldefrag(url)[0]


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().rstrip(".").removeprefix("www.")


def _clean(value: str) -> str:
    return " ".join(value.split())


def _text(node) -> str:
    return _clean(" ".join(node.itertext()))


def _label(node) -> str:
    return (
        _text(node)
        or node.get("aria-label", "").strip()
        or node.get("title", "").strip()
        or _clean(" ".join(node.xpath(".//img/@alt")))
    )


def _interface_control(link, target: str, page_url: str, anchors: set[str]) -> bool | None:
    base, fragment = urldefrag(target)
    if base != page_url or not fragment:
        return None
    anchor = unquote(fragment)
    toggle = link.get("data-bs-toggle") or link.get("data-toggle")
    if toggle in {"collapse", "dropdown", "modal", "offcanvas", "tab"} or (
        anchor in link.get("aria-controls", "").split()
        and (link.get("aria-expanded") is not None or link.get("aria-haspopup") not in {None, "false"})
    ):
        return True
    if fragment in _CONTROL_FRAGMENTS and anchor in anchors:
        return False
    return None


def _marker(node) -> str:
    return " ".join(node.get(name, "") for name in ("id", "class", "aria-label", "role", "itemtype")).lower()


def _hidden(node) -> bool:
    return (
        not isinstance(node.tag, str)
        or node.tag in _HIDDEN
        or "hidden" in node.attrib
        or node.get("aria-hidden", "").lower() == "true"
        or bool(re.search(r"(?:^|;)\s*display\s*:\s*none\b", node.get("style", ""), re.I))
    )


def _link_kind(node, target: str, label: str, page: Page) -> str:
    path = urlsplit(target).path.lower()
    if _MAP.search(path + " " + label.lower()):
        return "html_map"
    context = " ".join(
        _marker(part) for part in (node, *node.iterancestors())
        if part.tag not in {"html", "body", "main"}
    )
    document = "document_transition" if page.kind in {"product", "article"} else "document"
    if node.get("download") is not None or _DOCUMENT_FILE.search(path) or _DOCUMENT.search(path):
        return document
    kind = _detail_kind(path)
    if kind == "page" and page.kind != "product" and re.search(
        r"(?:product|item|sku|товар)[-_ ](?:card|item)|schema.org/product", context
    ):
        kind = "product"
    if kind == "page" and _ARTICLE.search(context):
        kind = "article"
    if kind in {"product", "article"}:
        if _SUBSECTIONS.search(context.replace("_", " ")) and not re.search(
            r"(?:product|item|sku|товар)[-_ ](?:card|item)|schema.org/product", context
        ):
            return "page"
        parent = node.getparent()
        nearby = _text(parent) if parent.tag in {"p", "li", "dd", "figcaption"} else (parent.text or "")
        if _DOCUMENT.search((label + " " + nearby[:500]).lower()):
            return kind + "_transition"
    if kind == "page" and _DOCUMENT.search(label.lower()):
        return document
    return kind


def _detail_kind(path: str) -> str:
    if _DOCUMENT_FILE.search(path):
        return "document"
    if _PRODUCT.search(path):
        return "product"
    if _ARTICLE.search(path):
        return "article"
    return "page"

def _own_item(node, base: str) -> tuple[PathItem, object | None] | None:
    if node.text and _clean(node.text):
        return PathItem(label=_clean(node.text)), node
    for child in node:
        if child.tag in _LIST or child.tag == "details":
            break
        label = _label(child)
        if label:
            href = child.get("href") or child.xpath("string((.//a[@href])[1]/@href)")
            return PathItem(label=label, url=_address(base, href) or None), child
    return None


def _location(node, page: Page, main) -> str:
    ancestors = (node, *node.iterancestors())
    # The table of contents and breadcrumb may use the same nav markup as the menu.
    for part in ancestors:
        marker = _marker(part)
        if _BREADCRUMB.search(marker) or part.get("itemprop") == "breadcrumb":
            return "breadcrumbs"
        if _TOC.search(marker):
            return "toc"
    if any(part.tag == "footer" or part.get("role") == "contentinfo" for part in ancestors):
        return "footer"
    if any(part.tag in {"nav", "header"} or _MENU.search(_marker(part).replace("_", " ")) for part in ancestors):
        if main in ancestors and all(part.tag != "header" for part in ancestors):
            refs = next(
                (part.xpath(".//a/@href") for part in ancestors if part.tag == "nav" or part.get("role") == "navigation"),
                [],
            )
            if refs and all(ref.startswith("#") for ref in refs):
                return "toc"
        return "menu"
    if page.kind == "html_map":
        return "html_map"
    if any(_SUBSECTIONS.search(_marker(part).replace("_", " ")) for part in ancestors):
        return "subsections"
    lists = [part for part in ancestors if part.tag in _LIST]
    if lists and page.kind == "page":
        return "subsections"
    return "content"


def _excerpt(node) -> str:
    parts = []
    size = 0
    for part in node.itertext():
        value = _clean(part)
        if value:
            parts.append(value)
            size += len(value) + 1
            if size >= 500:
                break
    return " ".join(parts)[:500]


def _heading_excerpt(heading) -> str:
    parts = [_label(heading)]
    length = len(parts[0])
    for sibling in heading.itersiblings():
        if re.fullmatch(r"h[1-6]", str(sibling.tag)):
            break
        piece = _excerpt(sibling)
        parts.append(piece)
        length += len(piece) + 1
        if length >= 500:
            break
    return _clean(" ".join(parts))[:500]


@dataclass
class _Parsed:
    """Separates page observations from hints for selecting requests."""

    page: Page
    observations: list[tuple[Observation, str]]


class _Skip(Exception):
    """Carries the URL for which the reason for skipping was determined."""

    def __init__(self, url: str, reason: str):
        super().__init__(reason)
        self.url = url
        self.reason = reason


def _parse_html(url: str, content: bytes, encoding: str | None, hint: str) -> _Parsed:
    if encoding is None:
        try:
            content.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            pass
    try:
        doc = html.document_fromstring(content, parser=html.HTMLParser(encoding=encoding))
    except (etree.ParserError, ValueError, LookupError):
        raise _Skip(url, "invalid_html") from None
    base = _address(url, doc.xpath("string((//base[@href])[1]/@href)")) or url
    title_tag = _clean(doc.xpath("string((//title)[1])"))
    for node in list(doc.iterdescendants()):
        if _hidden(node) and node.getparent() is not None:
            node.drop_tree()

    main = next(iter(doc.xpath("//main | //*[@role='main']") or doc.xpath("//body")), doc)
    title = _clean(main.xpath("string((.//h1)[1])")) or title_tag
    kind = "page"
    if hint == "html_map" or _MAP.search(title.lower()):
        kind = "html_map"
    elif main.xpath(".//*[contains(@itemtype, '/Product')]") or any(
        "schema.org/product" in _marker(node) for node in (main, doc)
    ):
        kind = "product"
        if main.xpath(".//*[contains(@itemtype, '/Product')][2]"):
            kind = "page"
    elif main.tag == "article" or main.xpath("./article[not(following-sibling::article)][not(preceding-sibling::article)]"):
        kind = "article"
    elif hint in {"article", "product", "document"}:
        kind = hint

    excerpt = _excerpt(main)
    if not (title or excerpt or doc.xpath("//a[@href]")):
        raise _Skip(url, "empty_text")
    page = Page(url=url, title=title, excerpt=excerpt, kind=kind)
    anchors = set(doc.xpath("//@id | //a/@name"))
    observations = []
    groups = set()
    def add(label, target, location, path=(), hint="page", excerpt=None, interface_control=None):
        observations.append(
            (Observation(
                id="", source_url=url, label=label, target_url=target, location=location,
                path=path, title=title, excerpt=page.excerpt if excerpt is None else excerpt,
                interface_control=interface_control,
            ), hint)
        )

    if title or excerpt:
        add(title, url, "page")
    for heading in main.xpath(".//*[self::h2 or self::h3 or self::h4 or self::h5 or self::h6]"):
        anchor = heading.get("id") or heading.getparent().get("id")
        fragment = _address(url, "#" + anchor) if anchor else None
        if _label(heading):
            add(_label(heading), fragment, "content", excerpt=_heading_excerpt(heading))

    crumbs = defaultdict(list)
    for link in doc.xpath("//a[@href]"):
        target = _address(base, link.get("href"))
        if not target:
            continue
        label = _label(link)
        location = _location(link, page, main)
        if location == "breadcrumbs":
            container = next(
                part for part in (link, *link.iterancestors())
                if _BREADCRUMB.search(_marker(part)) or part.get("itemprop") == "breadcrumb"
            )
            crumbs[container].append(PathItem(label=label, url=target))
            continue
        path = ()
        if location in {"menu", "footer", "html_map", "subsections"}:
            parents = list(link.iterancestors("li", "details"))[::-1]
            parts = []
            for parent in parents:
                item = _own_item(parent, base)
                if not item:
                    continue
                part, owner = item
                if link is owner or owner in link.iterancestors() or (
                    parent.tag == "li" and owner is parent and not any(
                        other.tag in _LIST for other in link.iterancestors() if other.getparent() is parent
                    )
                ):
                    continue
                parts.append(part)
                if part.url is None and parent not in groups:
                    groups.add(parent)
                    add(part.label, None, location, tuple(parts))
            if location == "menu" and parts:
                location = "submenu"
            if location == "subsections" and title and link is not main and main in link.iterancestors():
                parts.insert(0, PathItem(label=title, url=url))
            path = (*parts, PathItem(label=label, url=target))
        add(label, target, location, path, _link_kind(link, target, label, page),
            interface_control=_interface_control(link, target, url, anchors))

    for container, linked in crumbs.items():
        links = list(linked)
        current = container.xpath(
            "(.//*[@aria-current='page' or @aria-current='true'] | .//li[not(.//a) and not(following-sibling::li)])[last()]"
        )
        if not links or _key(links[-1].url) != url:
            name = _label(current[0]) if current else title
            if name:
                links.append(PathItem(label=name, url=url))
        for index, part in enumerate(links):
            add(part.label, part.url, "breadcrumbs", tuple(links[:index + 1]))
    return _Parsed(page, observations)


class Fetcher:
    """Reads resources from one site sequentially, respecting rules and limits."""

    def __init__(self, site: str, settings: CrawlSettings, *, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.site = _key(_address("", site))
        self.requests_sent = 0
        self.pages: dict[str, _Parsed] = {}
        self._domain = _host(self.site)
        self._last_request: float | None = None
        self._robots: dict[str, Protego | _Skip] = {}
        self._targets: dict[tuple[str, str], str | _Skip] = {}
        self.sitemaps: dict[str, None] = {}
        self._client = httpx.Client(
            headers={"User-Agent": _USER_AGENT},
            timeout=settings.timeout_sec,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def __enter__(self) -> Self:
        self._client.__enter__()
        return self

    def __exit__(self, *exc_info) -> None:
        self._client.__exit__(*exc_info)

    def in_scope(self, url: str) -> bool:
        """Checks whether a URL belongs to the site, including its www variant."""
        return bool(url) and _host(url) == self._domain

    def _request(self, url: str, kind: str, crawl_delay: float = 0):
        if self.requests_sent >= self.settings.max_requests_per_site:
            raise _Skip(url, "max_requests")
        if self._last_request is not None:
            delay = max(self.settings.delay_sec, crawl_delay) - (time.monotonic() - self._last_request)
            if delay > 0:
                time.sleep(delay)
        self._last_request = time.monotonic()
        self.requests_sent += 1
        try:
            with self._client.stream("GET", url) as response:
                if response.has_redirect_location:
                    return response, b""
                status = response.status_code
                if kind == "robots" and status in (404, 410):
                    return response, b""
                if not response.is_success:
                    reason = f"http_{status}"
                    if kind == "robots" and status in (401, 403):
                        reason = "robots_disallow"
                    raise _Skip(url, reason)
                media_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if kind == "page" and "html" not in media_type:
                    if media_type not in {
                        "application/pdf", "application/msword", "application/vnd.oasis.opendocument.text",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    }:
                        raise _Skip(url, "non_html")
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    if len(body) + len(chunk) > _MAX_BYTES:
                        raise _Skip(url, "too_large")
                    body.extend(chunk)
                return response, bytes(body)
        except httpx.TimeoutException:
            raise _Skip(url, "timeout") from None
        except (httpx.HTTPError, httpx.InvalidURL):
            raise _Skip(url, "network_error") from None

    def _rules(self, url: str) -> Protego:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            robots_url = origin + "/robots.txt"
            try:
                _, body = self._request_chain(robots_url, "robots", [])
            except _Skip as stop:
                self._robots[origin] = stop
            else:
                rules = Protego.parse(body.decode("utf-8-sig", errors="replace"))
                self._robots[origin] = rules
                for ref in rules.sitemaps:
                    address = _key(_address(origin + "/", ref))
                    if self.in_scope(address):
                        self.sitemaps[address] = None
        rules = self._robots[origin]
        if isinstance(rules, _Skip):
            raise rules
        if not rules.can_fetch(url, _USER_AGENT):
            raise _Skip(url, "robots_disallow")
        return rules

    def _request_chain(self, url: str, kind: str, chain: list[str]):
        while True:
            if not self.in_scope(url):
                raise _Skip(url, "outside_scope")
            if url in chain:
                raise _Skip(url, "redirect_loop")
            if len(chain) > _MAX_REDIRECTS:
                raise _Skip(url, "redirect_limit")
            chain.append(url)
            cached = self._targets.get((kind, url))
            if isinstance(cached, _Skip):
                raise cached
            if cached is not None:
                return cached, b""
            if kind != "robots" and self.requests_sent >= self.settings.max_requests_per_site:
                raise _Skip(url, "max_requests")
            rules = self._rules(url) if kind != "robots" else None
            delay = float(rules.crawl_delay(_USER_AGENT) or 0) if rules else 0
            response, content = self._request(url, kind, delay)
            if not response.has_redirect_location:
                return response, content
            url = _key(_address(url, response.headers["location"]))

    def read_page(self, url: str, hint: str = "page") -> _Parsed:
        """Reads a page or returns a previously obtained redirect result."""
        url = _key(url)
        previous = self._targets.get(("page", url))
        if isinstance(previous, _Skip):
            raise previous
        if previous is not None:
            return self.pages[previous]
        if len(self.pages) >= self.settings.max_pages_per_site:
            raise _Skip(url, "max_pages")
        chain: list[str] = []
        try:
            response, content = self._request_chain(url, "page", chain)
            if isinstance(response, str):
                final = response
            else:
                final = _key(str(response.url))
                if "html" in response.headers.get("content-type", "").lower():
                    parsed = _parse_html(final, content, response.charset_encoding, hint)
                else:
                    parsed = _Parsed(Page(url=final, kind="document"), [])
                self.pages[final] = parsed
        except _Skip as stop:
            if stop.reason not in _LIMITS:
                self._targets.update({("page", address): stop for address in chain})
            raise
        self._targets.update({("page", address): final for address in (*chain, final)})
        page = self.pages[final].page
        page.redirect_from = tuple(dict.fromkeys((*page.redirect_from, *(
            address for address in chain if address != final
        ))))
        return self.pages[final]

    def find_page(self, url: str) -> Page | None:
        """Finds a fetched page by its original or final URL."""
        final = self._targets.get(("page", _key(url)))
        return self.pages[final].page if isinstance(final, str) else None

    def read_sitemap(self, url: str) -> tuple[str, str, list[str]]:
        """Returns URLs from an XML sitemap or links to child sitemaps."""
        chain: list[str] = []
        response, content = self._request_chain(url, "sitemap", chain)
        if isinstance(response, str):
            return response, "", []
        final = str(response.url)
        try:
            if content.startswith(b"\x1f\x8b"):
                with gzip.GzipFile(fileobj=io.BytesIO(content)) as stream:
                    content = stream.read(_MAX_BYTES + 1)
                if len(content) > _MAX_BYTES:
                    raise _Skip(final, "too_large")
            root = etree.fromstring(
                content, parser=etree.XMLParser(resolve_entities=False, no_network=True)
            )
            kind = etree.QName(root).localname
            if kind not in {"urlset", "sitemapindex"}:
                raise ValueError
        except (etree.XMLSyntaxError, ValueError, OSError, EOFError):
            raise _Skip(final, "invalid_sitemap") from None
        locations = [
            address
            for loc in root.xpath("./*[local-name()='url' or local-name()='sitemap']/*[local-name()='loc']")
            if self.in_scope(address := _address(final, loc.text or ""))
        ]
        self._targets.update({("sitemap", address): final for address in (*chain, final)})
        return final, kind, locations


@dataclass
class _Candidate:
    """Records the reason for fetching and referral sources from all entry points."""

    hint: str
    observations: list[Observation]


def _schedule(
    fetcher: Fetcher,
    observation: Observation,
    hint: str,
    queues: tuple[dict[str, _Candidate], ...],
    known: set[str],
    detail_urls: set[str],
) -> None:
    target = observation.target_url
    if target is None or not fetcher.in_scope(target):
        return
    url = _key(target)
    location = observation.location
    sections, xml_candidates, details = queues
    transition = hint.endswith("_transition")
    hint = hint.removesuffix("_transition")
    structural = (
        hint == "html_map"
        or location in {"menu", "submenu", "footer", "breadcrumbs"}
        or (location in {"html_map", "subsections"} and hint == "page")
    )
    if url in known:
        return
    if structural:
        earlier = xml_candidates.pop(url, None) or details.pop(url, None)
        candidate = sections.setdefault(url, earlier or _Candidate(hint, []))
        candidate.hint = hint
    elif url in sections:
        candidate = sections[url]
    elif location == "sitemap":
        if url in detail_urls or _detail_kind(urlsplit(url).path.lower()) != "page":
            return
        candidate = xml_candidates.setdefault(url, _Candidate(hint, []))
    elif hint in {"document", "product", "article"}:
        detail_urls.add(url)
        earlier = xml_candidates.pop(url, None)
        if not transition or location == "toc":
            return
        candidate = details.setdefault(url, earlier or _Candidate(hint, []))
        candidate.hint = hint
    else:
        return
    candidate.observations.append(observation)


def _branch(url: str, candidate: _Candidate, reason: str, failed_url: str | None = None) -> CrawlSkip:
    return CrawlSkip(
        url=url, reason=reason, failed_url=failed_url,
        source_url=candidate.observations[0].source_url if candidate.observations else None,
        observation_ids=tuple(obs.id for obs in candidate.observations),
    )


def crawl_site(site: str, settings: CrawlSettings, *, transport: httpx.BaseTransport | None = None) -> SiteCrawl:
    """Collects site navigation, then checks additional sections and links."""
    observations: list[Observation] = []
    skips: list[CrawlSkip] = []
    unchecked: list[CrawlSkip] = []
    stop_reason = "exhausted"
    known = set()
    detail_urls: set[str] = set()
    sections: dict[str, _Candidate] = {}
    xml_candidates: dict[str, _Candidate] = {}
    details: dict[str, _Candidate] = {}
    queues = (sections, xml_candidates, details)
    sitemap_checked = set()
    processed_pages = set()

    def record(observation: Observation, hint: str):
        observation.id = f"{site}::o{len(observations) + 1}"
        observations.append(observation)
        _schedule(fetcher, observation, hint, queues, known, detail_urls)

    with Fetcher(site, settings, transport=transport) as fetcher:
        sections[fetcher.site] = _Candidate("page", [])
        while True:
            sitemap = next((url for url in fetcher.sitemaps if url not in sitemap_checked), None)
            if (
                fetcher.site in known and sitemap is not None
                and len(fetcher.pages) < settings.max_pages_per_site
                and (not sitemap_checked or not sections)
            ):
                sitemap_checked.add(sitemap)
                try:
                    final, kind, locations = fetcher.read_sitemap(sitemap)
                except _Skip as error:
                    if error.reason not in {"http_404", "http_410"}:
                        skip = CrawlSkip(url=sitemap, reason=error.reason, failed_url=error.url)
                        skips.append(skip)
                        unchecked.append(skip)
                    if error.reason in _LIMITS:
                        stop_reason = error.reason
                        break
                else:
                    sitemap_checked.add(final)
                    if kind == "sitemapindex":
                        fetcher.sitemaps.update(dict.fromkeys(map(_key, locations)))
                    else:
                        for url in locations:
                            record(Observation(
                                id="", source_url=final, label="", target_url=url, location="sitemap",
                            ), "page")
                continue

            queue = next((queue for queue in queues if queue), None)
            if queue is None:
                if sitemap is not None and len(fetcher.pages) >= settings.max_pages_per_site:
                    stop_reason = "max_pages"
                break
            url = next(iter(queue))
            candidate = queue.pop(url)
            known.add(url)
            try:
                parsed = fetcher.read_page(url, candidate.hint)
            except _Skip as error:
                skip = _branch(url, candidate, error.reason, error.url)
                skips.append(skip)
                unchecked.append(skip)
                if error.reason in _LIMITS:
                    stop_reason = error.reason
                    break
                if url == fetcher.site:
                    stop_reason = error.reason
                continue
            page = parsed.page
            known.add(page.url)
            if page.url in processed_pages:
                continue
            processed_pages.add(page.url)
            if url == fetcher.site and not fetcher.sitemaps:
                fetcher.sitemaps[_key(_address(page.url, "/sitemap.xml"))] = None
            for observation, hint in parsed.observations:
                record(observation, hint)

        for observation in observations:
            if observation.location != "sitemap" or observation.target_url is None:
                continue
            page = fetcher.find_page(observation.target_url)
            if page is not None:
                observation.label = observation.title = page.title
                observation.excerpt = page.excerpt

        if stop_reason in _LIMITS:
            for queue in queues:
                unchecked.extend(
                    _branch(url, candidate, stop_reason)
                    for url, candidate in queue.items()
                    if fetcher.find_page(url) is None
                )
            unchecked.extend(
                CrawlSkip(url=url, reason=stop_reason)
                for url in fetcher.sitemaps if url not in sitemap_checked
            )

        return SiteCrawl(
            site=site, pages=[parsed.page for parsed in fetcher.pages.values()],
            observations=observations, skips=skips, unchecked_branches=unchecked,
            pages_read=len(fetcher.pages), requests_sent=fetcher.requests_sent,
            stop_reason=stop_reason,
        )
