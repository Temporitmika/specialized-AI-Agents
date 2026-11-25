"""Read settings and access keys for one site from the selected directory."""

from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .core import http_url, region_codes
from .model_phases import ModelSettings, RoleSettings
from .report import SiteSettings
from .run import CrawlSettings, RunConfig, WordstatSettings

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Settings(BaseModel):
    """Validate YAML value types and reject unknown setting names."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class _Site(_Settings):
    """Accept a numeric region code as an integer or a string."""

    url: _Text
    region: int | str
    section: _Text = "/"
    priorities: list[_Text] = Field(default_factory=list)
    stop_topics: list[_Text] = Field(default_factory=list)
    language: Literal["ru", "en"] = "ru"
    min_demand: int = Field(SiteSettings.min_demand, gt=0)

    def settings(self) -> SiteSettings:
        """Validate the crawl scope before creating the run directory."""
        if (
            not http_url(self.url)
            or urlsplit(self.url).path not in ("", "/")
            or any(marker in self.url for marker in ("?", "#"))
        ):
            raise ValueError("site.url must be the root HTTP(S) URL of the site")
        section = unquote(self.section)
        if (
            not self.section.startswith("/")
            or section.startswith("//")
            or any(marker in self.section for marker in ("?", "#"))
            or "\\" in section
            or any(part in {".", ".."} for part in section.split("/"))
            or not http_url(self.url.rstrip("/") + self.section)
        ):
            raise ValueError("site.section must be a path from the site root starting with /")
        return SiteSettings(
            url=self.url,
            region=region_codes((self.region,))[0],
            section=self.section,
            priorities=tuple(self.priorities),
            stop_topics=tuple(self.stop_topics),
            language=self.language,
            min_demand=self.min_demand,
        )


class _Crawl(_Settings):
    """Validate crawl limits before the first HTTP request."""

    max_pages: int = Field(CrawlSettings.max_pages, ge=1, le=CrawlSettings.max_pages)
    max_requests: int = Field(CrawlSettings.max_requests, gt=0)
    delay_sec: float = Field(CrawlSettings.delay_sec, ge=0)
    timeout_sec: float = Field(CrawlSettings.timeout_sec, gt=0)


class _Wordstat(_Settings):
    """Validate measurement limits and the path to the shared quota database."""

    folder_id: Annotated[_Text, Field(max_length=50)]
    quota_path: _Text = "wordstat-quota.sqlite3"
    hourly_limit: int = Field(WordstatSettings.hourly_limit, gt=0)
    run_limit: int = Field(WordstatSettings.run_limit, gt=0)
    retry_reserve: int = Field(WordstatSettings.retry_reserve, ge=0)
    retries: int = Field(WordstatSettings.retries, ge=0)
    rps: float = Field(WordstatSettings.rps, gt=0)
    timeout: float = Field(WordstatSettings.timeout, gt=0)
    num_phrases: int = Field(WordstatSettings.num_phrases, ge=1, le=2000)
    candidate_limit: int = Field(WordstatSettings.candidate_limit, ge=0)


class _Role(_Settings):
    """Configure each model role independently."""

    model: _Text
    context_tokens: int = RoleSettings.context_tokens
    max_input_tokens: int = RoleSettings.max_input_tokens
    max_output_tokens: int = RoleSettings.max_output_tokens
    timeout: float = RoleSettings.timeout
    model_retries: int = RoleSettings.model_retries
    structured_output: bool = RoleSettings.structured_output


class _CriticRole(_Role):
    """Reserve output capacity for a critique covering every selection decision."""

    context_tokens: int = 245_760
    max_output_tokens: int = 49_152


class _Models(_Settings):
    """Set role-specific options and a shared request budget."""

    author: _Role
    critic: _CriticRole
    max_calls: int = ModelSettings.max_calls
    review_limit: int = ModelSettings.review_limit


class _File(_Settings):
    """Represent settings before resolving paths relative to the YAML file."""

    site: _Site
    models: _Models
    wordstat: _Wordstat
    crawl: _Crawl = Field(default_factory=_Crawl)
    query_language: _Text = "ru"
    directory: _Text = "runs"
    journal: _Text = "runs.jsonl"


def load_config(path: Path) -> RunConfig:
    """Load the YAML configuration and resolve paths relative to its directory."""
    path = Path(path)
    try:
        data = _File.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, UnicodeError):
        raise ValueError("The configuration must be valid UTF-8 YAML") from None
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        location = ".".join(map(str, issue["loc"])) or "YAML"
        raise ValueError(f"Invalid setting {location}: {issue['msg']}") from None

    models = ModelSettings(
        author=RoleSettings(**data.models.author.model_dump()),
        critic=RoleSettings(**data.models.critic.model_dump()),
        max_calls=data.models.max_calls,
        review_limit=data.models.review_limit,
    )
    ws = data.wordstat
    if ws.retry_reserve >= min(ws.hourly_limit, ws.run_limit):
        raise ValueError(
            "wordstat.retry_reserve must be less than both hourly_limit and run_limit"
        )
    directory = (path.parent / data.directory).resolve()
    journal = (path.parent / data.journal).resolve()
    quota_path = (path.parent / ws.quota_path).resolve()
    paths = (
        directory,
        journal,
        quota_path,
        path.resolve(),
        path.with_name(".env").resolve(),
    )
    if len(set(paths)) != len(paths):
        raise ValueError(
            "The output directory, journal, quota database, YAML and .env "
            "must have distinct paths"
        )
    wordstat = WordstatSettings(
        **ws.model_dump(exclude={"quota_path"}), quota_path=quota_path
    )
    return RunConfig(
        site=data.site.settings(),
        models=models,
        wordstat=wordstat,
        crawl=CrawlSettings(**data.crawl.model_dump()),
        query_language=data.query_language,
        directory=directory,
        journal=journal,
    )


def read_keys(path: Path) -> tuple[str, str]:
    """Read OpenRouter and Wordstat keys without expanding environment variables."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            values = dotenv_values(stream=stream, interpolate=False)
    except UnicodeError:
        raise ValueError("The .env file must use UTF-8") from None
    router = (values.get("OPENROUTER_API_KEY") or "").strip()
    yandex = (values.get("YANDEX_SEARCH_API_KEY") or "").strip()
    if not router or not yandex:
        raise ValueError("Set OPENROUTER_API_KEY and YANDEX_SEARCH_API_KEY in .env")
    return router, yandex
