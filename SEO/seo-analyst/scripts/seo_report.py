"""Run the audit phases and preserve completed artifacts on failure."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path
from threading import Event, Thread
from typing import Literal
from urllib.parse import urlsplit

import checks as checks_module
import httpx
import llm
import yaml
from checks import CHECKS, LLM_CHECKS, SITE_WIDE, Context
from crawler import Fetcher, crawl, folder_host, recrawl_with_playwright
from localization import localize_records
from pydantic import (
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

VERSION = "0.2.0"
REPO = Path(__file__).resolve().parent.parent
RULES_PATH = REPO / "criteria" / "rules.yaml"
URL_EXAMPLES = 5
TEXT_WORDS = 500
PROGRESS_INTERVAL_SEC = 30
log = logging.getLogger("seo_report")


MESSAGES = {
    "execution_error": ("Audit execution failed.", "Ошибка выполнения аудита."),
    "invalid_configuration": (
        "Invalid configuration or resources.",
        "Некорректный конфиг или ресурсы.",
    ),
    "configuration_unreadable": (
        "Cannot read configuration.",
        "Не удалось прочитать конфиг.",
    ),
    "invalid_rules": ("Invalid rule registry.", "Некорректный реестр норм."),
    "invalid_registry": (
        "Rule registry does not match implemented checks.",
        "Реестр норм не совпадает с проверками.",
    ),
    "resources_unreadable": (
        "Cannot read required audit resources.",
        "Не удалось прочитать обязательные ресурсы аудита.",
    ),
    "unknown_check": (
        "An excluded check is outside the registry.",
        "Исключённая проверка отсутствует в реестре.",
    ),
    "playwright_missing": (
        "Install Playwright to enable JS rendering.",
        "Для JS-обхода требуется Playwright.",
    ),
    "homepage_unavailable": (
        "Homepage is unavailable.",
        "Главная страница недоступна.",
    ),
    "dotenv_unreadable": (
        "Cannot read .env beside the configuration.",
        "Не удалось прочитать .env рядом с конфигом.",
    ),
    "missing_key": (
        "Set OPENROUTER_API_KEY in .env.",
        "Укажите OPENROUTER_API_KEY в .env.",
    ),
    "authentication": (
        "OpenRouter rejected the API key.",
        "OpenRouter отклонил ключ API.",
    ),
    "insufficient_credits": (
        "Insufficient OpenRouter credits.",
        "Недостаточно средств OpenRouter.",
    ),
    "acceptance_budget_exhausted": (
        "The remaining acceptance budget cannot cover another model attempt.",
        "Остатка бюджета приёмки недостаточно для следующей попытки обращения к модели.",
    ),
    "acceptance_spend_limit_reached": (
        "Known acceptance spending has reached the spending target; "
        "the next request was not sent.",
        "Известный расход приёмки достиг ориентира; следующий запрос не отправлен.",
    ),
    "acceptance_price_exceeded": (
        "The reported model cost exceeded its reservation; acceptance has stopped.",
        "Стоимость обращения к модели превысила резерв; приёмка остановлена.",
    ),
    "forbidden": ("OpenRouter denied access.", "OpenRouter запретил доступ."),
    "model_unavailable": (
        "The selected model is unavailable.",
        "Выбранная модель недоступна.",
    ),
    "invalid_request": (
        "OpenRouter rejected the request; check model and context limits.",
        "OpenRouter отклонил запрос; проверьте модель и предел контекста.",
    ),
    "unsupported_configuration": (
        "The model does not support the selected configuration.",
        "Модель не поддерживает выбранные настройки.",
    ),
    "certificate": (
        "OpenRouter certificate verification failed.",
        "Не пройдена проверка сертификата OpenRouter.",
    ),
    "network": (
        "Cannot connect to OpenRouter.",
        "Не удалось подключиться к OpenRouter.",
    ),
    "rate_limit": (
        "OpenRouter request limit reached.",
        "Достигнут предел запросов OpenRouter.",
    ),
    "service_error": ("OpenRouter service error.", "Ошибка сервиса OpenRouter."),
    "http_error": (
        "OpenRouter HTTP request failed.",
        "Ошибка HTTP-запроса OpenRouter.",
    ),
    "client_error": ("Model client failed.", "Ошибка клиента модели."),
    "invalid_output": (
        "The model returned an invalid result.",
        "Модель вернула некорректный результат.",
    ),
    "length": (
        "The model response was truncated.",
        "Ответ модели оборван по пределу длины.",
    ),
    "content_filter": ("The model response was blocked.", "Ответ модели заблокирован."),
    "incomplete": ("The model response is incomplete.", "Ответ модели не завершён."),
    "timeout": ("Model request timed out.", "Истекло время запроса модели."),
    "run_timeout": (
        "Audit time limit reached before the next phase.",
        "Общий срок аудита истёк перед следующей фазой.",
    ),
    "interrupted": ("Audit interrupted by a signal.", "Аудит прерван сигналом."),
    "aborted": ("Model request interrupted.", "Запрос модели прерван."),
    "js_rendered": (
        "Enable render_js for this client-rendered site.",
        "Включите render_js для сайта с клиентским рендерингом.",
    ),
}


def diagnostic(code: str, language: str) -> str:
    """Resolve fixed diagnostics without exposing upstream exception text."""
    return MESSAGES.get(code, MESSAGES["execution_error"])[language == "ru"]


@contextmanager
def _progress(phase: Literal["crawl", "checks"], language: str) -> Iterator[None]:
    """Показывает ход синхронной фазы без данных сайта и останавливает поток при выходе."""
    name = {
        "crawl": ("Crawling", "Обход сайта"),
        "checks": ("Programmatic checks", "Программные проверки"),
    }[phase][language == "ru"]
    started = time.monotonic()
    stop = Event()
    completed = False

    def heartbeat() -> None:
        while not stop.wait(PROGRESS_INTERVAL_SEC):
            elapsed = int(time.monotonic() - started)
            message = (
                f"{name}: выполняется, прошло {elapsed} с."
                if language == "ru"
                else f"{name}: working, elapsed {elapsed} s."
            )
            print(message, flush=True)

    print(f"{name}: " + ("начало." if language == "ru" else "started."), flush=True)
    thread = Thread(target=heartbeat, name="seo-audit-progress", daemon=True)
    thread.start()
    try:
        yield
        completed = True
    finally:
        stop.set()
        thread.join()
        if language == "ru":
            result = "завершено." if completed else "прервано."
        else:
            result = "completed." if completed else "stopped."
        print(f"{name}: {result}", flush=True)


class Settings(BaseModel):
    """Reject coercion of mistyped configuration values."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)


