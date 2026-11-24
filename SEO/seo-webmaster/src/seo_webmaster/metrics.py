"""Build the report table and select daily query series that help explain it."""

from __future__ import annotations


def _select_queries(
    items: list[dict], days: list[str], top: int, outliers: int
) -> list[dict]:
    # Split the full calendar window, including days with no data for a query.
    split = len(days) // 2
    first, second = set(days[:split]), set(days[split:])
    ranking = []
    for item in items:
        left = right = 0
        for point in item["series"]:
            impressions = point.get("impressions")
            if impressions is None:
                continue
            if point["date"] in first:
                left += impressions
            elif point["date"] in second:
                right += impressions
        ranking.append((item, left + right, abs(right - left)))

    ranking.sort(key=lambda row: (-row[1], row[0]["query"]))
    selected = ranking[:top]
    if len(days) > 1 and outliers:
        rest = sorted(
            ranking[top:], key=lambda row: (-row[2], -row[1], row[0]["query"])
        )
        selected.extend(rest[:outliers])
    return [item for item, _, _ in selected]


def _total(points: list[dict], field: str) -> int | float | None:
    """Return a total only when every observation supplies the requested value."""
    if not points or any(point.get(field) is None for point in points):
        return None
    return sum(point[field] for point in points)


def _traffic(points: list[dict]) -> dict:
    impressions = _total(points, "impressions")
    clicks = _total(points, "clicks")
    represented = weighted = 0
    for point in points:
        weight, position = point.get("impressions"), point.get("position")
        if weight is not None and position is not None:
            represented += weight
            weighted += weight * position
    return {
        "impressions": impressions,
        "clicks": clicks,
        "ctr": 100 * clicks / impressions
        if impressions and clicks is not None
        else None,
        "average_position": weighted / represented if represented else None,
        "position_coverage": represented if points else None,
    }


def _loaded_pages(point: dict) -> int | None:
    if "downloaded" in point or "value" in point:
        return point.get("downloaded", point.get("value"))
    # OTHER includes connection failures for which the server sent no response.
    values = [
        point[k] for k in ("http_2xx", "http_3xx", "http_4xx", "http_5xx") if k in point
    ]
    return sum(values) if values and None not in values else None


def _report_number(value: float | None) -> int | float | None:
    if value is None:
        return None
    rounded = round(value, 2)
    return int(rounded) if rounded.is_integer() else rounded


def _row(
    value: float | None,
    start: float | None,
    end: float | None,
    days: list[str],
) -> dict:
    change = (
        end - start if len(days) > 1 and start is not None and end is not None else None
    )
    return {"value": value, "change": change}


def _table(blocks: dict, windows: dict) -> dict:
    index_days, query_days = windows["indexing"], windows["queries"]
    rows = {}
    for name, block, counter in (
        ("loaded_pages", "indexing", _loaded_pages),
        ("pages_in_search", "in_search", lambda point: point.get("count")),
    ):
        counts = {p["date"]: counter(p) for p in blocks[block].get("series", [])}
        start, end = counts.get(index_days[0]), counts.get(index_days[-1])
        rows[name] = _row(end, start, end, index_days)

    by_day: dict[str, list[dict]] = {day: [] for day in query_days}
    for item in blocks["queries"].get("items", []):
        for point in item["series"]:
            if point["date"] in by_day:
                by_day[point["date"]].append(point)
    totals = _traffic([p for points in by_day.values() for p in points])
    first = _traffic(by_day[query_days[0]])
    last = _traffic(by_day[query_days[-1]])
    for key in ("impressions", "clicks", "ctr", "average_position"):
        row = _row(totals[key], first[key], last[key], query_days)
        if key in ("ctr", "average_position"):
            row = {field: _report_number(number) for field, number in row.items()}
        rows[key] = row
    return {
        "rows": rows,
        "indexing_window": {"first": index_days[0], "last": index_days[-1]},
        "queries_window": {"first": query_days[0], "last": query_days[-1]},
        "position_coverage": {
            "window": totals["position_coverage"],
            "first": first["position_coverage"],
            "last": last["position_coverage"],
        },
    }


def prepare_snapshot(
    collected: dict, *, top_by_impressions: int, outliers: int
) -> dict:
    """Add the report table and selected queries to the full export.

    Traffic covers the entire query window. Page counts come from the last day
    of the indexing window. Each change compares the first and last calendar
    days of its window. Round CTR, average position, and their changes to two
    decimal places after calculation.
    """
    if top_by_impressions < 1 or outliers < 0:
        raise ValueError("top_by_impressions >= 1, outliers >= 0")
    blocks, windows = collected["blocks"], collected["window"]
    queries = blocks["queries"]
    if not queries["skipped"]:
        selected = _select_queries(
            queries["items"], windows["queries"], top_by_impressions, outliers
        )
        blocks = {**blocks, "queries": {**queries, "for_prompt": selected}}
    return {**collected, "blocks": blocks, "table": _table(blocks, windows)}


def model_facts(snapshot: dict) -> dict:
    """Return the data blocks, report table, and selected queries for the models."""
    blocks = snapshot["blocks"]
    queries = {k: v for k, v in blocks["queries"].items() if k != "items"}
    return {**snapshot, "blocks": {**blocks, "queries": queries}}
