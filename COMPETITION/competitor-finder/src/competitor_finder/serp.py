"""Search for candidates by region with a shared Yandex request limit."""

from __future__ import annotations

import asyncio
import base64
import ssl
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Self
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

from .config import RunConfig
from .inputs import host_of, http_url, phrase_key

_ENDPOINT = "https://searchapi.api.cloud.yandex.net/v2/web/search"


@dataclass(frozen=True)
class SearchResult:
    """Store a search result document with its original position and text snippet."""

    rank: int
    url: str
    domain: str
    title: str
    snippet: str


@dataclass(frozen=True)
class SearchBatch:
    """Return unique candidates and the reason for incomplete results for each phrase."""

    results: tuple[SearchResult, ...]
    errors: dict[str, str]


class _PageError(Exception):
    """Convey the reason for a search results page failure and whether retrying is allowed."""

    def __init__(self, code: str, *, retryable: bool = False):
        self.code = code
        self.retryable = retryable
        super().__init__(code)


def _node_text(node: ElementTree.Element | None) -> str:
    return "" if node is None else "".join(node.itertext()).strip()


def _read_result(group: ElementTree.Element, rank: int) -> SearchResult | None:
    docs = group.findall("doc")
    if len(docs) != 1:
        return None
    doc = docs[0]
    url = _node_text(doc.find("url"))
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (
            parts.scheme not in {"http", "https"}
            or not host
            or parts.username is not None
            or any(char.isspace() for char in url)
        ):
            return None
        # Accessing the port property detects an invalid port before fetching the page.
        _ = parts.port
    except ValueError:
        return None
    snippet = " ".join(filter(None, map(_node_text, doc.findall("passages/passage"))))
    return SearchResult(
        rank,
        url,
        _node_text(doc.find("domain")) or host,
        _node_text(doc.find("title")),
        snippet,
    )


def _parse_serp_xml(
    xml: bytes, *, page: int, page_size: int, depth: int
) -> tuple[list[SearchResult], list[int], str | None]:
    root = ElementTree.fromstring(xml)
    response = root.find("response")
    if root.tag != "yandexsearch" or response is None:
        raise _PageError("invalid_response")
    error = response.find("error")
    if error is not None:
        if error.get("code") == "15":
            return [], [], "end_of_results"
        if error.get("code") in {"31", "33", "42"}:
            raise _PageError("authentication")
        raise _PageError("search_error")
    grouping = response.find("results/grouping")
    if grouping is None or grouping.get("mode", "flat") != "flat":
        raise _PageError("invalid_response")

    offset = page * page_size
    groups = grouping.findall("group")[:page_size]
    # Page boundaries distinguish an incomplete response from the end of results.
    reported_page = grouping.find("page")
    if reported_page is not None:
        number = _node_text(reported_page)
        first = reported_page.get("first")
        if (number and int(number) != page) or (
            groups and first and int(first) != offset + 1
        ):
            raise _PageError("invalid_response")
    results = []
    gaps = []
    for rank, group in enumerate(groups[: depth - offset], offset + 1):
        result = _read_result(group, rank)
        if result is None:
            gaps.append(rank)
        else:
            results.append(result)

    observed_through = offset + len(groups)
    if observed_through >= depth:
        return results, gaps, "depth_reached"
    if len(groups) < page_size:
        last = None if reported_page is None else reported_page.get("last")
        if last is not None and int(last) > observed_through:
            return results, gaps, "invalid_response"
        return results, gaps, "end_of_results"
    return results, gaps, None


