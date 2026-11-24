"""Fetch and normalize Yandex Webmaster data for one site."""

import asyncio
import time
from collections.abc import Collection
from datetime import date, timedelta
from urllib.parse import urlsplit

import httpx


class _WebmasterError(RuntimeError):
    """Keep both error messages until the reporting language is known."""

    def __init__(self, ru: str, en: str | None = None):
        super().__init__(ru)
        self.en = en if en is not None else ru

    def message(self, language: str) -> str:
        """Return the error message in the language selected for this run."""
        return str(self) if language == "ru" else self.en


class CollectionError(_WebmasterError):
    """Stop collection when access or required site data is unavailable."""


class _BlockError(_WebmasterError):
    """A single request failed or its response could not be parsed."""


def _response_error(exc: Exception) -> _BlockError:
    if isinstance(exc, _BlockError):
        return exc
    return _BlockError("Неожиданная структура ответа", "Unexpected response structure")


_QUERY_PAGE = 500
_SAMPLE_LIMIT = 100
_QUERY_FIELDS = {
    "IMPRESSIONS": "impressions",
    "CLICKS": "clicks",
    "CTR": "ctr",
    "POSITION": "position",
}


def _host_id(site):
    raw = site.strip()
    url = urlsplit(raw if "://" in raw else "https://" + raw)
    if url.scheme not in {"http", "https"} or not url.hostname:
        raise ValueError("Укажите адрес сайта HTTP или HTTPS")
    host = url.hostname.rstrip(".").encode("idna").decode("ascii")
    port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
    return f"{url.scheme}:{host}:{port}"


def _dates(today, length):
    start = today - timedelta(days=length - 1)
    return [(start + timedelta(days=i)).isoformat() for i in range(length)]


def _get(record, *keys):
    for key in keys:
        if record.get(key) is not None:
            return record[key]
    return None


def _list(record, *keys):
    value = record if isinstance(record, list) else _get(record, *keys)
    if not isinstance(value, list):
        raise _BlockError(
            f"Нет списка {keys[0]} в ответе",
            f"The response is missing the {keys[0]} list",
        )
    return value


def _day(record, *keys):
    # Webmaster uses calendar dates. Converting to UTC can change the day.
    return (_get(record, *keys) or "")[:10]


class _Api:
    """Fetch Webmaster data with a shared deadline and a per-request retry limit."""

    def __init__(self, client, timeout, retries, deadline):
        self.client = client
        self.timeout = timeout
        self.retries = retries
        self.deadline = deadline

    async def request(self, path, *, params=None, body=None):
        """Retry transient failures and stop immediately if access is lost."""
        for attempt in range(self.retries + 1):
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Истекло время прогона")
            budget = min(self.timeout, remaining)
            try:
                async with asyncio.timeout(budget):
                    response = await self.client.request(
                        "GET" if body is None else "POST",
                        path,
                        params=params,
                        json=body,
                        timeout=budget,
                    )
            except (httpx.TimeoutException, TimeoutError):
                reason = _BlockError(
                    "Истекло время ожидания ответа",
                    "Timed out waiting for the response",
                )
            except httpx.TransportError as exc:
                reason = _BlockError(
                    f"Сетевая ошибка ({type(exc).__name__})",
                    f"Network error ({type(exc).__name__})",
                )
            else:
                if response.status_code == 401:
                    raise CollectionError(
                        "Токен Вебмастера истёк или отозван",
                        "The Webmaster token has expired or was revoked",
                    )
                if response.status_code == 403:
                    raise CollectionError(
                        "Нет доступа к данным сайта (HTTP 403)",
                        "Access to site data was denied (HTTP 403)",
                    )
                if response.is_success:
                    try:
                        payload = response.json()
                    except ValueError:
                        reason = _BlockError(
                            "Ответ не разобран как JSON",
                            "The response is not valid JSON",
                        )
                    else:
                        if isinstance(payload, (dict, list)):
                            return payload
                        raise _BlockError(
                            "В ответе ожидался объект или список",
                            "Expected an object or list in the response",
                        )
                else:
                    if response.status_code == 404:
                        try:
                            error = response.json()
                        except ValueError:
                            error = None
                        code = (
                            error.get("error_code") if isinstance(error, dict) else None
                        )
                        if code == "HOST_NOT_VERIFIED":
                            raise CollectionError(
                                "Права на сайт не подтверждены",
                                "Site ownership has not been verified",
                            )
                        if code == "HOST_NOT_FOUND":
                            raise CollectionError(
                                "Сайт отсутствует в списке сайтов Вебмастера",
                                "The site is not listed in Webmaster",
                            )
                    reason = _BlockError(f"HTTP {response.status_code}")
                    if response.status_code < 500 and response.status_code not in {
                        408,
                        429,
                    }:
                        raise reason
            if attempt < self.retries:
                await asyncio.sleep(2**attempt)
        raise reason