class CrawlCfg(Settings):
    """Configure collection without changing its algorithm."""

    max_pages: int = Field(default=100, gt=0)
    delay_sec: float = Field(default=0.5, ge=0)
    timeout_sec: float = Field(default=30, gt=0)
    respect_robots: bool = True
    render_js: bool = False
    user_agent: str = "seo-analyst"


class ModelCfg(Settings):
    """Select an exact OpenRouter model and schema mode."""

    model: str = Field(min_length=1)
    structured_output: bool = False
    max_output_tokens: int = Field(default=llm.DEFAULT_MAX_OUTPUT_TOKENS, gt=0)

    @field_validator("model")
    @classmethod
    def valid_model(cls, value: str) -> str:
        """Require a populated model identifier."""
        if not value.strip():
            raise ValueError("empty model")
        return value


class ModelsCfg(Settings):
    """Keep author and critic independently configurable."""

    author: ModelCfg
    critic: ModelCfg


class LimitsCfg(Settings):
    """Bound individual attempts and phase start times."""

    model_timeout_sec: float = Field(default=180, gt=0)
    run_timeout_sec: float = Field(default=1800, gt=0)
    model_retries: int = Field(default=2, ge=0)


class OutputCfg(Settings):
    """Resolve outputs beside the selected configuration."""

    directory: str = Field(default="runs", min_length=1)
    journal: str = Field(default="runs.jsonl", min_length=1)


class Config(Settings):
    """Validate public audit settings before starting collection."""

    site: str
    language: Literal["en", "ru"] = "en"
    crawl: CrawlCfg = Field(default_factory=CrawlCfg)
    skip: list[str] = Field(
        default_factory=list, validation_alias=AliasPath("checks", "skip")
    )
    models: ModelsCfg
    max_iterations: int = Field(
        default=3, gt=0, validation_alias=AliasPath("review", "max_iterations")
    )
    limits: LimitsCfg = Field(default_factory=LimitsCfg)
    output: OutputCfg = Field(default_factory=OutputCfg)

    @field_validator("site")
    @classmethod
    def valid_site(cls, value: str) -> str:
        """Require an HTTP site without embedded credentials."""
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username
            or parts.password
        ):
            raise ValueError("invalid site")
        return value


