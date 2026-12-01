"""Read and validate the selected project settings and keys."""

from pathlib import Path
from typing import Annotated

import yaml
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    field_validator,
)

from .inputs import CoreEntry, normalize_excluded_domains, read_core, read_profile, root_url

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Settings(BaseModel):
    """Reject unknown fields and implicit type conversion."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class SiteSettings(_Settings):
    """Store the root URL and one search region code."""

    url: _Text
    region: str
    region_name: _Text | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not root_url(value):
            raise ValueError("site.url должен быть корневым HTTP(S)-адресом")
        return value.rstrip("/")

    @field_validator("region", mode="before")
    @classmethod
    def _validate_region(cls, value: object) -> str:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError("site.region должен быть одним числовым кодом")
        code = str(value)
        if not code.isascii() or not code.isdecimal():
            raise ValueError("site.region должен быть одним числовым кодом")
        return code


class CrawlSettings(_Settings):
    """Limit crawling of the source site and candidate pages."""

    max_pages: int = Field(default=300, ge=1)
    max_requests: int = Field(default=900, gt=0)
    delay_sec: float = Field(default=0.5, ge=0)
    timeout_sec: float = Field(default=45, gt=0)


class SearchSettings(_Settings):
    """Limit regional search request attempts."""

    folder_id: Annotated[_Text, Field(max_length=50)]
    max_calls: int = Field(default=100, gt=0)
    retries: int = Field(default=2, ge=0)
    rps: float = Field(default=1, gt=0)
    timeout: float = Field(default=30, gt=0)


class RoleSettings(_Settings):
    """Define the model and parameters for an individual role."""

    model: _Text
    context_tokens: int = Field(default=221184, gt=0)
    max_input_tokens: int = Field(default=196608, gt=0)
    max_output_tokens: int = Field(default=24576, gt=0)
    timeout: float = Field(default=270, gt=0)
    model_retries: int = Field(default=2, ge=0)
    structured_output: bool = False


class ModelSettings(_Settings):
    """Define models and separate limits on actual calls."""

    author: RoleSettings
    critic: RoleSettings
    author_max_calls: int = Field(default=36, gt=0)
    critic_max_calls: int = Field(default=3, ge=1, le=3)


class _File(_Settings):
    """Validate YAML content before resolving paths."""

    site: SiteSettings
    top_n: int = Field(default=10, ge=1, le=20)
    profile: _Text | None = None
    core: _Text | None = None
    excluded_domains: list[_Text] = Field(default_factory=list)
    search: SearchSettings
    crawl: CrawlSettings = Field(default_factory=CrawlSettings)
    models: ModelSettings
    directory: _Text = "runs"
    journal: _Text = "runs.jsonl"


class RunConfig(_Settings):
    """Store validated settings, inputs, and absolute paths."""

    site: SiteSettings
    top_n: int
    profile: Path | None
    core: Path | None
    profile_text: str | None
    core_entries: tuple[CoreEntry, ...]
    excluded_domains: tuple[str, ...]
    search: SearchSettings
    crawl: CrawlSettings
    models: ModelSettings
    directory: Path
    journal: Path
    resources: Path

    @property
    def max_candidate_sites(self) -> int:
        """Return the maximum number of distinct candidate sites the run may try to read."""
        return 5 * self.top_n


def load_config(path: Path) -> RunConfig:
    """Validate YAML and inputs, resolving user paths relative to the YAML file."""
    path = Path(path).expanduser().absolute()
    try:
        data = _File.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, UnicodeError):
        raise ValueError("Конфигурация должна быть корректным YAML в UTF-8") from None
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        location = ".".join(map(str, issue["loc"])) or "YAML"
        raise ValueError(f"Неверная настройка {location}: {issue['msg']}") from None

    for role in (data.models.author, data.models.critic):
        if role.max_input_tokens + role.max_output_tokens > role.context_tokens:
            raise ValueError("Сумма лимитов входа и выхода модели превышает контекст")
    profile = (path.parent / data.profile).resolve() if data.profile else None
    core = (path.parent / data.core).resolve() if data.core else None
    directory = (path.parent / data.directory).resolve()
    journal = (path.parent / data.journal).resolve()
    paths = [path, path.with_name(".env"), directory, journal]
    paths.extend(item for item in (profile, core) if item is not None)
    if len({item.resolve() for item in paths}) != len(paths):
        raise ValueError("Пути настроек, входов и результатов должны различаться")
    return RunConfig(
        site=data.site,
        top_n=data.top_n,
        profile=profile,
        core=core,
        profile_text=read_profile(profile) if profile else None,
        core_entries=read_core(core, data.site.url) if core else (),
        excluded_domains=normalize_excluded_domains(data.excluded_domains),
        search=data.search,
        crawl=data.crawl,
        models=data.models,
        directory=directory,
        journal=journal,
        resources=Path(__file__).resolve().parents[2],
    )


def read_keys(path: Path) -> tuple[str, str]:
    """Read OpenRouter and Yandex keys without environment variable substitution."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            values = dotenv_values(stream=stream, interpolate=False)
    except UnicodeError:
        raise ValueError("Файл .env должен использовать UTF-8") from None
    router = (values.get("OPENROUTER_API_KEY") or "").strip()
    yandex = (values.get("YANDEX_SEARCH_API_KEY") or "").strip()
    if not router or not yandex:
        raise ValueError("Укажите OPENROUTER_API_KEY и YANDEX_SEARCH_API_KEY в .env")
    return router, yandex