def _host(raw):
    if raw.get("verified") is False:
        raise CollectionError(
            "Права на сайт не подтверждены", "Site ownership has not been verified"
        )
    return {
        "verified": raw.get("verified"),
        "main_mirror": _get(raw, "main_mirror", "mainMirror"),
    }


def _summary(raw):
    sqi = raw.get("sqi")
    pages = _get(
        raw, "searchable_pages_count", "pages_in_search", "searchablePagesCount"
    )
    if sqi is None and pages is None:
        raise _BlockError(
            "В сводке отсутствуют показатели сайта",
            "The summary contains no site metrics",
        )
    return {"sqi": sqi, "pages_in_search": pages}


def _diagnostics(raw, skip):
    if raw == {}:
        raise _BlockError(
            "В ответе отсутствует список проблем",
            "The response is missing the list of issues",
        )
    problems = raw.get("problems", raw) if isinstance(raw, dict) else raw
    if isinstance(problems, list):
        records = [(_get(row, "problem_type", "type"), row) for row in problems]
    elif isinstance(problems, dict):
        records = problems.items()
    else:
        raise _BlockError(
            "Некорректный список проблем", "The list of issues is invalid"
        )
    items, skipped = [], []
    for kind, record in records:
        entry = {
            **record,
            "type": _get(record, "problem_type", "type") or kind,
            "last_state_update": _get(record, "last_state_update", "lastStateUpdate"),
        }
        if not entry["type"] or not entry.get("severity") or not entry.get("state"):
            raise _BlockError(
                "Не указаны тип, уровень или состояние проблемы",
                "An issue is missing its type, severity or state",
            )
        if str(entry["state"]).upper() in {"ABSENT", "UNDEFINED"}:
            continue
        if entry["type"] in skip:
            skipped.append(entry)
        else:
            items.append(entry)
    return {"items": items, "skipped_items": skipped}


def _indexing(raw):
    series = {}
    groups = raw.get("indicators") if isinstance(raw, dict) else None
    if not isinstance(groups, dict):
        groups = {"value": _list(raw, "history", "indicators")}
    for key, points in groups.items():
        for point in points:
            day = _day(point, "date")
            if day:
                series.setdefault(day, {"date": day})[key.lower()] = point.get("value")
    return {"series": [series[d] for d in sorted(series)]}


def _in_search(raw):
    groups = raw.get("indicators") if isinstance(raw, dict) else None
    points = (
        [p for group in groups.values() for p in group]
        if isinstance(groups, dict)
        else _list(raw, "history", "indicators")
    )
    series = {}
    for point in points:
        day = _day(point, "date")
        if day:
            series[day] = {"date": day, "count": _get(point, "value", "count")}
    return {"series": [series[d] for d in sorted(series)]}


def _url_codes(raw):
    urls = []
    for row in _list(raw, "samples", "links", "urls"):
        url = _get(row, "url", "destination_url", "source_url")
        if url:
            entry = {"url": url, "code": _get(row, "http_code", "code", "httpCode")}
            for key in ("source_url", "destination_url"):
                if row.get(key):
                    entry[key] = row[key]
            urls.append(entry)
    return {"urls": urls}


def _url_list(raw):
    urls = [
        row if isinstance(row, str) else row.get("url")
        for row in _list(raw, "samples", "urls")
    ]
    return {"urls": [url for url in urls if url]}


def _events(raw):
    return {
        "events": [
            {
                "url": row["url"],
                "event": _get(row, "event", "event_type", "state"),
                "reason": _get(row, "reason", "excluded_url_status", "bad_http_status"),
                "event_date": _day(row, "event_date", "date") or None,
                "bad_http_status": row.get("bad_http_status"),
                "target_url": _get(row, "target_url", "targetUrl"),
                "title": row.get("title"),
            }
            for row in _list(raw, "samples", "events")
            if row.get("url")
        ]
    }


def _sitemaps(raw):
    return {
        "files": [
            {
                "url": _get(row, "sitemap_url", "url"),
                "urls": _get(row, "urls_count", "urls", "urlsCount"),
                "errors": _get(row, "errors_count", "errors", "errorsCount"),
            }
            for row in _list(raw, "sitemaps", "files")
            if _get(row, "sitemap_url", "url")
        ]
    }


async def _queries(api, path, window):
    by_query = {}
    offset = 0
    total = None
    while True:
        body = {
            "offset": offset,
            "limit": _QUERY_PAGE,
            "device_type_indicator": "ALL",
            "text_indicator": "QUERY",
        }
        raw = await api.request(path, body=body)
        rows = _list(raw, "text_indicator_to_statistics", "queries")
        if total is None:
            total = raw.get("count")
        for row in rows:
            query = (row.get("text_indicator") or {}).get("value")
            if not query:
                continue
            days = by_query.setdefault(query, {})
            for point in _list(row, "statistics"):
                day = _day(point, "date")
                key = _QUERY_FIELDS.get(point.get("field"))
                if day in window and key is not None:
                    if day not in days:
                        days[day] = {
                            "date": day,
                            **dict.fromkeys(_QUERY_FIELDS.values()),
                        }
                    days[day][key] = point.get("value")
        offset += len(rows)
        if total is not None and offset < total and not rows:
            raise _BlockError(
                "Вебмастер вернул пустую страницу до конца списка фраз",
                "Webmaster returned an empty page before the end of the query list",
            )
        if (total is not None and offset >= total) or (
            total is None and len(rows) < _QUERY_PAGE
        ):
            break
    return {
        "items": [
            {"query": q, "series": [days[d] for d in sorted(days)]}
            for q, days in by_query.items()
        ]
    }