class Rule(BaseModel):
    """Read the packaged rule metadata and thresholds."""

    id: str
    name: str
    who: Literal["code", "llm"]
    scope: Literal["page", "site"]
    severity: Literal["critical", "important", "minor"]
    norm: str
    params: dict = Field(default_factory=dict)


class StopRun(BaseException):
    """Carry a safe status and a fixed diagnostic code."""

    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def check_deadline(deadline: float, phase: str) -> None:
    """Prevent the next phase without interrupting a running operation."""
    if time.monotonic() >= deadline:
        raise StopRun("timeout", "run_timeout")


def load_config(path: Path) -> Config:
    """Read one explicitly selected YAML configuration."""
    return Config.model_validate(yaml.safe_load(path.read_text("utf-8")))


def load_rules(path: Path) -> dict[str, Rule]:
    """Загружает реестр норм; принимает только список записей."""
    records = yaml.safe_load(path.read_text("utf-8"))
    if not isinstance(records, list):
        raise StopRun("error", "invalid_rules")
    rules = [Rule.model_validate(item) for item in records]
    if len({r.id for r in rules}) != len(rules):
        raise StopRun("error", "invalid_rules")
    return {r.id: r for r in rules}


def preflight(cfg: Config, rules: dict[str, Rule]) -> None:
    """Check resources and homepage availability before creating a run."""
    if cfg.crawl.render_js and find_spec("playwright") is None:
        raise StopRun("error", "playwright_missing")
    if {r.id for r in rules.values() if r.who == "code"} != set(CHECKS) or {
        r.id for r in rules.values() if r.who == "llm"
    } != set(LLM_CHECKS):
        raise StopRun("error", "invalid_registry")
    if set(cfg.skip) - rules.keys():
        raise StopRun("error", "unknown_check")
    try:
        response = httpx.get(
            cfg.site,
            follow_redirects=True,
            timeout=cfg.crawl.timeout_sec,
            headers={"User-Agent": cfg.crawl.user_agent},
            verify=False,
        )
        if response.status_code >= 400:
            raise StopRun("error", "homepage_unavailable")
    except httpx.HTTPError:
        raise StopRun("error", "homepage_unavailable") from None


def write_json(path: Path, data: dict) -> None:
    """Write a completed result using an atomic replacement."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    temporary.replace(path)


def append_json(path: Path, data: dict) -> None:
    """Persist a journal record before proceeding to the next operation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False) + "\n")


def usage_summary(attempts: list[dict]) -> dict:
    """Keep known totals distinct from attempts with unavailable usage."""
    result = {"attempts": len(attempts)}
    for field in ("input_tokens", "output_tokens", "cost_usd"):
        known = [item[field] for item in attempts if item.get(field) is not None]
        result[field] = sum(known) if known else None
        result[field + "_unknown_attempts"] = len(attempts) - len(known)
    return result


def rule_meta(rule: Rule) -> dict:
    """Return immutable rule metadata for a result record."""
    return {
        "id": rule.id,
        "name": rule.name,
        "who": rule.who,
        "scope": rule.scope,
        "severity": rule.severity,
        "norm": rule.norm,
    }


def run_checks(cfg: Config, rules: dict[str, Rule], ctx: Context) -> list[dict]:
    """Run site-wide checks after page checks and isolate check failures."""
    order = [i for i in CHECKS if i not in SITE_WIDE] + [
        i for i in CHECKS if i in SITE_WIDE
    ]
    records = []
    for check_id in order:
        rule = rules[check_id]
        record = rule_meta(rule)
        if check_id in cfg.skip:
            record |= {"status": "skipped", "affected_count": 0, "findings": []}
            records.append(record)
            continue
        try:
            result = CHECKS[check_id](ctx, rule.params)
        except Exception:  # A failed check must not prevent remaining checks.
            log.error("%s: check_error", check_id)
            record |= {
                "status": "error",
                "affected_count": 0,
                "findings": [],
                "error": "Проверка завершилась ошибкой."
                if cfg.language == "ru"
                else "Check failed.",
            }
            records.append(record)
            continue
        record |= {
            "status": result.status,
            "affected_count": len({f["url"] for f in result.findings}),
            "findings": result.findings,
        }
        if result.reason:
            record["reason"] = result.reason

        records.append(record)
    return localize_records(records, cfg.language)


