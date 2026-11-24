"""Fetch selected pages and extract observable features from their HTML."""

from __future__ import annotations

import asyncio
import json
import re
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Self
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from selectolax.lexbor import LexborHTMLParser

from .core import host_of, http_url

_MAX_PAGE_BYTES = 2 * 1024 * 1024
_MAX_REDIRECTS = 20
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_SKIP_SCHEMES = ("mailto:", "javascript:", "tel:")


def _meta_description(tree: LexborHTMLParser) -> str | None:
    for node in tree.css("meta"):
        if (node.attributes.get("name") or "").strip().lower() == "description":
            content = node.attributes.get("content")
            if content and content.strip():
                return re.sub(r"\s+", " ", content).strip()
    return None


def _node_string(node: Any) -> str | None:
    if node is None:
        return None
    return re.sub(r"\s+", " ", node.text(deep=True) or "").strip() or None


def _jsonld_types(tree: LexborHTMLParser) -> list[str]:
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            value = node.get("@type")
            if isinstance(value, str):
                found.append(value)
            elif isinstance(value, list):
                found.extend(item for item in value if isinstance(item, str))
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    for script in tree.css('script[type="application/ld+json"]'):
        try:
            walk(json.loads(script.text(deep=True) or ""))
        except (ValueError, RecursionError):
            continue
    return list(dict.fromkeys(item for item in found if item))


def _visible_words(tree: LexborHTMLParser) -> int:
    for selector in (
        "script, style, noscript, template",
        "[hidden]",
        '[aria-hidden="true"]',
    ):
        for node in tree.css(selector):
            node.decompose()
    body = tree.body or tree.root
    if body is None:
        return 0
    return len(_WORD.findall(body.text(separator=" ", deep=True) or ""))


def _internal_links(tree: LexborHTMLParser, url: str) -> int:
    page_host = host_of(url)
    count = 0
    for node in tree.css("a[href]"):
        href = (node.attributes.get("href") or "").strip()
        if not href or href.startswith("#") or href.lower().startswith(_SKIP_SCHEMES):
            continue
        try:
            target = urljoin(url, href)
            if urlsplit(target).scheme not in ("http", "https", ""):
                continue
        except ValueError:
            continue
        if host_of(target) == page_host:
            count += 1
    return count


def extract_skeleton(url: str, status_code: int, html: str) -> dict:
    """Extract headings, metadata, structural features, and word and link counts."""
    tree = LexborHTMLParser(html)
    headings = [
        {"level": int(node.tag[1]), "text": text}
        for node in tree.css("h2, h3")
        if (text := _node_string(node)) is not None
    ]
    skeleton = {
        "url": url,
        "status_code": status_code,
        "title": _node_string(tree.css_first("title")),
        "description": _meta_description(tree),
        "h1": _node_string(tree.css_first("h1")),
        "headings": headings,
        "tables": len(tree.css("table")),
        "lists": len(tree.css("ul, ol")),
        "forms": len(tree.css("form")),
        "images": len(tree.css("img")),
        "jsonld_types": _jsonld_types(tree),
        "internal_links": _internal_links(tree, url),
    }
    # Count visible words last because this step removes hidden nodes.
    skeleton["visible_words"] = _visible_words(tree)
    return skeleton


class _BodyTooLarge(Exception):
    """The response body exceeded the size limit."""


async def _read_text(response: httpx.Response) -> str:
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
        if len(body) + len(chunk) > _MAX_PAGE_BYTES:
            raise _BodyTooLarge
        body.extend(chunk)
    try:
        return body.decode(response.encoding or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


class Crawler:
    """Fetch pages with a shared delay between requests and optional robots.txt checks."""

    def __init__(
        self,
        *,
        delay_sec: float,
        timeout: float,
        respect_robots: bool,
        user_agent: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._delay_sec = delay_sec
        self._timeout = timeout
        self._respect_robots = respect_robots
        self._user_agent = user_agent
        self._robots: dict[str, RobotFileParser | None] = {}
        self._next_request = 0.0
        self._lock = asyncio.Lock()
        if transport is None:
            transport = httpx.AsyncHTTPTransport(
                verify=ssl.create_default_context(), retries=0, trust_env=False
            )
        self._client = httpx.AsyncClient(
            headers={"User-Agent": user_agent},
            timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._client.__aexit__(*exc_info)

    @asynccontextmanager
    async def _request(self, url: str) -> AsyncIterator[httpx.Response]:
        async with self._lock:
            loop = asyncio.get_running_loop()
            delay = self._next_request - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request = loop.time() + self._delay_sec
        async with asyncio.timeout(self._timeout):
            async with self._client.stream("GET", url) as response:
                yield response

    async def _read_robots(self, url: str) -> RobotFileParser | None:
        for _ in range(_MAX_REDIRECTS + 1):
            if not http_url(url):
                return None
            async with self._request(url) as response:
                if response.next_request is not None:
                    url = str(response.next_request.url)
                    continue
                if response.is_success:
                    parser = RobotFileParser()
                    parser.parse((await _read_text(response)).splitlines())
                    return parser
                return None
        return None

    async def _allowed(self, url: str) -> bool:
        if not self._respect_robots:
            return True
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc.lower()}"
        if origin not in self._robots:
            try:
                self._robots[origin] = await self._read_robots(f"{origin}/robots.txt")
            except (
                TimeoutError,
                ValueError,
                httpx.HTTPError,
                httpx.InvalidURL,
                _BodyTooLarge,
            ):
                self._robots[origin] = None
        parser = self._robots[origin]
        return parser is None or parser.can_fetch(self._user_agent, url)

    async def fetch(self, url: str) -> tuple[dict | None, str | None]:
        """Return page features or a reason for skipping the page. Propagate cancellation."""
        request_url = url
        for _ in range(_MAX_REDIRECTS + 1):
            if not http_url(request_url):
                return None, "invalid_url"
            if not await self._allowed(request_url):
                return None, "robots_disallow"
            try:
                async with self._request(request_url) as response:
                    if response.next_request is not None:
                        request_url = str(response.next_request.url)
                        continue
                    if response.status_code != 200:
                        return None, f"http_{response.status_code}"
                    content_type = response.headers.get("content-type", "").lower()
                    html = await _read_text(response)
            except (TimeoutError, httpx.TimeoutException):
                return None, "timeout"
            except _BodyTooLarge:
                return None, "too_large"
            except httpx.InvalidURL:
                return None, "invalid_url"
            except httpx.HTTPError:
                return None, "network_error"
            return _html_skeleton(url, content_type, html)
        return None, "redirect_limit"


def _html_skeleton(
    url: str, content_type: str, html: str
) -> tuple[dict | None, str | None]:
    if content_type and "html" not in content_type:
        return None, "not_html"
    try:
        skeleton = extract_skeleton(url, 200, html)
    except (RuntimeError, TypeError, ValueError):
        return None, "not_html"
    if not content_type and not (
        skeleton["title"] or skeleton["h1"] or skeleton["headings"]
    ):
        return None, "not_html"
    return skeleton, None