async def collect(
    site: str,
    token: str,
    *,
    today: date,
    indexing_days: int,
    queries_days: int,
    timeout: float,
    retries: int,
    deadline: float,
    skip: Collection[str] = (),
    language: str = "en",
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Collect data for one site within a shared monotonic deadline.

    Both date windows include the report date. Record optional block failures in
    the selected language. Access failures and missing summary or diagnostic
    data stop collection.
    """
    if indexing_days < 1 or not 1 <= queries_days <= 14:
        raise ValueError(
            "Окно индексирования должно быть положительным, окно запросов — от 1 до 14 дней"
        )
    if timeout <= 0 or retries < 0:
        raise ValueError(
            "Ожидание ответа должно быть положительным, число повторов — неотрицательным"
        )
    try:
        host_id = _host_id(site)
    except ValueError as exc:
        raise CollectionError(
            "Укажите адрес сайта HTTP или HTTPS", "Enter an HTTP or HTTPS site address"
        ) from exc
    indexing = _dates(today, indexing_days)
    queries = _dates(today, queries_days)
    periods = {"date_from": indexing[0], "date_to": indexing[-1]}
    sample = {"limit": _SAMPLE_LIMIT}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Истекло время прогона")
    blocks = {}
    async with (
        asyncio.timeout(remaining),
        httpx.AsyncClient(
            base_url="https://api.webmaster.yandex.net/v4/",
            headers={"Authorization": f"OAuth {token}"},
            transport=transport,
        ) as client,
    ):
        api = _Api(client, timeout, retries, deadline)
        try:
            user = await api.request("user")
            user_id = _get(user, "user_id", "userId")
            if user_id is None or user_id == "":
                raise CollectionError(
                    "В ответе Вебмастера отсутствует user_id",
                    "The Webmaster response is missing user_id",
                )
            hosts_path = f"user/{user_id}/hosts"
            hosts = _list(await api.request(hosts_path), "hosts")
        except (_BlockError, AttributeError, TypeError) as exc:
            detail = _response_error(exc)
            raise CollectionError(
                f"Не удалось проверить доступ к сайту: {detail}",
                f"Could not verify access to the site: {detail.en}",
            ) from exc
        selected = next(
            (row for row in hosts if _get(row, "host_id", "hostId") == host_id), None
        )
        if selected is None:
            raise CollectionError(
                f"Сайт {host_id} отсутствует в списке сайтов Вебмастера",
                f"Site {host_id} is not listed in Webmaster",
            )
        if selected.get("verified") is False:
            raise CollectionError(
                "Права на сайт не подтверждены", "Site ownership has not been verified"
            )
        base = f"{hosts_path}/{host_id}"
        plan = [
            ("host", "", None, _host),
            ("summary", "/summary", None, _summary),
            ("diagnostics", "/diagnostics", None, lambda raw: _diagnostics(raw, skip)),
            ("indexing", "/indexing/history", periods, _indexing),
            ("crawled", "/indexing/samples", sample, _url_codes),
            ("in_search", "/search-urls/in-search/history", periods, _in_search),
            ("in_search_samples", "/search-urls/in-search/samples", sample, _url_list),
            ("events", "/search-urls/events/samples", sample, _events),
            ("queries", "/query-analytics/list", None, None),
            ("broken_links", "/links/internal/broken/samples", sample, _url_codes),
            ("sitemaps", "/sitemaps", None, _sitemaps),
        ]
        for name, suffix, params, normalize in plan:
            try:
                if name == "queries":
                    data = await _queries(api, base + suffix, set(queries))
                else:
                    data = normalize(await api.request(base + suffix, params=params))
            except (_BlockError, TypeError, AttributeError) as exc:
                detail = _response_error(exc)
                if name in {"summary", "diagnostics"}:
                    raise CollectionError(
                        f"Не удалось получить блок {name}: {detail}",
                        f"Could not read {name}: {detail.en}",
                    ) from exc
                blocks[name] = {"skipped": True, "reason": detail.message(language)}
            else:
                blocks[name] = {"skipped": False, **data}
    if time.monotonic() >= deadline:
        raise TimeoutError("Истекло время прогона")
    return {
        "site": site,
        "date": today.isoformat(),
        "host_id": host_id,
        "user_id": str(user_id),
        "window": {"indexing": indexing, "queries": queries},
        "blocks": blocks,
    }
