"""Collect search results, save the report, and track its review."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import tempfile
import time
from contextlib import suppress
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from yaml import YAMLError

from .config import Config, read_keys
from .core import HeadQuery, host_of, read_core, select_heads
from .matchup import (
    load_rules,
    model_findings,
    position_findings,
    select_matchup,
    validate_analysis,
    visibility,
)
from .openrouter import Critique, ModelError, PageAnalysis, call_model
from .pages import Crawler
from .report import render_report
from .serp import METHOD, SearchMeasurement, Serp

_ASSETS = Path(__file__).resolve().parents[2]


class _Failure(Exception):
    """Carry a safe failure code and optional diagnostic details."""

    def __init__(self, code: str, detail: str | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, content: bytes) -> None:
    """Write a complete temporary file beside the destination and replace it atomically."""
    with tempfile.TemporaryDirectory(
        dir=path.parent, prefix=f".{path.name}."
    ) as staging:
        temporary = Path(staging) / path.name
        with temporary.open("wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)


def _save_data(path: Path, data: dict) -> None:
    try:
        atomic_write(
            path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode()
        )
    except OSError:
        raise _Failure("data_write_failed") from None


def _append_summary(path: Path, summary: dict, core: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(summary, ensure_ascii=False, allow_nan=False) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        target = os.fstat(fd)
        with suppress(FileNotFoundError):
            source = core.stat()
            if (target.st_dev, target.st_ino) == (source.st_dev, source.st_ino):
                raise OSError("journal_overlaps_core")
        end = os.lseek(fd, 0, os.SEEK_END)
        # Keep only complete journal entries after an interrupted write.
        if end and os.pread(fd, 1, end - 1) != b"\n":
            while end:
                start = max(0, end - 4096)
                last_newline = os.pread(fd, end - start, start).rfind(b"\n")
                end = start if last_newline < 0 else start + last_newline + 1
                if last_newline >= 0:
                    break
            os.ftruncate(fd, end)
        try:
            if os.write(fd, payload) != len(payload):
                raise OSError("short_write")
            os.fsync(fd)
            _sync_directory(path.parent)
        except OSError:
            with suppress(OSError):
                os.ftruncate(fd, end)
            raise
    finally:
        os.close(fd)


def _journal_records(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _previous_results(config: Config, queries: set[str]) -> dict[str, list[dict]]:
    previous = {}
    for row in reversed(_journal_records(config.output.journal)):
        run_id = row.get("run_id")
        if (
            not isinstance(run_id, str)
            or Path(run_id).name != run_id
            or run_id in {"", ".."}
        ):
            continue
        try:
            saved = json.loads(
                (config.output.directory / run_id / "data.json").read_bytes()
            )
            if (
                saved.get("method") != METHOD
                or host_of(saved["site"]) != host_of(config.site)
                or saved.get("region") != config.serp.region
                or saved.get("depth") != config.serp.depth
            ):
                continue
            for cluster in saved["clusters"]:
                query = cluster["head"]["query"]
                measurement = cluster["serp"]
                results = measurement.get("results")
                if (
                    query in queries
                    and measurement["complete"] is True
                    and isinstance(results, list)
                ):
                    previous[query] = results
                    queries.remove(query)
        except (OSError, ValueError, AttributeError, KeyError, TypeError):
            continue
        if not queries:
            break
    return previous


def _movement(cluster: dict, previous: list[dict] | None) -> dict:
    current = cluster["ranks"]
    changes = dict.fromkeys(current)
    if previous is None:
        return changes
    ranks = dict.fromkeys(current)
    for result in previous:
        try:
            domain, rank = host_of(result["url"]), result["rank"]
        except (KeyError, TypeError):
            return changes
        if (
            not domain
            or type(rank) is not int
            or not 1 <= rank <= cluster["serp"]["depth"]
        ):
            return changes
        key = domain if domain in current else "__other__"
        old = ranks[key]
        ranks[key] = rank if old is None else min(old, rank)
    for domain, after in current.items():
        before = ranks[domain]
        if before is not None and after is not None:
            changes[domain] = before - after
        elif before is None and after is not None:
            changes[domain] = "entered"
        elif before is not None and cluster["serp"]["complete"]:
            changes[domain] = "left"
    return changes


def _skips(data: dict) -> list[dict]:
    skips = []
    for cluster in data["clusters"]:
        query = cluster["head"]["query"]
        measurement = cluster["serp"]
        if not measurement["complete"]:
            reason = measurement["stop_reason"]
            if reason in {"depth_reached", "end_of_results"}:
                reason = "unreadable_positions"
            skips.append(
                {
                    "query": query,
                    "reason": reason,
                    "checked": measurement["checked"],
                    "gaps": measurement["gaps"],
                }
            )
        for pair in cluster["pairs"]:
            for side in ("own", "rival"):
                if reason := pair.get(f"{side}_skip"):
                    skips.append(
                        {
                            "query": query,
                            "pair_id": pair["id"],
                            "url": pair[f"{side}_url"],
                            "reason": reason,
                        }
                    )
    return skips


def _available(pair: dict) -> bool:
    return pair["own_features"] is not None and pair["rival_features"] is not None


class _Run:
    """Track run artifacts and the latest saved and reviewed report versions."""

    def __init__(self, config: Config, config_path: Path):
        self.config = config
        self.config_path = config_path
        started = datetime.now(timezone.utc)
        self.run_id = f"{started:%Y%m%dT%H%M%S}-{uuid4().hex}"
        self.directory = config.output.directory / self.run_id
        self.report_path = self.directory / "report.md"
        self.data_path = self.directory / "data.json"
        self.attempts_path = self.directory / "attempts.jsonl"
        self.data = {
            "run_id": self.run_id,
            "site": config.site,
            "language": config.language,
            "started_at": started.isoformat(),
            "region": config.serp.region,
            "depth": config.serp.depth,
            "method": METHOD,
            "competitors": list(config.competitors),
            "selected_clusters": 0,
            "selected_heads": [],
            "clusters": [],
            "visibility": [],
            "report_version": None,
            "reviewed_version": None,
            "review_notes": None,
        }
        self.reviews = 0
        self.serp: Serp | None = None
        self.keys: tuple[str, ...] = ()

    def _has_key(self, data: object) -> bool:
        payload = json.dumps(data, ensure_ascii=False)
        return any(key in payload for key in self.keys)

    def _preflight(self) -> list[HeadQuery]:
        try:
            self.keys = read_keys(self.config_path.absolute().parent / ".env")
        except (OSError, ValueError):
            self.keys = ()
        try:
            heads = select_heads(
                read_core(self.config.core, self.config.site),
                self.config.clusters.max_per_run,
            )
        except ValueError as error:
            detail = str(error)
            for key in self.keys:
                detail = detail.replace(key, "[redacted]")
            raise _Failure("invalid_core", detail) from None
        except OSError:
            raise _Failure("core_read_failed") from None
        if not heads:
            raise _Failure("no_head_queries")
        if any(len(head.query) > 400 for head in heads):
            raise _Failure(
                "invalid_search_query", "A head query exceeds 400 characters"
            )
        if not self.keys:
            raise _Failure("invalid_credentials")
        if self._has_key(self.config.model_dump(mode="json")) or self._has_key(
            [
                {
                    "query": head.query,
                    "target": head.target_page,
                    "cluster": head.cluster_name,
                    "id": head.cluster_id,
                }
                for head in heads
            ]
        ):
            raise _Failure("credentials_in_inputs")
        return heads

    def _collect_search(
        self, head: HeadQuery, measurement: SearchMeasurement, previous: dict
    ) -> None:
        if self._has_key([vars(item) for item in measurement.results]):
            measurement = SearchMeasurement(
                measurement.depth, (), (), "invalid_response", measurement.attempts
            )
        cluster = select_matchup(
            head, measurement, self.config.site, self.config.competitors
        )
        cluster["findings"] = position_findings(cluster, self.rules)
        cluster["movement"] = _movement(cluster, previous.get(head.query))
        for pair in cluster["pairs"]:
            pair.update(
                own_features=None,
                rival_features=None,
                own_skip="not_fetched",
                rival_skip="not_fetched",
                verdict=None,
            )
        self.data["clusters"].append(cluster)
        self.data["visibility"] = visibility(
            self.data["clusters"],
            self.config.site,
            self.config.competitors,
            self.config.serp.depth,
        )
        _save_data(self.data_path, self.data)

    async def _search(self, heads: list[HeadQuery], previous: dict) -> None:
        config = self.config
        self.serp = Serp(
            api_key=self.keys[0], **config.serp.model_dump(exclude={"depth"})
        )
        async with self.serp:
            for head in heads:

                def save_cancelled(
                    measurement: SearchMeasurement, current: HeadQuery = head
                ) -> None:
                    # A save failure during cancellation must preserve the aborted outcome.
                    with suppress(_Failure):
                        self._collect_search(current, measurement, previous)

                measurement = await self.serp.search(
                    head.query, depth=config.serp.depth, on_cancel=save_cancelled
                )
                self._collect_search(head, measurement, previous)
        unavailable = sum(
            not cluster["serp"]["complete"] and not cluster["serp"]["results"]
            for cluster in self.data["clusters"]
        )
        if unavailable * 2 > len(heads):
            raise _Failure("search_unavailable_for_majority")

    async def _pages(self) -> None:
        cache = {}
        async with Crawler(**self.config.crawl.model_dump()) as crawler:
            for cluster in self.data["clusters"]:
                for pair in cluster["pairs"]:
                    for side in ("own", "rival"):
                        url = pair[f"{side}_url"]
                        if url not in cache:
                            features, reason = await crawler.fetch(url)
                            cache[url] = (
                                (None, "invalid_response")
                                if self._has_key(features)
                                else (features, reason)
                            )
                        pair[f"{side}_features"], pair[f"{side}_skip"] = cache[url]
                        _save_data(self.data_path, self.data)

    def _author_pairs(self) -> list[dict]:
        return [
            {
                **{
                    name: pair[name]
                    for name in (
                        "id",
                        "own_url",
                        "rival_url",
                        "rival_rank",
                        "roles",
                        "own_features",
                        "rival_features",
                    )
                },
                "query": cluster["head"]["query"],
                "own_rank": cluster["own_rank"],
            }
            for cluster in self.data["clusters"]
            for pair in cluster["pairs"]
            if _available(pair)
        ]

    async def _model(self, role, phase, data, output_type, validate=None):
        def validate_safe(answer) -> None:
            if self._has_key(answer.model_dump(mode="json")):
                raise ValueError("credentials_in_model_output")
            if validate is not None:
                validate(answer)

        config = self.config.models
        settings = getattr(config, role)
        instructions = self.instructions[role]
        if self._has_key(data) or self._has_key(instructions):
            raise _Failure("credentials_in_model_input")
        try:
            return await call_model(
                **settings.model_dump(),
                api_key=self.keys[1],
                instructions=instructions,
                data=data,
                output_type=output_type,
                attempts_path=self.attempts_path,
                phase=phase,
                role=role,
                model_retries=config.model_retries,
                timeout=config.timeout,
                run_deadline=self.deadline,
                max_output_tokens=config.max_output_tokens,
                validate_output=validate_safe,
            )
        except ModelError as error:
            reason = (
                error.code if error.code == "run_timeout" else f"{phase}_{error.code}"
            )
            raise _Failure(reason) from None
        except OSError:
            raise _Failure(f"{phase}_attempts_write_failed") from None

    async def _author(
        self, pairs: list[dict], revision: dict | None = None
    ) -> PageAnalysis:
        if not pairs and revision is None:
            return PageAnalysis(verdicts=[])
        data = {"language": self.config.language, "pairs": pairs}
        if revision is not None:
            data.update(revision)
        return await self._model(
            "author",
            "revision" if revision is not None else "comparison",
            data,
            PageAnalysis,
            lambda answer: validate_analysis(answer, pairs),
        )

    def _with_analysis(self, analysis: PageAnalysis) -> dict:
        verdicts = {
            verdict.pair_id: verdict.model_dump() for verdict in analysis.verdicts
        }
        model = {
            finding["pair_id"]: finding
            for finding in model_findings(analysis, self.rules)
        }
        clusters = []
        for cluster in self.data["clusters"]:
            pairs = [
                {**pair, "verdict": verdicts.get(pair["id"])}
                for pair in cluster["pairs"]
            ]
            findings = [
                item
                for item in cluster["findings"]
                if item["kind"] in {"absent", "behind"}
            ]
            findings.extend(model[pair["id"]] for pair in pairs if pair["id"] in model)
            clusters.append({**cluster, "pairs": pairs, "findings": findings})
        return {**self.data, "clusters": clusters}

    def _save_report(self, data: dict) -> str:
        report = render_report(data, self.template)
        if any(key in report for key in self.keys):
            raise _Failure("credentials_in_report")
        try:
            atomic_write(self.report_path, report.encode())
        except OSError:
            raise _Failure("report_write_failed") from None
        data["report_version"] = (data["report_version"] or 0) + 1
        self.data = data
        _save_data(self.data_path, self.data)
        return report

    def _review_facts(self) -> dict:
        facts = {
            key: self.data[key]
            for key in ("site", "region", "depth", "competitors", "visibility")
        }
        facts["clusters"] = [
            {
                **cluster,
                "serp": {
                    k: v
                    for k, v in cluster["serp"].items()
                    if k not in {"results", "attempts"}
                },
            }
            for cluster in self.data["clusters"]
        ]
        return facts

    async def _review(self, pairs: list[dict], report: str) -> str:
        limit = self.config.review.max_iterations
        for iteration in range(1, limit + 1):
            self.reviews += 1
            critique = await self._model(
                "critic",
                "review",
                {
                    "language": self.config.language,
                    "report": report,
                    "facts": self._review_facts(),
                },
                Critique,
            )
            self.data["reviewed_version"] = self.data["report_version"]
            notes = [note.model_dump() for note in critique.notes]
            self.data["review_notes"] = notes
            _save_data(self.data_path, self.data)
            if not notes:
                return "collection_gaps" if _skips(self.data) else "completed"
            if iteration < limit:
                analysis = await self._author(
                    pairs, {"reviewed_report": report, "notes": notes}
                )
                report = self._save_report(self._with_analysis(analysis))
            else:
                break
        return "review_notes_open"

    async def execute(self) -> str:
        self.deadline = time.monotonic() + self.config.run_timeout
        async with asyncio.timeout(self.config.run_timeout):
            heads = self._preflight()
            try:
                self.rules = load_rules(_ASSETS / "criteria" / "rules.yaml")
                guide = (
                    _ASSETS / "docs" / "instructions" / "en" / "guide.md"
                ).read_text(encoding="utf-8")
                self.instructions = {
                    role: (_ASSETS / "prompts" / f"{role}.md").read_text(
                        encoding="utf-8"
                    )
                    + "\n\n"
                    + guide
                    for role in ("author", "critic")
                }
                self.template = (_ASSETS / "prompts" / "report-template.md").read_text(
                    encoding="utf-8"
                )
            except (OSError, ValueError, TypeError, YAMLError):
                raise _Failure("invalid_installation_files") from None
            self.data["selected_clusters"] = len(heads)
            self.data["selected_heads"] = [asdict(head) for head in heads]
            _save_data(self.data_path, self.data)
            previous = _previous_results(self.config, {head.query for head in heads})
            await self._search(heads, previous)
            await self._pages()
            pairs = self._author_pairs()
            analysis = await self._author(pairs)
            self.data = self._with_analysis(analysis)
            _save_data(self.data_path, self.data)
            report = self._save_report(self.data)
            return await self._review(pairs, report)

    def summary(self, status: str, reason: str) -> dict:
        attempts = _journal_records(self.attempts_path)
        costs = [row["cost_usd"] for row in attempts if row.get("cost_usd") is not None]
        version = self.data["report_version"]
        reviewed = self.data["reviewed_version"]
        notes = self.data["review_notes"]
        review_state = "not_reviewed"
        if version is None:
            review_state = "no_report"
        elif version == reviewed:
            review_state = "changes_requested" if notes else "accepted"
        pairs = [pair for cluster in self.data["clusters"] for pair in cluster["pairs"]]
        skips = _skips(self.data)
        if status == "aborted":
            attempted = {cluster["head"]["query"] for cluster in self.data["clusters"]}
            skips.extend(
                {"query": head["query"], "reason": "not_started"}
                for head in self.data["selected_heads"]
                if head["query"] not in attempted
            )
        return {
            "run_id": self.run_id,
            "status": status,
            "reason": reason,
            "data": str(self.data_path) if self.data_path.is_file() else None,
            "report": str(self.report_path) if version is not None else None,
            "report_version": version,
            "reviewed_version": reviewed,
            "review_state": review_state,
            "selected_clusters": self.data["selected_clusters"],
            "collected_clusters": len(self.data["clusters"]),
            "complete_clusters": sum(
                cluster["serp"]["complete"] for cluster in self.data["clusters"]
            ),
            "pairs": len(pairs),
            "comparisons": sum(pair["verdict"] is not None for pair in pairs),
            "skips": skips,
            "reviews": self.reviews,
            "open_notes": len(notes) if notes is not None else None,
            "yandex_requests": self.serp.requests_sent if self.serp is not None else 0,
            "model_attempts": len(attempts),
            "openrouter_cost_usd": sum(costs) if costs else None,
            "openrouter_attempts_without_cost": len(attempts) - len(costs),
        }


async def execute_run(config: Config, config_path: Path) -> dict:
    """Run the comparison and record the last saved report and its review status."""
    run = _Run(config, config_path)
    detail = None
    try:
        run.directory.mkdir(parents=True)
        run.attempts_path.touch()
        reason = await run.execute()
        status = "ok" if reason == "completed" else "partial"
    except _Failure as error:
        reason, detail = error.code, error.detail
        status = (
            "aborted"
            if reason == "run_timeout"
            else ("partial" if run.data["report_version"] is not None else "error")
        )
    except TimeoutError:
        status, reason = "aborted", "run_timeout"
    except asyncio.CancelledError:
        status, reason = "aborted", "signal"
    except (OSError, ValueError):
        status = "partial" if run.data["report_version"] is not None else "error"
        reason = "run_io_failed"

    summary = run.summary(status, reason)
    if detail is not None:
        summary["detail"] = detail
    try:
        _append_summary(config.output.journal, summary, config.core)
    except OSError:
        summary["journal_error"] = "journal_write_failed"
        if status == "ok":
            summary.update(status="partial", reason="journal_write_failed")
    return summary