def js_render_record(language: str) -> dict:
    """Represent client rendering as a separate site-level violation."""
    return {
        "id": "JS",
        "name": "Сайт рендерится на клиенте"
        if language == "ru"
        else "Client-rendered site",
        "who": "code",
        "scope": "site",
        "severity": "critical",
        "norm": "разметка отдаётся сервером"
        if language == "ru"
        else "Server-rendered markup",
        "status": "violation",
        "affected_count": 1,
        "findings": [
            {
                "url": "весь сайт" if language == "ru" else "whole site",
                "actual": "title и H1 отсутствуют более чем на трети страниц"
                if language == "ru"
                else "title and H1 missing on more than one third of pages",
            }
        ],
    }


def build_findings(cfg: Config, run_id: str, site, records: list[dict]) -> dict:
    """Count programmatic violation records, not affected URLs."""
    totals = {"critical": 0, "important": 0, "minor": 0}
    for record in records:
        if record["status"] == "violation":
            totals[record["severity"]] += 1
    return {
        "run_id": run_id,
        "version": VERSION,
        "language": cfg.language,
        "site": cfg.site,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pages_crawled": len(site.html_pages),
        "js_rendered": site.js_rendered,
        "skipped": list(cfg.skip),
        "totals": totals,
        "checks": records,
    }


# Analysis inputs


def findings_digest(findings: dict) -> str:
    """Limit example observations without changing totals."""
    compact = dict(findings)
    compact["checks"] = [
        {
            **{k: v for k, v in record.items() if k != "findings"},
            "examples": [f["url"] for f in record["findings"][:URL_EXAMPLES]],
        }
        for record in findings["checks"]
    ]
    return json.dumps(compact, ensure_ascii=False, indent=2)


def pages_digest(site) -> str:
    """Supply every collected HTML page with a bounded text fragment."""
    pages = []
    for page in site.html_pages:
        types: set[str] = set()
        checks_module.schema_types(page.jsonld, types)
        pages.append(
            {
                "url": page.url,
                "title": page.title,
                "description": page.description,
                "h1": page.headings.get("h1", []),
                "og:title": page.og.get("og:title"),
                "og:description": page.og.get("og:description"),
                "jsonld_types": sorted(types),
                "images": [
                    {"src": img["src"], "alt": img["alt"]} for img in page.images
                ],
                "text": " ".join(page.text.split()[:TEXT_WORDS]),
                "text_truncated": len(page.text.split()) > TEXT_WORDS,
            }
        )
    return json.dumps(pages, ensure_ascii=False, indent=2)


def analysis_records(rules: dict[str, Rule], response, skip: list[str]) -> list[dict]:
    """Apply packaged metadata while retaining the accepted response semantics."""
    records = []
    for item in response.checks:
        if item.id in skip:
            continue
        records.append(
            {
                **rule_meta(rules[item.id]),
                "status": "violation"
                if item.verdict == "violation" and item.urls
                else "ok",
                "affected_count": len(set(item.urls)),
                "findings": [{"url": url, "actual": item.note} for url in item.urls],
                "note": item.note,
            }
        )
    return records


