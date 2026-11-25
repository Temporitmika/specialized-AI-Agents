"""Crawl a site section within a shared request budget and extract its main text."""

from __future__ import annotations

import heapq
import itertools
import re
import time
from collections import Counter, deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from lxml import etree, html
from protego import Protego

TRACKING_PARAMS = {
    "gclid",
    "gclsrc",
    "dclid",
    "fbclid",
    "yclid",
    "msclkid",
    "ttclid",
    "twclid",
    "igshid",
    "mc_cid",
    "mc_eid",
    "_openstat",
    "ysclid",
    "wbraid",
    "gbraid",
    "_ga",
    "yadclid",
    "rb_clickid",
}
_USER_AGENT = "SEOCoreKeywords"
_KINDS = {
    "article": (
        "article",
        "blog",
        "guide",
        "how to",
        "инструкц",
        "стать",
        "блог",
        "как ",
    ),
    "product": (
        "product",
        "catalog",
        "shop",
        "buy ",
        "каталог",
        "товар",
        "купить",
        "продаём",
    ),
    "service": (
        "service",
        "repair",
        "book ",
        "услуг",
        "ремонт",
        "запис",
        "заказ",
        "заявк",
    ),
}
_BLOCKS = {
    "article",
    "aside",
    "blockquote",
    "body",
    "dd",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "main",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SKIP = {
    "head",
    "script",
    "style",
    "template",
    "svg",
    "noscript",
    "iframe",
    "nav",
    "footer",
    "header",
    "aside",
}
_CHROME = re.compile(
    r"(?:^|[-_\s])(?:nav|navigation|menu|footer|sidebar|cookie|breadcrumb|breadcrumbs)(?:$|[-_\s])",
    re.IGNORECASE,
)


def is_tracking(key: str) -> bool:
    """Identify tracking parameters regardless of case."""
    k = key.lower()
    return k.startswith("utm_") or k in TRACKING_PARAMS


def normalize(url: str) -> str:
    """Return a page key that preserves path case and non-tracking parameters."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    if scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/") or "/"
    query = urlencode(
        sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not is_tracking(k)
        )
    )
    return urlunsplit((scheme, netloc, path, query, ""))


def bare_host(host: str) -> str:
    """Remove a leading www prefix and preserve other subdomains."""
    return host.removeprefix("www.")


def _address(base: str, ref: str) -> str:
    ref = ref.strip()
    if not ref or any(c.isspace() or ord(c) < 32 or c in "\\\x7f" for c in ref):
        return ""
    try:
        p = urlsplit(urljoin(base, ref))
        if (
            p.scheme not in {"http", "https"}
            or not p.hostname
            or p.username is not None
            or p.port == 0
            or p.netloc.endswith(":")
        ):
            return ""
        path = unquote(p.path)
        if "\\" in path or any(s in {".", ".."} for s in path.split("/")):
            return ""
        return str(httpx.URL(p._replace(fragment="").geturl()))
    except (ValueError, UnicodeError, httpx.InvalidURL):
        return ""


def _kind(text: str) -> str:
    folded = text.casefold()
    return next(
        (name for name, words in _KINDS.items() if any(w in folded for w in words)),
        "other",
    )


@dataclass
class Page:
    """Text and headings from the final page after redirects."""

    url: str
    title: str = ""
    headings: tuple[str, ...] = ()
    text: str = ""
    kind: str = "other"


@dataclass
class SiteData:
    """Track discovered URLs, pages read, and reasons for incomplete coverage."""

    site: str
    section: str = "/"
    pages: dict[str, Page] = field(default_factory=dict)
    discovered: set[str] = field(default_factory=set)
    errors: dict[str, str] = field(default_factory=dict)
    blocked: dict[str, str] = field(default_factory=dict)
    remaining: list[str] = field(default_factory=list)
    requests: int = 0
    limit: str | None = None

    @property
    def target_pages(self) -> list[Page]:
        """Return pages with text available for checking quotations."""
        return [page for page in self.pages.values() if page.text]


@dataclass(frozen=True)
class _Block:
    """Text, role, and position used to identify repeated page elements."""

    position: str
    text: str
    heading: bool
    in_content: bool = field(compare=False)


def _chrome(node) -> bool:
    tag = node.tag
    if not isinstance(tag, str):
        return True
    role = node.get("role", "")
    return (
        tag in _SKIP
        or role in {"navigation", "contentinfo", "banner", "complementary"}
        or "hidden" in node.attrib
        or node.get("aria-hidden", "").lower() == "true"
        or bool(_CHROME.search(node.get("class", "") + " " + node.get("id", "")))
    )


def _parse_html(response: httpx.Response, page: Page):
    content = response.content
    encoding = response.charset_encoding
    if encoding is None:
        try:
            content.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            pass
    try:
        doc = html.document_fromstring(
            content, parser=html.HTMLParser(encoding=encoding)
        )
    except (etree.ParserError, ValueError, LookupError):
        return [], [], False
    page.title = " ".join(doc.xpath("string(//title[1])").split())
    base = str(response.url)
    base_refs = doc.xpath("//base[@href][1]/@href")
    if base_refs:
        base = _address(base, base_refs[0]) or base
    links = []
    for anchor in doc.xpath("//a[@href]"):
        url = _address(base, anchor.get("href"))
        if url:
            is_nav = any(_chrome(parent) for parent in anchor.iterancestors())
            links.append((url, " ".join(anchor.text_content().split()), is_nav))
    roots = set(doc.xpath("//main|//*[@role='main']"))
    blocks = []
    tree = doc.getroottree()

    def walk(node, owner, words):
        if _chrome(node):
            return
        boundary = node.tag in _BLOCKS
        if boundary:
            flush(owner, words)
            owner = node
        if node.text:
            words.append(node.text)
        for child in node:
            if child.tag == "br":
                words.append(" ")
            else:
                walk(child, owner, words)
            if child.tail:
                words.append(child.tail)
        if boundary:
            flush(owner, words)

    def flush(owner, words):
        value = " ".join("".join(words).split())
        words.clear()
        if value:
            in_content = (
                not roots
                or owner in roots
                or any(n in roots for n in owner.iterancestors())
            )
            blocks.append(
                _Block(tree.getpath(owner), value, owner.tag in _HEADINGS, in_content)
            )

    for body in doc.xpath("//body"):
        walk(body, body, [])
    return links, blocks, bool(doc.xpath("//article"))


def _finish_pages(site: SiteData, materials: dict) -> None:
    occurrences = Counter(
        block for blocks, _ in materials.values() for block in set(blocks)
    )
    # Text repeated in the same position on most pages is usually boilerplate.
    threshold = max(2, (2 * len(materials) + 2) // 3)
    for url, (blocks, article) in materials.items():
        page = site.pages[url]
        own = [
            block
            for block in blocks
            if block.in_content and occurrences[block] < threshold
        ]
        page.headings = tuple(block.text for block in own if block.heading)
        if any(not block.heading for block in own):
            page.text = "\n".join(block.text for block in own)
            page.kind = "article" if article else _kind(page.text)


class _Stop(Exception):
    """Carry the reason a fetch stopped before the next request."""

    def __init__(self, url, reason):
        self.url = url
        self.reason = reason


class Fetcher:
    """Apply scope, delay, and request limits to each HTTP hop."""

    def __init__(self, site, max_requests, delay, timeout, transport):
        self.site = site
        self.max_requests = max_requests
        self.delay = delay
        self.last_request = 0.0
        self.host = bare_host(urlsplit(normalize(_address("", site.site))).netloc)
        self.robots = None
        self.client = httpx.Client(
            verify=True,
            follow_redirects=False,
            timeout=timeout,
            transport=transport,
            headers={"User-Agent": _USER_AGENT},
        )

    def close(self) -> None:
        """Close the HTTP transport when the crawl finishes."""
        self.client.close()

    def allows(self, url: str, section: bool) -> bool:
        """Check the site boundary and, if requested, the section boundary."""
        if not url or bare_host(urlsplit(normalize(url)).netloc) != self.host:
            return False
        path = unquote(urlsplit(url).path).rstrip("/") or "/"
        root = self.site.section
        return not section or root == "/" or path == root or path.startswith(root + "/")

    def get(self, url, *, read_robots=False, settled=None):
        """Follow allowed redirects and count each request before sending it."""
        seen = set()
        chain_keys = set()
        page = settled is not None
        while True:
            if not self.allows(url, page):
                raise _Stop(url, "outside_scope")
            key = normalize(url)
            if page:
                self.site.discovered.add(key)
                if key in settled and key not in chain_keys:
                    raise _Stop(url, "already_processed")
            if (
                self.robots is not None
                and not read_robots
                and not self.robots.can_fetch(url, _USER_AGENT)
            ):
                raise _Stop(url, "robots")
            if url in seen:
                raise _Stop(url, "redirect_loop")
            if self.site.requests >= self.max_requests:
                raise _Stop(url, "max_requests")
            seen.add(url)
            if page:
                settled.add(key)
                chain_keys.add(key)
            wait = self.delay - (time.monotonic() - self.last_request)
            if wait > 0:
                time.sleep(wait)
            self.last_request = time.monotonic()
            self.site.requests += 1
            try:
                response = self.client.get(url)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise _Stop(url, type(exc).__name__) from exc
            if not response.has_redirect_location:
                return response
            url = _address(str(response.url), response.headers["location"])


def _record_stop(site, start, exc):
    if exc.reason in {"robots", "outside_scope"}:
        site.blocked[start] = exc.reason
    elif exc.reason == "max_requests":
        site.limit = exc.reason
    elif exc.reason != "already_processed":
        site.errors[start] = exc.reason


def _maps(fetcher: Fetcher):
    site = fetcher.site
    robots_url = _address(site.site, "/robots.txt")
    maps = []
    try:
        response = fetcher.get(robots_url, read_robots=True)
        if response.status_code == 200:
            fetcher.robots = Protego.parse(response.text)
            maps = list(fetcher.robots.sitemaps)
        elif response.status_code >= 500:
            site.errors[robots_url] = f"http_{response.status_code}"
            site.limit = "robots_unavailable"
            return
    except _Stop as exc:
        _record_stop(site, robots_url, exc)
        site.limit = site.limit or "robots_unavailable"
        return
    queue = deque(_address(robots_url, ref) for ref in maps or ["/sitemap.xml"])
    seen = set()
    while queue and site.limit is None:
        url = queue.popleft()
        if not url or normalize(url) in seen:
            continue
        seen.add(normalize(url))
        try:
            response = fetcher.get(url)
        except _Stop as exc:
            _record_stop(site, url, exc)
            continue
        if response.status_code != 200:
            if response.status_code not in (404, 410) or maps:
                site.errors[url] = f"http_{response.status_code}"
            continue
        base = str(response.url)
        try:
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            root = etree.fromstring(response.content, parser)
            name = etree.QName(root).localname
        except (etree.XMLSyntaxError, ValueError):
            name = ""
        if name in {"sitemapindex", "urlset"}:
            for ref in root.xpath("./*/*[local-name()='loc']/text()"):
                addr = _address(base, ref.strip())
                if name == "sitemapindex":
                    queue.append(addr)
                else:
                    yield addr, "", False
        elif "html" in response.headers.get("content-type", "").lower():
            links, _, _ = _parse_html(response, Page(url))
            yield from links
        else:
            site.errors[url] = "invalid_sitemap"


def crawl(
    site: str,
    *,
    section: str = "/",
    priorities: Sequence[str] = (),
    max_pages: int = 300,
    max_requests: int = 900,
    delay_sec: float = 0.5,
    timeout_sec: float = 45,
    transport: httpx.BaseTransport | None = None,
) -> SiteData:
    """Crawl the selected section and report coverage and any limits reached."""
    if type(max_pages) is not int or not 1 <= max_pages <= 300:
        raise ValueError("max_pages must be an integer between 1 and 300")
    if (
        type(max_requests) is not int
        or max_requests < 1
        or delay_sec < 0
        or timeout_sec <= 0
    ):
        raise ValueError("Invalid request budget, delay, or timeout")
    if (
        not _address("", site)
        or not section.startswith("/")
        or section.startswith("//")
    ):
        raise ValueError("Expected an HTTP(S) URL and a root-relative section path")
    if (
        urlsplit(section).query
        or urlsplit(section).fragment
        or not _address("", site.rstrip("/") + section)
    ):
        raise ValueError("Invalid section path")
    start_url = _address(site, section)
    data = SiteData(site=site, section=unquote(section).rstrip("/") or "/")
    fetcher = Fetcher(data, max_requests, delay_sec, timeout_sec, transport)
    preferred = [p.casefold() for p in priorities if p.strip()]
    heap, pending, settled, materials = [], {}, set(), {}
    counter = itertools.count()

    def offer(url, anchor="", is_nav=False, start=False):
        if not fetcher.allows(url, True):
            return
        key = normalize(url)
        data.discovered.add(key)
        if key in settled:
            return
        hint = unquote(urlsplit(url).path) + " " + anchor
        kind = _kind(hint)
        preferred_link = any(p in hint.casefold() for p in preferred)
        rank = {"service": 1, "product": 1, "other": 2, "article": 3}[kind]
        if preferred_link:
            rank = 0
        if start:
            rank = -1
        priority = rank, int(is_nav)
        if key in pending and pending[key][:2] <= priority:
            return
        item = (*priority, next(counter), key, url)
        pending[key] = item
        heapq.heappush(heap, item)

    try:
        offer(start_url, start=True)
        for link in _maps(fetcher):
            offer(*link)
        while pending and data.limit is None:
            item = heapq.heappop(heap)
            _, _, _, key, url = item
            if pending.get(key) != item:
                continue
            if key in settled:
                del pending[key]
                continue
            if len(data.pages) >= max_pages or data.requests >= max_requests:
                data.limit = (
                    "max_pages" if len(data.pages) >= max_pages else "max_requests"
                )
                break
            del pending[key]
            try:
                response = fetcher.get(url, settled=settled)
            except _Stop as exc:
                _record_stop(data, key, exc)
                if exc.reason == "max_requests":
                    settled.discard(normalize(exc.url))
                    offer(exc.url)
                    break
                settled.add(key)
                if exc.reason == "robots" and exc.url:
                    blocked = normalize(exc.url)
                    data.blocked[blocked] = "robots"
                    pending.pop(blocked, None)
                    settled.add(blocked)
                continue
            final = normalize(str(response.url))
            pending.pop(final, None)
            if not response.is_success:
                data.errors[final] = f"http_{response.status_code}"
                continue
            if "html" not in response.headers.get("content-type", "").lower():
                data.errors[final] = "non_html"
                continue
            # The normalized key can drop a trailing slash that matters to the server.
            page = Page(str(response.url))
            data.pages[final] = page
            links, blocks, article = _parse_html(response, page)
            materials[final] = blocks, article
            for link in links:
                offer(*link)
        data.remaining = [
            item[3] for item in sorted(pending.values()) if item[3] not in settled
        ]
        _finish_pages(data, materials)
        return data
    finally:
        fetcher.close()