class Serp:
    """Submit unique phrases from one run with the region and limits from the selected YAML."""

    def __init__(
        self,
        config: RunConfig,
        *,
        api_key: str,
        depth: int,
        page_size: int = 100,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if (
            not api_key
            or not api_key.isascii()
            or not api_key.isprintable()
            or any(char.isspace() for char in api_key)
            or api_key in config.search.folder_id
            or api_key in config.site.region
        ):
            raise ValueError("invalid_search_configuration")
        if type(depth) is not int or not 1 <= depth <= 250:
            raise ValueError("invalid_search_depth")
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError("invalid_search_page_size")
        self._api_key = api_key
        self._settings = config.search
        self._region = config.site.region
        self._excluded = {
            httpx.URL(host=name).raw_host.decode("ascii")
            for name in config.excluded_domains
        }
        self._excluded.add(host_of(str(httpx.URL(config.site.url))))
        self._depth = depth
        self._page_size = min(page_size, depth)
        self._cache: dict[str, tuple[list[SearchResult], str | None]] = {}
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._requests_sent = 0
        self._http = httpx.AsyncClient(
            transport=transport,
            timeout=config.search.timeout,
            follow_redirects=False,
            trust_env=False,
        )

    async def __aenter__(self) -> Self:
        await self._http.__aenter__()
        return self

    async def __aexit__(self, *exc_info) -> None:
        await self._http.__aexit__(*exc_info)

    @property
    def requests_sent(self) -> int:
        """Count actual submissions, including retries and subsequent pages."""
        return self._requests_sent

    async def _fetch_page(
        self,
        query: str,
        page: int,
    ) -> tuple[list[SearchResult], list[int], str | None]:
        if self._requests_sent >= self._settings.max_calls:
            raise _PageError("max_calls")
        request = self._http.build_request(
            "POST",
            _ENDPOINT,
            headers={"Authorization": f"Api-Key {self._api_key}"},
            json={
                "query": {
                    "searchType": "SEARCH_TYPE_RU",
                    "queryText": query,
                    "page": str(page),
                },
                "groupSpec": {
                    "groupMode": "GROUP_MODE_FLAT",
                    "groupsOnPage": str(self._page_size),
                    "docsInGroup": "1",
                },
                "region": self._region,
                "folderId": self._settings.folder_id,
                "responseFormat": "FORMAT_XML",
            },
        )
        loop = asyncio.get_running_loop()
        delay = self._next_request - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)
        self._next_request = loop.time() + 1 / self._settings.rps
        self._requests_sent += 1
        try:
            async with asyncio.timeout(self._settings.timeout):
                response = await self._http.send(request)
        except httpx.DecodingError:
            raise _PageError("invalid_response") from None
        except (TimeoutError, httpx.TimeoutException):
            raise _PageError("timeout", retryable=True) from None
        except httpx.TransportError as error:
            cause: BaseException | None = error
            while cause is not None:
                if isinstance(cause, ssl.SSLCertVerificationError):
                    raise _PageError("certificate") from None
                cause = cause.__cause__
            raise _PageError("network", retryable=True) from None
        status = response.status_code
        if status in {401, 403}:
            raise _PageError("authentication")
        if not response.is_success:
            raise _PageError(
                f"http_{status}", retryable=status in {408, 429} or status >= 500
            )
        try:
            xml = base64.b64decode(response.json()["rawData"], validate=True)
            parsed = _parse_serp_xml(
                xml, page=page, page_size=self._page_size, depth=self._depth
            )
            if any(
                self._api_key in value
                for doc in parsed[0]
                for value in (doc.url, doc.domain, doc.title, doc.snippet)
            ):
                raise _PageError("invalid_response")
            return parsed
        except (ValueError, LookupError, TypeError, ElementTree.ParseError):
            raise _PageError("invalid_response") from None

    async def _search_phrase(self, query: str) -> tuple[list[SearchResult], str | None]:
        results = []
        incomplete = None
        for page in range((self._depth + self._page_size - 1) // self._page_size):
            for attempt in range(self._settings.retries + 1):
                try:
                    docs, gaps, stop = await self._fetch_page(query, page)
                except _PageError as error:
                    if not error.retryable or attempt == self._settings.retries:
                        return results, error.code
                else:
                    results.extend(docs)
                    if gaps:
                        incomplete = "invalid_response"
                    if stop in {"end_of_results", "depth_reached"}:
                        return results, incomplete
                    if stop is not None:
                        return results, stop
                    break
        raise AssertionError("Не установлена причина остановки поиска")

    async def search(self, queries: Sequence[str]) -> SearchBatch:
        """Find candidates using author phrases, preserving available results on failure."""
        phrases: dict[str, str] = {}
        for phrase in (queries,) if isinstance(queries, str) else queries:
            query = " ".join(phrase.split())
            if not query or len(query) > 400 or self._api_key in query:
                raise ValueError("invalid_search_query")
            phrases.setdefault(phrase_key(query), query)

        candidates: dict[str, SearchResult] = {}
        errors = {}
        for key, query in phrases.items():
            async with self._lock:
                if key not in self._cache:
                    self._cache[key] = await self._search_phrase(query)
                docs, reason = self._cache[key]
            if reason is not None:
                errors[query] = reason
            for doc in docs:
                if not http_url(doc.url):
                    continue
                try:
                    domain = host_of(str(httpx.URL(doc.url)))
                except httpx.InvalidURL:
                    continue
                if domain not in self._excluded and domain not in candidates:
                    candidates[domain] = replace(doc, domain=domain)
        return SearchBatch(tuple(candidates.values()), errors)