def execute(
    cfg: Config,
    rules: dict[str, Rule],
    run_dir: Path,
    run_id: str,
    entry: dict,
    deadline: float,
    api_key: str,
    resources: dict,
    attempts: list[dict],
) -> None:
    """Run ordered phases while retaining the last completed report."""

    def record_attempt(item: dict) -> None:
        append_json(run_dir / "attempts.jsonl", item)

    def model(phase: str, data: dict):
        role = "critic" if phase == "critic" else "author"
        selected = getattr(cfg.models, role)
        output_type = {
            "analysis": llm.AnalysisResponse,
            "critic": llm.CriticResponse,
        }.get(phase, str)
        return asyncio.run(
            llm.call_model(
                model=selected.model,
                api_key=api_key,
                prompt=llm.build_prompt(phase, cfg.language, data, resources),
                output_type=output_type,
                attempts=attempts,
                structured_output=selected.structured_output,
                retries=cfg.limits.model_retries,
                timeout=cfg.limits.model_timeout_sec,
                max_output_tokens=selected.max_output_tokens,
                phase=phase,
                role=role,
                on_attempt=record_attempt,
            )
        )

    fetcher = Fetcher(cfg.crawl, cfg.site)
    previous_disabled = log.disabled
    try:
        # Collection diagnostics may contain raw network errors and page data.
        log.disabled = True
        with _progress("crawl", cfg.language):
            site = crawl(cfg, fetcher)
            entry["pages_crawled"] = len(site.html_pages)
            entry["js_rendered"] = site.js_rendered
            if site.js_rendered:
                if not cfg.crawl.render_js:
                    raise StopRun("error", "js_rendered")
                recrawl_with_playwright(cfg, site)
                entry["pages_crawled"] = len(site.html_pages)
        with _progress("checks", cfg.language):
            records = run_checks(
                cfg, rules, Context(cfg=cfg, site=site, fetcher=fetcher)
            )
        if site.js_rendered:
            records.insert(0, js_render_record(cfg.language))
        findings = build_findings(cfg, run_id, site, records)
        write_json(run_dir / "findings.json", findings)
        entry["findings"] = dict(findings["totals"])
    finally:
        log.disabled = previous_disabled
        fetcher.close()

    check_deadline(deadline, "analysis")
    pages = json.loads(pages_digest(site))
    response = model(
        "analysis",
        {"findings_digest": json.loads(findings_digest(findings)), "pages": pages},
    )
    analysis = {
        "run_id": run_id,
        "version": VERSION,
        "language": cfg.language,
        "checks": localize_records(
            analysis_records(rules, response, cfg.skip), cfg.language
        ),
    }
    write_json(run_dir / "analysis.json", analysis)
    for record in analysis["checks"]:
        if record["status"] == "violation":
            entry["findings"][record["severity"]] += 1
    evidence = [
        dict(summary, canonical=page.canonical, depth=page.depth)
        for summary, page in zip(pages, site.html_pages)
    ]
    data = llm.report_data(
        {"findings": findings, "analysis": analysis, "page_evidence": evidence}
    )
    check_deadline(deadline, "draft")
    draft = model("draft", data)
    report = run_dir / "report.md"

    def save_report(text: str) -> None:
        temporary = run_dir / "report.md.tmp"
        temporary.write_text(text, "utf-8")
        temporary.replace(report)

    save_report(draft)
    for iteration in range(1, cfg.max_iterations + 1):
        check_deadline(deadline, "critic")
        entry["iterations"] = iteration
        issues = model("critic", dict(data, draft=draft))
        entry["unresolved"] = len(issues.issues)
        if not issues.issues or iteration == cfg.max_iterations:
            return
        draft = model(
            "revise", dict(data, draft=draft, issues=issues.model_dump()["issues"])
        )
        save_report(draft)


