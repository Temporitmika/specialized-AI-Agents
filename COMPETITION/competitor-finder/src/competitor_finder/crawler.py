"""Crawl main sections and fetch candidate pages within one run."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from threading import Lock
from typing import Self
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from lxml import etree, html
from protego import Protego

from .config import RunConfig
from .inputs import host_of, http_url

_USER_AGENT = "CompetitorFinder"
_MAX_BYTES = 2 * 1024 * 1024
_MAX_REDIRECTS = 20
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
    r"(?:^|[-_\s])(?:nav|navigation|menu|footer|sidebar|cookie|breadcrumbs?)(?:$|[-_\s])",
    re.IGNORECASE,
)
_BLOCKS = {
    "article",
    "blockquote",
    "br",
    "dd",
    "div",
    "dt",
    "figcaption",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "main",
    "p",
    "section",
    "table",
    "td",
    "th",
    "tr",
}


@dataclass(frozen=True)
class Page:
    """Store the final URL, visible text, and links, or the reason for skipping."""

    url: str
    text: str = ""
    links: tuple[str, ...] = ()
    reason: str | None = None


def _address(base: str, ref: str) -> str:
    ref = ref.strip()
    if not ref or any(c.isspace() or ord(c) < 32 or c in "\\\x7f" for c in ref):
        return ""
    try:
        url = urljoin(base, ref)
        if not http_url(url):
            return ""
        path = unquote(urlsplit(url).path)
        if "\\" in path or any(part in {".", ".."} for part in path.split("/")):
            return ""
        return str(httpx.URL(url).copy_with(fragment=None))
    except (ValueError, UnicodeError, httpx.InvalidURL):
        return ""


def _hidden(node) -> bool:
    return (
        not isinstance(node.tag, str)
        or node.tag in _SKIP
        or node.get("role") in {"navigation", "contentinfo", "banner", "complementary"}
        or "hidden" in node.attrib
        or node.get("aria-hidden", "").lower() == "true"
        or bool(_CHROME.search(node.get("class", "") + " " + node.get("id", "")))
    )


def _parse_html(url: str, content: bytes, encoding: str | None) -> Page:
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
        return Page(url, reason="invalid_html")

    base = _address(url, doc.xpath("string((//base[@href])[1]/@href)")) or url
    menu = doc.xpath(
        "//nav//a/@href | //header//a/@href | //*[@role='navigation']//a/@href"
    )
    refs = dict.fromkeys([*menu, *doc.xpath("//a/@href")])
    links = dict.fromkeys(address for ref in refs if (address := _address(base, ref)))
    # The menu links to main sections, but its labels are excluded from quotations.
    for node in list(doc.iterdescendants()):
        if _hidden(node) and node.getparent() is not None:
            node.drop_tree()

    def pieces(node):
        if node.tag in _BLOCKS:
            yield "\n"
        if node.text:
            yield node.text
        for child in node:
            yield from pieces(child)
            if child.tail:
                yield child.tail
        if node.tag in _BLOCKS:
            yield "\n"

    roots = doc.xpath(
        "//*[self::main or @role='main'][not(ancestor::main or ancestor::*[@role='main'])]"
    ) or doc.xpath("//body")
    lines = (line for root in roots for line in "".join(pieces(root)).splitlines())
    text = "\n".join(clean for line in lines if (clean := " ".join(line.split())))
    return Page(url, text, tuple(links), None if text else "empty_text")


class _Skip(Exception):
    """Convey the URL and reason for stopping before the next request."""

    def __init__(self, url: str, reason: str):
        self.url = url
        self.reason = reason
        super().__init__(reason)


class Fetcher:
    """Fetch sites sequentially with shared counters and per-host rules."""

    def __init__(
        self, config: RunConfig, *, transport: httpx.BaseTransport | None = None
    ):
        self.config = config
        self._source = host_of(_address("", config.site.url))
        self._excluded = {
            httpx.URL(host=name).raw_host.decode("ascii")
            for name in config.excluded_domains
        }
        self._candidates: set[str] = set()
        self._lock = Lock()
        self.requests_sent = 0
        self._pages = 0
        self._last_request = 0.0
        self._robots: dict[str, Protego] = {}
        self._client = httpx.Client(
            headers={"User-Agent": _USER_AGENT},
            timeout=config.crawl.timeout_sec,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def __enter__(self) -> Self:
        self._client.__enter__()
        return self

    def __exit__(self, *exc_info) -> None:
        self._client.__exit__(*exc_info)

    @property
    def candidate_sites(self) -> int:
        """Return the number of candidate domains with at least one request started."""
        return len(self._candidates)

    def _request(self, url: str, domain: str, robots: bool):
        if self.requests_sent >= self.config.crawl.max_requests:
            raise _Skip(url, "max_requests")
        if (
            domain != self._source
            and domain not in self._candidates
            and self.candidate_sites >= self.config.max_candidate_sites
        ):
            raise _Skip(url, "max_candidate_sites")
        delay = self.config.crawl.delay_sec - (time.monotonic() - self._last_request)
        if delay > 0:
            time.sleep(delay)
        self._last_request = time.monotonic()
        if domain != self._source:
            self._candidates.add(domain)
        self.requests_sent += 1
        try:
            with self._client.stream("GET", url) as response:
                if response.has_redirect_location:
                    return response, b""
                if robots and response.status_code in (404, 410):
                    return response, b""
                if not response.is_success:
                    if robots and response.status_code in (401, 403):
                        raise _Skip(url, "robots_disallow")
                    raise _Skip(url, f"http_{response.status_code}")
                if (
                    not robots
                    and "html" not in response.headers.get("content-type", "").lower()
                ):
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

    def _fetch(self, url: str, domain: str, *, robots: bool = False):
        seen = set()
        while True:
            if not url or host_of(url) != domain:
                raise _Skip(url, "outside_scope")
            if url in seen:
                raise _Skip(url, "redirect_loop")
            if len(seen) > _MAX_REDIRECTS:
                raise _Skip(url, "redirect_limit")
            seen.add(url)
            if not robots:
                self._check_robots(url, domain)
            response, content = self._request(url, domain, robots)
            if not response.has_redirect_location:
                return response, content
            url = _address(url, response.headers["location"])

    def _check_robots(self, url: str, domain: str) -> None:
        origin = urlsplit(url)._replace(path="", query="", fragment="").geturl()
        if origin not in self._robots:
            _, body = self._fetch(origin + "/robots.txt", domain, robots=True)
            self._robots[origin] = Protego.parse(
                body.decode("utf-8-sig", errors="replace")
            )
        if not self._robots[origin].can_fetch(url, _USER_AGENT):
            raise _Skip(url, "robots_disallow")

    def _read(self, url: str, domain: str) -> Page:
        address = _address("", url)
        if not address:
            return Page(url, reason="invalid_url")
        if host_of(address) != domain:
            return Page(url, reason="outside_scope")
        with self._lock:
            if self._pages >= self.config.crawl.max_pages:
                return Page(url, reason="max_pages")
            try:
                response, content = self._fetch(address, domain)
            except _Skip as stop:
                return Page(stop.url or url, reason=stop.reason)
            self._pages += 1
            return _parse_html(str(response.url), content, response.charset_encoding)

    def read_page(self, url: str, *, candidate: str) -> Page:
        """Fetch a required or additional page of the specified candidate."""
        try:
            host = candidate.lower().rstrip(".").removeprefix("www.")
            domain = httpx.URL(host=host).raw_host.decode("ascii")
        except httpx.InvalidURL:
            return Page(url, reason="invalid_url")
        if not domain or domain == self._source or domain in self._excluded:
            return Page(url, reason="outside_scope")
        return self._read(url, domain)


def crawl(fetcher: Fetcher) -> list[Page]:
    """Fetch the home page and the internal sections it links to."""
    source = fetcher.config.site.url
    domain = fetcher._source
    home = fetcher._read(source, domain)
    pages = [home]
    seen = {source.rstrip("/"), home.url.rstrip("/")}
    for url in home.links:
        key = url.rstrip("/")
        if host_of(url) != domain or key in seen:
            continue
        page = fetcher._read(url, domain)
        pages.append(page)
        if page.reason in {"max_pages", "max_requests"}:
            break
        seen.update((key, page.url.rstrip("/")))
    return pages
