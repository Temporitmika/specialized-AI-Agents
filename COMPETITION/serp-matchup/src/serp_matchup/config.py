"""Load the configuration and API keys for one site."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .core import host_of, http_url

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_Count = Annotated[int, Field(strict=True, ge=0)]
_PositiveCount = Annotated[int, Field(strict=True, ge=1)]
_Seconds = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
_Permission = Annotated[bool, Field(strict=True)]


class _Settings(BaseModel):
    """Reject unknown settings and omit input values from validation errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class _Search(_Settings):
    """Set search parameters and per-request limits."""

    region: str
    folder_id: _Name
    depth: Annotated[int, Field(strict=True, ge=1, le=250)] = 20
    rps: _Seconds = 1
    timeout: _Seconds = 30
    retries: _Count = 2

    @field_validator("region", mode="before")
    @classmethod
    def _region_code(cls, value: object) -> str:
        code = str(value)
        if not code.isascii() or not code.isdecimal():
            raise ValueError("The search region must be a numeric code")
        return code


class _Crawl(_Settings):
    """Configure how the pages selected for comparison are fetched."""

    delay_sec: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] = 1
    timeout: _Seconds = 15
    respect_robots: _Permission = True
    user_agent: _Name = "SERP-Matchup"

    @field_validator("user_agent")
    @classmethod
    def _header_value(cls, value: str) -> str:
        if not value.isascii() or not value.isprintable():
            raise ValueError("Invalid User-Agent header")
        return value


class _Clusters(_Settings):
    """Limit the number of head queries per run."""

    max_per_run: _PositiveCount = 10


class _Role(_Settings):
    """Select a model and its structured output mode."""

    model: _Name
    structured_output: _Permission = False


class _Models(_Settings):
    """Set model roles and per-call limits shared by both roles."""

    author: _Role
    critic: _Role
    model_retries: _Count = 1
    timeout: _Seconds = 180
    max_output_tokens: _PositiveCount = 24576


class _Review(_Settings):
    """Limit the number of critic reviews per report."""

    max_iterations: _PositiveCount = 2


class _Output(_Settings):
    """Set separate destinations for run artifacts and the journal."""

    directory: Path = Path("runs")
    journal: Path = Path("runs.jsonl")


class Config(_Settings):
    """Specify the keyword list, request settings and output paths."""

    site: _Name
    language: Literal["en", "ru"] = "en"
    core: Path
    competitors: tuple[str, ...] = ()
    clusters: _Clusters = Field(default_factory=_Clusters)
    serp: _Search
    crawl: _Crawl = Field(default_factory=_Crawl)
    run_timeout: _Seconds = 900
    models: _Models
    review: _Review = Field(default_factory=_Review)
    output: _Output = Field(default_factory=_Output)

    @field_validator("site")
    @classmethod
    def _site_url(cls, value: str) -> str:
        if not http_url(value):
            raise ValueError("Enter an HTTP(S) URL for the site")
        parts = urlsplit(value)
        if parts.path not in {"", "/"} or "?" in value or "#" in value:
            raise ValueError("Enter the site root URL")
        return value.rstrip("/")

    @field_validator("competitors")
    @classmethod
    def _competitor_hosts(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        hosts = []
        for value in values:
            clean = value.strip()
            url = clean if "://" in clean else f"https://{clean}"
            if (
                not http_url(url)
                or urlsplit(url).path not in {"", "/"}
                or any(char in url for char in "?#")
            ):
                raise ValueError("Specify competitor domains")
            hosts.append(host_of(url))
        return tuple(dict.fromkeys(hosts))

    @classmethod
    def read(cls, path: Path) -> Self:
        """Resolve paths relative to the configuration and check for collisions."""
        path = path.absolute()
        config = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if host_of(config.site) in config.competitors:
            raise ValueError("The site domain also appears in the competitor list")
        core, directory, journal = (
            (path.parent / item).resolve()
            for item in (config.core, config.output.directory, config.output.journal)
        )
        paths = [
            path.resolve(),
            (path.parent / ".env").resolve(),
            core,
            directory,
            journal,
        ]
        if len(set(paths)) != len(paths):
            raise ValueError("The configured paths must be distinct")
        identities = set()
        for item in paths:
            try:
                info = item.stat()
            except FileNotFoundError:
                continue
            identity = (info.st_dev, info.st_ino)
            if identity in identities:
                raise ValueError("The configured paths refer to the same file")
            identities.add(identity)
        output = config.output.model_copy(
            update={"directory": directory, "journal": journal}
        )
        return config.model_copy(update={"core": core, "output": output})


def read_keys(path: Path) -> tuple[str, str]:
    """Read the Yandex and OpenRouter keys from the file beside the configuration."""
    with path.open(encoding="utf-8") as stream:
        values = dotenv_values(stream=stream, interpolate=False)
    keys = tuple(
        (values.get(name) or "").strip()
        for name in ("YANDEX_SEARCH_API_KEY", "OPENROUTER_API_KEY")
    )
    if any(
        not key
        or not key.isascii()
        or not key.isprintable()
        or any(c.isspace() for c in key)
        for key in keys
    ):
        raise ValueError("Check the Yandex and OpenRouter keys in .env")
    return keys[0], keys[1]