def run_audit(
    cfg: Config, rules: dict[str, Rule], config_dir: Path, api_key: str, resources: dict
) -> tuple[dict, Path]:
    """Allocate a fresh result directory and append exactly one run summary."""
    directory = config_dir / cfg.output.directory
    journal = config_dir / cfg.output.journal
    number = 1
    if journal.exists():
        for line in journal.read_text("utf-8").splitlines():
            if line.strip():
                number = max(number, int(json.loads(line)["run"]) + 1)
    started = datetime.now(timezone.utc)
    host = folder_host(urlsplit(cfg.site).hostname or "site")
    while True:
        run_id = f"{number:04d}-{host}-{started.strftime('%Y%m%d-%H%M')}"
        run_dir = directory / run_id
        try:
            run_dir.mkdir(parents=True, exist_ok=False)
            break
        except FileExistsError:
            number += 1
    entry = {
        "run": number,
        "run_id": run_id,
        "version": VERSION,
        "language": cfg.language,
        "started_at": started.isoformat(),
        "status": "error",
        "site": cfg.site,
        "pages_crawled": 0,
        "js_rendered": False,
        "skipped": list(cfg.skip),
        "findings": dict.fromkeys(("critical", "important", "minor"), 0),
        "iterations": 0,
        "unresolved": 0,
        "error": None,
    }
    attempts: list[dict] = []
    old_handlers = {}

    def on_signal(signum, frame):
        raise StopRun("aborted", "interrupted")

    clock = time.monotonic()
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            old_handlers[signum] = signal.signal(signum, on_signal)
        execute(
            cfg,
            rules,
            run_dir,
            run_id,
            entry,
            clock + cfg.limits.run_timeout_sec,
            api_key,
            resources,
            attempts,
        )
        entry["status"] = "ok"
    except StopRun as exc:
        entry["status"] = (
            "aborted"
            if exc.status == "aborted"
            else ("partial" if (run_dir / "report.md").exists() else "error")
        )
        entry["error"] = exc.reason
    except asyncio.CancelledError:
        entry["status"] = "aborted"
        entry["error"] = "aborted"
    except llm.ModelError as exc:
        entry["status"] = "partial" if (run_dir / "report.md").exists() else "error"
        entry["error"] = exc.code
        if (
            exc.code
            in {"acceptance_budget_exhausted", "acceptance_spend_limit_reached"}
            and attempts
            and attempts[-1].get("error_code") == exc.code
        ):
            # Нумерация начинается заново при каждом вызове: переход через первую
            # попытку приписал бы отказу старую ошибку другой фазы или рецензии.
            for attempt in reversed(attempts):
                if attempt["attempt"] == 1:
                    code = attempt.get("error_code")
                    if (
                        attempt.get("outcome") == "error"
                        and code in MESSAGES
                        and code != exc.code
                    ):
                        entry["initial_error"] = {
                            "code": code,
                            "exception_types": list(attempt.get("exception_types", [])),
                            "message": diagnostic(code, cfg.language),
                        }
                    break
    except Exception:
        entry["status"] = "partial" if (run_dir / "report.md").exists() else "error"
        entry["error"] = "execution_error"
    finally:
        for signum, handler in old_handlers.items():
            signal.signal(signum, handler)
        entry["finished_at"] = datetime.now(timezone.utc).isoformat()
        entry["duration_sec"] = round(time.monotonic() - clock)
        entry["error_message"] = (
            diagnostic(entry["error"], cfg.language) if entry["error"] else None
        )
        entry["usage"] = usage_summary(attempts)
        for role in ("author", "critic"):
            role_attempts = [item for item in attempts if item["role"] == role]
            entry[role] = {
                "model": getattr(cfg.models, role).model,
                "usage": usage_summary(role_attempts),
            }
        append_json(journal, entry)
    return entry, run_dir


def main(argv: list[str] | None = None) -> int:
    """Load explicit settings, then report a safe localized run outcome."""
    parser = argparse.ArgumentParser(description="SEO audit")
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    language = "en"
    preflight_code = "configuration_unreadable"
    try:
        config_path = args.config.resolve()
        raw = yaml.safe_load(config_path.read_text("utf-8"))
        if isinstance(raw, dict) and raw.get("language") == "ru":
            language = "ru"
        preflight_code = "invalid_configuration"
        cfg = Config.model_validate(raw)
        preflight_code = "resources_unreadable"
        rules = load_rules(RULES_PATH)
        resources = llm.load_resources(REPO)
        api_key = llm.read_key(config_path.parent / ".env")
        preflight(cfg, rules)
    except (
        OSError,
        ValueError,
        yaml.YAMLError,
        ValidationError,
        StopRun,
        llm.ModelError,
    ) as exc:
        code = (
            exc.code
            if isinstance(exc, llm.ModelError)
            else exc.reason
            if isinstance(exc, StopRun)
            else preflight_code
        )
        print(diagnostic(code, language), file=sys.stderr)
        return 1
    try:
        entry, run_dir = run_audit(cfg, rules, config_path.parent, api_key, resources)
    except (OSError, ValueError, KeyError, TypeError):
        print(
            "Не удалось создать или записать результаты."
            if language == "ru"
            else "Cannot create or write audit results.",
            file=sys.stderr,
        )
        return 1
    print(("Статус" if language == "ru" else "Status") + ": " + entry["status"])
    if "initial_error" in entry:
        initial = entry["initial_error"]
        types = ", ".join(initial["exception_types"])
        print(
            ("Первичная ошибка" if language == "ru" else "Initial error")
            + ": "
            + initial["code"]
            + " — "
            + initial["message"]
            + (f" ({types})" if types else "")
        )
    if entry["error"]:
        print(
            ("Причина" if language == "ru" else "Reason")
            + ": "
            + entry["error_message"]
        )
    print(("Результаты" if language == "ru" else "Results") + ": " + str(run_dir))
    return 0 if entry["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
