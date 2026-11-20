"""Crawl the site and parse pages during data collection."""

from __future__ import annotations

import json
import logging
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from lxml import etree
from lxml import html as lxml_html
from protego import Protego

log = logging.getLogger("seo_report")

# Advertising tracking keys are fixed; removing them must not alter path case.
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

SKIP_SCHEMES = ("mailto:", "tel:", "javascript:", "data:", "sms:", "callto:", "ftp:")

# Auxiliary checks share one request budget across the entire crawl.
PROBE_LIMIT = 200


def is_tracking(key: str) -> bool:
    """Identify tracking parameters case-insensitively."""
    k = key.lower()
    return k.startswith("utm_") or k in TRACKING_PARAMS


def normalize(url: str) -> str:
    """Build a page key without fragments, tracking keys or trailing slashes.

    Lowercase the scheme and host, sort query parameters and preserve path case."""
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


def http_url_key(url: str) -> str:
    """Формирует ключ без фрагмента, сохраняя слэши пути и строку запроса."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    if scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def bare_host(host: str) -> str:
    """Strip a leading www label without changing other subdomains."""
    return host[4:] if host.startswith("www.") else host


def folder_host(host: str) -> str:
    """Make a lowercase, punycode folder name with hyphen separators."""
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    out = "".join(ch if ch.isalnum() or ch == "-" else "-" for ch in host.lower())
    return out.strip("-")


@dataclass
class Page:
    """Store HTTP observations and parsed content for a normalized page key."""

    url: str  # normalized key
    depth: int
    final_url: str = ""
    status: int | None = None
    redirect_chain: list[str] = field(default_factory=list)
    ttfb_ms: float | None = None
    content_type: str = ""
    is_html: bool = False
    error: str | None = None
    title: str | None = None
    description: str | None = None
    canonical: str | None = None
    meta_robots: str | None = None
    x_robots_tag: str | None = None
    lang: str | None = None
    viewport: str | None = None
    headings: dict[str, list[str]] = field(default_factory=dict)
    hreflang: list[dict] = field(default_factory=list)
    og: dict[str, str] = field(default_factory=dict)
    twitter: dict[str, str] = field(default_factory=dict)
    jsonld: list = field(default_factory=list)
    images: list[dict] = field(default_factory=list)
    links_internal: list[str] = field(default_factory=list)
    links_external: list[str] = field(default_factory=list)
    text: str = ""
    word_count: int = 0
    insecure_resources: list[str] = field(default_factory=list)

    @property
    def ok_html(self) -> bool:
        """Accept only HTTP 200 responses identified as HTML."""
        return self.status == 200 and self.is_html


@dataclass
class SiteData:
    """Store crawl observations and site-level probe results."""

    site: str  # configured site address
    host: str
    pages: dict[str, Page] = field(default_factory=dict)
    robots_status: int | None = None
    robots_text: str = ""
    robots_error: str | None = None
    robots_sitemaps: list[str] = field(default_factory=list)
    robots_blocked: list[str] = field(default_factory=list)
    sitemap_url: str | None = None
    sitemap_status: int | None = None
    sitemap_error: str | None = None
    sitemap_urls: list[str] = field(default_factory=list)
    home_variants: list[dict] = field(default_factory=list)
    soft404: dict = field(default_factory=dict)
    cert: dict = field(default_factory=dict)
    js_rendered: bool = False

    @property
    def html_pages(self) -> list[Page]:
        """Return successful HTML pages in crawl order."""
        return [p for p in self.pages.values() if p.ok_html]


# HTML parsing


def parse_html(page: Page, content: bytes, base_url: str) -> None:
    """Populate page fields from HTML while preserving the raw canonical value."""
    try:
        doc = lxml_html.document_fromstring(content)
    except (etree.ParserError, ValueError):
        page.error = "html_parse_error"
        return
    # Capture canonical before resolving links: A6 distinguishes relative URLs.
    canonical_raw = doc.xpath("//link[@rel='canonical']/@href")
    doc.make_links_absolute(base_url, resolve_base_href=True)

    def first(xpath: str) -> str | None:
        found = doc.xpath(xpath)
        if not found:
            return None
        value = found[0]
        value = value if isinstance(value, str) else value.text_content()
        return value.strip() or None

    page.title = first("//head/title")
    page.description = first(
        "//meta[translate(@name,'DESCRIPTION','description')='description']/@content"
    )
    page.canonical = (
        canonical_raw[0].strip() if canonical_raw and canonical_raw[0].strip() else None
    )
    page.meta_robots = first(
        "//meta[translate(@name,'ROBTS','robts')='robots']/@content"
    )
    page.lang = first("//html/@lang")
    page.viewport = first("//meta[@name='viewport']/@content")

    page.headings = {
        level: [h.text_content().strip() for h in doc.xpath(f"//{level}")]
        for level in ("h1", "h2", "h3", "h4", "h5", "h6")
    }
    page.hreflang = [
        {"lang": (el.get("hreflang") or "").lower(), "href": el.get("href") or ""}
        for el in doc.xpath("//link[@rel='alternate'][@hreflang]")
    ]
    for el in doc.xpath("//meta[@property or @name]"):
        key = (el.get("property") or el.get("name") or "").lower()
        value = (el.get("content") or "").strip()
        if key.startswith("og:"):
            page.og[key] = value
        elif key.startswith("twitter:"):
            page.twitter[key] = value
    if page.og.get("og:image"):
        page.og["og:image"] = urljoin(base_url, page.og["og:image"])

    for el in doc.xpath("//script[@type='application/ld+json']"):
        raw = (el.text_content() or "").strip()
        if not raw:
            continue
        try:
            page.jsonld.append(json.loads(raw))
        except json.JSONDecodeError:
            page.jsonld.append({"__invalid__": raw[:200]})

    page.images = [
        {
            "src": (el.get("src") or el.get("data-src") or "").strip(),
            "alt": el.get("alt"),
        }
        for el in doc.xpath("//img")
    ]

    host = urlsplit(page.url).hostname or ""
    internal, external = [], []
    for href in doc.xpath("//a[@href]/@href"):
        href = href.strip()
        if not href or href.startswith("#") or href.lower().startswith(SKIP_SCHEMES):
            continue
        target = urlsplit(href)
        if target.scheme not in ("http", "https"):
            continue
        if bare_host(target.hostname or "") == bare_host(host):
            internal.append(normalize(href))
        else:
            external.append(href)
    page.links_internal = list(dict.fromkeys(internal))
    page.links_external = list(dict.fromkeys(external))

    if urlsplit(page.final_url or page.url).scheme == "https":
        page.insecure_resources = [
            url
            for url in doc.xpath(
                "//img/@src | //script/@src | //link/@href | //iframe/@src"
            )
            if url.lower().startswith("http://")
        ]

    for el in doc.xpath("//script | //style | //noscript | //template"):
        el.getparent().remove(el)
    page.text = " ".join(doc.text_content().split())
    page.word_count = len(page.text.split())


# Requests


class Fetcher:
    """Fetch pages with request pacing and a cache of auxiliary probes."""

    def __init__(self, crawl_cfg, site: str = "") -> None:
        self.delay = crawl_cfg.delay_sec
        # Only requests to the audited host need its configured pacing delay.
        self.site_host = bare_host((urlsplit(site).hostname or "").lower())
        self.client = httpx.Client(
            follow_redirects=True,
            timeout=crawl_cfg.timeout_sec,
            headers={"User-Agent": crawl_cfg.user_agent},
            # An expired site certificate is a C9 finding, not a reason to stop crawling.
            verify=False,
        )
        self.last_request = 0.0
        self.probes: dict[str, dict] = {}
        self.probe_count = 0

    def close(self) -> None:
        """Close the HTTP client."""
        self.client.close()

    def get(self, url: str, method: str = "GET", polite: bool = True) -> httpx.Response:
        """Send a request, optionally applying the configured pacing delay."""
        if polite:
            wait = self.delay - (time.monotonic() - self.last_request)
            if wait > 0:
                time.sleep(wait)
            self.last_request = time.monotonic()
        return self.client.request(method, url)

    def probe(self, url: str) -> dict:
        """Probe an auxiliary URL with caching and a shared request budget."""
        key = http_url_key(url)
        if key in self.probes:
            return self.probes[key]
        if self.probe_count >= PROBE_LIMIT:
            return {"status": None, "error": "probe_limit", "redirects": 0}
        self.probe_count += 1
        own = bare_host((urlsplit(url).hostname or "").lower()) == self.site_host
        try:
            response = self.get(url, method="HEAD", polite=own)
            if response.status_code in (405, 501):
                response = self.get(url, polite=own)
            result = {
                "status": response.status_code,
                "final_url": str(response.url),
                "redirects": len(response.history),
                "error": None,
            }
        except httpx.HTTPError as exc:
            result = {
                "status": None,
                "final_url": url,
                "redirects": 0,
                "error": type(exc).__name__,
            }
        self.probes[key] = result
        return result


def fetch_page(fetcher: Fetcher, page: Page) -> bytes | None:
    """Record the HTTP result and return its body only for HTML responses."""
    try:
        response = fetcher.get(page.url)
    except httpx.HTTPError as exc:
        page.error = type(exc).__name__
        return None
    page.status = response.status_code
    page.final_url = str(response.url)
    page.redirect_chain = [str(r.url) for r in response.history]
    page.ttfb_ms = response.elapsed.total_seconds() * 1000
    page.content_type = response.headers.get("content-type", "")
    page.x_robots_tag = response.headers.get("x-robots-tag")
    page.is_html = "html" in page.content_type.lower()
    return response.content if page.is_html else None


# Robots and sitemaps


def load_robots(fetcher: Fetcher, site: SiteData) -> Protego | None:
    """Read robots directives, recording failures without aborting the crawl."""
    url = urljoin(site.site, "/robots.txt")
    try:
        response = fetcher.get(url)
    except httpx.HTTPError as exc:
        site.robots_error = type(exc).__name__
        return None
    site.robots_status = response.status_code
    if response.status_code != 200:
        return None
    site.robots_text = response.text
    try:
        parser = Protego.parse(response.text)
    except Exception as exc:  # A broken robots parser must not stop the crawl.
        site.robots_error = f"parse_error: {exc}"
        return None
    site.robots_sitemaps = list(parser.sitemaps)
    return parser


def load_sitemap(fetcher: Fetcher, site: SiteData) -> None:
    """Read up to five initial maps and recursively follow their sitemap indexes."""
    candidates = site.robots_sitemaps or [urljoin(site.site, "/sitemap.xml")]
    site.sitemap_url = candidates[0]
    seen: set[str] = set()
    urls: list[str] = []
    queue = list(candidates[:5])
    while queue:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            response = fetcher.get(url)
        except httpx.HTTPError as exc:
            if url == site.sitemap_url:
                site.sitemap_error = type(exc).__name__
            continue
        if url == site.sitemap_url:
            site.sitemap_status = response.status_code
        if response.status_code != 200:
            continue
        try:
            root = etree.fromstring(response.content)
        except etree.XMLSyntaxError as exc:
            if url == site.sitemap_url:
                site.sitemap_error = f"xml_error: {exc}"
            continue
        found = root.xpath("//*[local-name()='loc']/text()")
        if root.xpath("local-name()") == "sitemapindex":
            queue.extend(loc.strip() for loc in found)
        else:
            urls.extend(loc.strip() for loc in found)
    site.sitemap_urls = list(dict.fromkeys(urls))


def check_certificate(site: SiteData) -> None:
    """Record certificate validity using a separate verified TLS connection."""
    parts = urlsplit(site.site)
    if parts.scheme != "https":
        site.cert = {"error": "not_https"}
        return
    host = parts.hostname or ""
    port = parts.port or 443
    try:
        context = ssl.create_default_context()
        with socket.create_connection((host, port), timeout=10) as sock:
            with context.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
        expires = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(
            tzinfo=timezone.utc
        )
        site.cert = {
            "valid": True,
            "not_after": expires.isoformat(),
            "days_left": (expires - datetime.now(timezone.utc)).days,
            "error": None,
        }
    except Exception as exc:
        site.cert = {
            "valid": False,
            "days_left": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def probe_home_variants(fetcher: Fetcher, site: SiteData) -> None:
    """Probe six homepage variants independently of the crawl queue."""
    base = bare_host(site.host)
    variants = [
        f"http://{base}/",
        f"https://{base}/",
        f"http://www.{base}/",
        f"https://www.{base}/",
        f"https://{base}",
        f"https://www.{base}",
    ]
    for url in variants:
        try:
            response = fetcher.get(url)
            site.home_variants.append(
                {
                    "url": url,
                    "status": response.status_code,
                    "final_url": str(response.url),
                    "final_key": normalize(str(response.url)),
                    "chain": [str(r.url) for r in response.history],
                    "first_status": response.history[0].status_code
                    if response.history
                    else response.status_code,
                    "error": None,
                }
            )
        except httpx.HTTPError as exc:
            site.home_variants.append(
                {
                    "url": url,
                    "status": None,
                    "final_url": None,
                    "final_key": None,
                    "chain": [],
                    "first_status": None,
                    "error": type(exc).__name__,
                }
            )


def probe_soft404(fetcher: Fetcher, site: SiteData) -> None:
    """Probe a fixed nonexistent URL for the soft-404 check."""
    url = urljoin(site.site, "/seo-report-probe-404-a1b2c3d4/")
    try:
        response = fetcher.get(url)
        site.soft404 = {
            "url": url,
            "status": response.status_code,
            "final_url": str(response.url),
            "error": None,
        }
    except httpx.HTTPError as exc:
        site.soft404 = {"url": url, "status": None, "error": type(exc).__name__}


# Crawling


def crawl(cfg, fetcher: Fetcher) -> SiteData:
    """Crawl links breadth-first, counting only successful HTML towards the limit."""
    start = normalize(cfg.site)
    site = SiteData(site=cfg.site, host=urlsplit(start).hostname or "")

    robots = load_robots(fetcher, site)
    load_sitemap(fetcher, site)
    probe_home_variants(fetcher, site)
    probe_soft404(fetcher, site)
    check_certificate(site)

    max_pages = cfg.crawl.max_pages
    respect = cfg.crawl.respect_robots and robots is not None
    queue: list[tuple[str, int]] = [(start, 0)]
    seen = {start}
    html_count = 0

    while queue:
        url, depth = queue.pop(0)
        if respect and not robots.can_fetch(url, cfg.crawl.user_agent):
            site.robots_blocked.append(url)
            continue

        page = Page(url=url, depth=depth)
        site.pages[url] = page
        content = fetch_page(fetcher, page)
        log.info("crawl %s → %s", url, page.status or page.error)

        if not page.ok_html:
            continue
        parse_html(page, content, page.final_url or url)
        html_count += 1
        if html_count >= max_pages:
            log.info("reached max_pages=%s", max_pages)
            break
        for link in page.links_internal:
            if link not in seen:
                seen.add(link)
                queue.append((link, depth + 1))

    site.js_rendered = detect_js_rendering(site)
    return site


def detect_js_rendering(site: SiteData) -> bool:
    """Detect JS rendering when more than a third of HTML pages lack title and H1."""
    pages = site.html_pages
    if not pages:
        return False
    empty = sum(1 for p in pages if not p.title and not p.headings.get("h1"))
    return empty > len(pages) / 3


def recrawl_with_playwright(cfg, site: SiteData) -> None:
    """Replace successful HTML pages with rendered markup without extending the queue."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(user_agent=cfg.crawl.user_agent)
        page_obj = context.new_page()
        for page in list(site.pages.values()):
            if not page.ok_html:
                continue
            try:
                page_obj.goto(
                    page.url,
                    timeout=cfg.crawl.timeout_sec * 1000,
                    wait_until="networkidle",
                )
                content = page_obj.content().encode("utf-8")
            except Exception as exc:
                page.error = f"playwright: {type(exc).__name__}"
                log.warning("playwright could not render %s: %s", page.url, exc)
                continue
            fresh = Page(
                url=page.url,
                depth=page.depth,
                final_url=page.final_url,
                status=page.status,
                redirect_chain=page.redirect_chain,
                ttfb_ms=page.ttfb_ms,
                content_type=page.content_type,
                is_html=True,
            )
            parse_html(fresh, content, page.final_url or page.url)
            site.pages[page.url] = fresh
            time.sleep(cfg.crawl.delay_sec)
        browser.close()
    site.js_rendered = True
