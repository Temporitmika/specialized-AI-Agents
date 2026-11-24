"""Select rival pages, calculate visibility and validate findings for each page pair."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .core import HeadQuery, host_of
from .openrouter import PageAnalysis
from .serp import SearchMeasurement

OTHER_DOMAINS = "__other__"

_KINDS = {"absent": "code", "behind": "code", "mismatch": "llm", "thin": "llm"}
_THRESHOLDS = {"absent": "freq_high", "behind": "gap_positions"}
_LEVELS = ("important", "minor")


def _page_key(url: str) -> tuple[str, str, int, str, str]:
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return parts.scheme, host_of(url), port, parts.path or "/", parts.query


def select_matchup(
    head: HeadQuery,
    measurement: SearchMeasurement,
    site: str,
    competitors: Sequence[str],
) -> dict:
    """Select the site page and its highest-ranking rivals from observed results."""
    site_domain = host_of(site)
    listed = tuple(dict.fromkeys(host_of(domain) for domain in competitors))
    known = {site_domain, *listed}
    results = sorted(measurement.results, key=lambda result: result.rank)
    own = []
    leader = competitor = None
    ranks: dict[str, int | None] = dict.fromkeys([site_domain, *listed, OTHER_DOMAINS])
    for result in results:
        domain = host_of(result.url)
        rank_key = domain if domain in known else OTHER_DOMAINS
        if ranks[rank_key] is None:
            ranks[rank_key] = result.rank
        if domain == site_domain:
            own.append(result)
            continue
        if leader is None:
            leader = result
        if competitor is None and domain in listed:
            competitor = result

    own_url = own[0].url if own else head.target_page
    target_key = _page_key(head.target_page)
    target_rank = next(
        (result.rank for result in own if _page_key(result.url) == target_key), None
    )
    pairs: dict[str, dict] = {}
    for role, result in (("leader", leader), ("listed_competitor", competitor)):
        if result is None:
            continue
        pair = pairs.setdefault(
            result.url,
            {
                "id": f"{head.cluster_id}:{role}",
                "own_url": own_url,
                "rival_url": result.url,
                "rival_domain": host_of(result.url),
                "rival_rank": result.rank,
                "roles": [],
            },
        )
        pair["roles"].append(role)

    not_found = "absent" if measurement.complete else "unconfirmed"
    if not listed:
        competitor_status = "not_configured"
    else:
        competitor_status = "found" if competitor else not_found
    return {
        "head": asdict(head),
        "serp": {
            "depth": measurement.depth,
            "checked": measurement.checked,
            "complete": measurement.complete,
            "stop_reason": measurement.stop_reason,
            "gaps": list(measurement.gaps),
            "results": [asdict(result) for result in results],
            "attempts": [asdict(attempt) for attempt in measurement.attempts],
        },
        "own_results": [asdict(result) for result in own],
        "own_url": own_url,
        "own_rank": ranks[site_domain],
        "target_rank": target_rank,
        "own_selection": "best_own_result" if own else "target_from_core",
        "leader_status": "found" if leader else not_found,
        "competitor_status": competitor_status,
        "pairs": list(pairs.values()),
        "ranks": ranks,
    }


def visibility(
    clusters: Iterable[dict], site: str, competitors: Sequence[str], depth: int
) -> list[dict]:
    """Summarize each domain’s best ranks across complete searches at the given depth."""
    complete = [
        cluster
        for cluster in clusters
        if cluster["serp"]["complete"] and cluster["serp"]["depth"] == depth
    ]
    domains = dict.fromkeys([host_of(site), *map(host_of, competitors), OTHER_DOMAINS])
    rows = []
    for domain in domains:
        observed = (cluster["ranks"].get(domain) for cluster in complete)
        hits = [rank for rank in observed if rank is not None and 1 <= rank <= depth]
        rows.append(
            {
                "domain": domain,
                "top_n_hits": len(hits),
                "denominator": len(complete),
                "top_3_hits": sum(rank <= 3 for rank in hits) if depth > 3 else None,
                "average_best_rank": round(sum(hits) / len(hits), 2) if hits else None,
            }
        )
    return rows


def load_rules(path: Path) -> dict:
    """Validate the supported finding types, their sources, thresholds and severities."""
    entries = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise TypeError("The finding registry must be a list")

    rules = {}
    for entry in entries:
        kind = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(kind, str) or kind not in _KINDS or kind in rules:
            raise ValueError(
                "The registry contains an unknown or duplicate finding type"
            )
        if entry.get("who") != _KINDS[kind]:
            raise ValueError(f"Invalid finding source for {kind}")
        if kind in _THRESHOLDS:
            parameter = _THRESHOLDS[kind]
            params = entry.get("params")
            threshold = params.get(parameter) if isinstance(params, dict) else None
            if type(threshold) is not int or threshold <= 0:
                raise ValueError(f"Invalid threshold {parameter} for {kind}")
            levels = (entry.get("severity_high"), entry.get("severity_low"))
            if levels != _LEVELS:
                raise ValueError(f"Invalid severity levels for {kind}")
        elif entry.get("severity") != {"mismatch": "important", "thin": "minor"}[kind]:
            raise ValueError(f"Invalid severity for {kind}")
        rules[kind] = entry
    if rules.keys() != _KINDS.keys():
        raise ValueError("A required finding type is missing from the registry")
    return rules


def _severity(rules: dict, kind: str, observed: int) -> str:
    rule = rules[kind]
    threshold = rule["params"][_THRESHOLDS[kind]]
    return rule["severity_high"] if observed >= threshold else rule["severity_low"]


def position_findings(cluster: dict, rules: dict) -> list[dict]:
    """Report absence only for a complete search and derive rank gaps from observed positions."""
    own_rank = cluster["own_rank"]
    if own_rank is None:
        if not cluster["serp"]["complete"]:
            return []
        return [
            {
                "kind": "absent",
                "severity": _severity(rules, "absent", cluster["head"]["frequency"]),
                "pair_id": None,
                "gap": None,
            }
        ]

    findings = []
    for pair in cluster["pairs"]:
        gap = own_rank - pair["rival_rank"]
        if gap > 0:
            findings.append(
                {
                    "kind": "behind",
                    "severity": _severity(rules, "behind", gap),
                    "pair_id": pair["id"],
                    "gap": gap,
                }
            )
    return findings


def validate_analysis(analysis: PageAnalysis, pairs: Sequence[dict]) -> None:
    """Require one verdict for each available pair with its original URLs."""
    expected = {pair["id"]: (pair["own_url"], pair["rival_url"]) for pair in pairs}
    for verdict in analysis.verdicts:
        urls = expected.pop(verdict.pair_id, None)
        if urls != (verdict.own_url, verdict.rival_url):
            raise ValueError("The analysis contains an invalid, duplicate or unexpected pair")
        if verdict.verdict == "no_material_difference":
            if verdict.action is not None:
                raise ValueError(
                    "An action was proposed for a pair with no material difference"
                )
        elif not verdict.evidence.strip():
            raise ValueError(
                "A content finding requires supporting evidence from the pages"
            )
        if verdict.action is not None and not verdict.action.strip():
            raise ValueError("The proposed action must contain text")
    if expected:
        raise ValueError("An available pair is missing from the analysis")


def model_findings(analysis: PageAnalysis, rules: dict) -> list[dict]:
    """Assign registry severities to validated content findings."""
    return [
        {
            "kind": verdict.verdict,
            "severity": rules[verdict.verdict]["severity"],
            "pair_id": verdict.pair_id,
            "gap": None,
            "evidence": verdict.evidence,
            "action": verdict.action,
        }
        for verdict in analysis.verdicts
        if verdict.verdict != "no_material_difference"
    ]
