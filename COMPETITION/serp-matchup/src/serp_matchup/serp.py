"""Fetch paginated organic Yandex results without grouping by domain."""

from __future__ import annotations

import asyncio
import base64
import math
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self
from urllib.parse import urlsplit
from xml.etree import ElementTree

import httpx

_ENDPOINT = "https://searchapi.api.cloud.yandex.net/v2/web/search"
METHOD = "yandex_web_search_xml_flat"


@dataclass(frozen=True)
class SearchResult:
    """A search result at its original rank."""

    rank: int
    url: str
    domain: str
    title: str
    snippet: str


@dataclass(frozen=True)
class SearchAttempt:
    """The outcome of one request for a zero-indexed result page."""

    page: int
    attempt: int
    outcome: str


@dataclass(frozen=True)
class SearchMeasurement:
    """Search coverage, observed results and the requests made to collect them."""

    depth: int
    results: tuple[SearchResult, ...]
    gaps: tuple[int, ...]
    stop_reason: str
    attempts: tuple[SearchAttempt, ...]

    @property
    def checked(self) -> int:
        """Count positions with readable results."""
        return len(self.results)

    @property
    def complete(self) -> bool:
        """Check whether the search reached its depth or ended normally without gaps."""
        return not self.gaps and self.stop_reason in {"depth_reached", "end_of_results"}


class _PageError(Exception):
    """Expose a safe error code for a failed result page request."""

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
        # Reading the port here rejects URLs that would fail when fetched.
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
    # Page metadata distinguishes a truncated response from a short final page.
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
    """Reuse the TLS connection and rate-limit all search requests."""

    def __init__(
        self,
        *,
        api_key: str,
        folder_id: str,
        region: int | str,
        rps: float = 1,
        timeout: float = 30,
        retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        region = str(region)
        if (
            not api_key.strip()
            or not (api_key.isascii() and api_key.isprintable())
            or any(char.isspace() for char in api_key)
            or not folder_id.strip()
            or not region.isascii()
            or not region.isdecimal()
            or api_key in folder_id
            or api_key in region
            or not math.isfinite(rps)
            or rps <= 0
            or not math.isfinite(timeout)
            or timeout <= 0
            or type(retries) is not int
            or retries < 0
        ):
            raise ValueError("invalid_search_configuration")
        self._api_key = api_key
        self._folder_id = folder_id
        self._region = region
        self._interval = 1 / rps
        self._timeout = timeout
        self._retries = retries
        self._lock = asyncio.Lock()
        self._next_request = 0.0
        self._requests_sent = 0
        if transport is None:
            transport = httpx.AsyncHTTPTransport(
                verify=ssl.create_default_context(), retries=0, trust_env=False
            )
        self._http = httpx.AsyncClient(
            transport=transport,
            timeout=timeout,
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
        """Count all requests started, including those later cancelled."""
        return self._requests_sent

    async def _wait_for_slot(self) -> None:
        async with self._lock:
            loop = asyncio.get_running_loop()
            delay = self._next_request - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_request = loop.time() + self._interval
            self._requests_sent += 1

    async def _fetch_page(
        self, query: str, page: int, page_size: int, depth: int
    ) -> tuple[list[SearchResult], list[int], str | None]:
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
                    "groupsOnPage": str(page_size),
                    "docsInGroup": "1",
                },
                "region": self._region,
                "folderId": self._folder_id,
                "responseFormat": "FORMAT_XML",
            },
        )
        try:
            async with asyncio.timeout(self._timeout):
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
            parsed = _parse_serp_xml(xml, page=page, page_size=page_size, depth=depth)
            if any(
                self._api_key in value
                for doc in parsed[0]
                for value in (doc.url, doc.domain, doc.title, doc.snippet)
            ):
                raise _PageError("invalid_response")
            return parsed
        except (ValueError, LookupError, TypeError, ElementTree.ParseError):
            raise _PageError("invalid_response") from None

    async def search(
        self,
        query: str,
        *,
        depth: int,
        page_size: int = 100,
        on_cancel: Callable[[SearchMeasurement], None] | None = None,
    ) -> SearchMeasurement:
        """Collect results and pass partial progress to on_cancel if cancelled."""
        if type(depth) is not int or not 1 <= depth <= 250:
            raise ValueError("invalid_search_depth")
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError("invalid_search_page_size")
        if not query.strip() or len(query) > 400 or self._api_key in query:
            raise ValueError("invalid_search_query")
        page_size = min(page_size, depth)
        results = []
        gaps = []
        attempts = []
        for page in range((depth + page_size - 1) // page_size):
            for attempt in range(1, self._retries + 2):
                sent = False
                try:
                    await self._wait_for_slot()
                    sent = True
                    page_results, page_gaps, stop = await self._fetch_page(
                        query, page, page_size, depth
                    )
                except asyncio.CancelledError:
                    if sent:
                        attempts.append(SearchAttempt(page, attempt, "aborted"))
                    if on_cancel is not None:
                        on_cancel(
                            SearchMeasurement(
                                depth,
                                tuple(results),
                                tuple(gaps),
                                "aborted",
                                tuple(attempts),
                            )
                        )
                    raise
                except _PageError as error:
                    attempts.append(SearchAttempt(page, attempt, error.code))
                    if attempt > self._retries or not error.retryable:
                        return SearchMeasurement(
                            depth,
                            tuple(results),
                            tuple(gaps),
                            error.code,
                            tuple(attempts),
                        )
                else:
                    results.extend(page_results)
                    gaps.extend(page_gaps)
                    attempts.append(SearchAttempt(page, attempt, stop or "ok"))
                    if stop is not None:
                        return SearchMeasurement(
                            depth, tuple(results), tuple(gaps), stop, tuple(attempts)
                        )
                    break
        raise AssertionError("search did not reach a stop condition")
