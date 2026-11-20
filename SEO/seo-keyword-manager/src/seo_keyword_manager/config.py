"""Load settings for one site and resolve paths relative to its configuration file."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    model_validator,
)

from .demand import DemandSettings

Language = Literal["en", "ru"]
_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_Count = Annotated[int, Field(strict=True, ge=0)]
_PositiveCount = Annotated[int, Field(strict=True, ge=1)]
_Seconds = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class _Settings(BaseModel):
    """Reject unknown settings and hide input values in validation errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class _Site(_Settings):
    """Identify the site and its two input files."""

    name: _Name
    profile: Path
    core: Path


class _Role(_Settings):
    """Select a model and its structured output mode."""

    model: _Name
    structured_output: Annotated[bool, Field(strict=True)] = False


class _Models(_Settings):
    """Configure both model roles and their shared request limits."""

    author: _Role
    critic: _Role
    model_retries: _Count = 2
    timeout: _Seconds = 30
    max_output_tokens: _PositiveCount = 2048


class _Wordstat(_Settings):
    """Configure the Yandex Cloud folder, regions, and local Wordstat quota tracking."""

    folder_id: Annotated[_Name, StringConstraints(max_length=50)]
    regions: list[StrictInt | str]
    quota_path: Path = Path("wordstat-quota.sqlite3")
    hourly_limit: _PositiveCount = 100
    run_limit: _PositiveCount = 100
    retry_reserve: _Count = 5
    retries: _Count = 1
    rps: _Seconds = 10
    timeout: _Seconds = 30

    @model_validator(mode="after")
    def _quota_reserve(self) -> Self:
        if self.retry_reserve >= min(self.hourly_limit, self.run_limit):
            raise ValueError("Резерв должен оставлять место хотя бы для одного замера")
        return self


class _Selection(_Settings):
    """Limit new hypotheses, recent exclusions, and the number of reviews."""

    hypothesis_limit: _Count = 10
    recent_excluded_limit: _Count = 20
    review_limit: _PositiveCount = 2


class _Output(_Settings):
    """Specify the run directory and the separate summary journal."""

    directory: Path = Path("runs")
    journal: Path = Path("runs.jsonl")


class Config(_Settings):
    """Store the site's configuration and validated run limits."""

    site: _Site
    language: Language = "en"
    query_language: Language
    models: _Models
    wordstat: _Wordstat
    demand: dict = Field(default_factory=dict)
    selection: _Selection = Field(default_factory=_Selection)
    output: _Output = Field(default_factory=_Output)

    def demand_settings(self) -> DemandSettings:
        """Use the regions from the Wordstat configuration for demand measurements."""
        if "regions" in self.demand:
            raise ValueError("Регионы задаются в wordstat.regions")
        return DemandSettings.model_validate(
            {**self.demand, "regions": self.wordstat.regions}
        )

    @classmethod
    def read(cls, path: Path) -> Config:
        """Load YAML, validate settings, and check for conflicting file paths."""
        config = cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        config.demand_settings()

        def absolute(file: Path) -> Path:
            return (path.parent / file).resolve()

        core = absolute(config.site.core)
        profile = absolute(config.site.profile)
        quota = absolute(config.wordstat.quota_path)
        output = absolute(config.output.directory)
        journal = absolute(config.output.journal)
        lock = core.with_name(f".{core.name}.lock")
        paths = {path, (path.parent / ".env").resolve()}
        for file in (core, profile, quota, output, journal, lock):
            if file in paths or file.is_symlink():
                raise ValueError("Рабочие пути должны быть разными")
            paths.add(file)

        # A hard link can bypass path comparisons and allow an input file to be overwritten.
        inodes = set()
        for file in paths:
            try:
                info = file.stat()
            except FileNotFoundError:
                continue
            identity = (info.st_dev, info.st_ino)
            if identity in inodes:
                raise ValueError("Рабочие пути ссылаются на один файл")
            inodes.add(identity)

        return config.model_copy(
            update={
                "site": config.site.model_copy(
                    update={"profile": profile, "core": core}
                ),
                "wordstat": config.wordstat.model_copy(update={"quota_path": quota}),
                "output": config.output.model_copy(
                    update={"directory": output, "journal": journal}
                ),
            }
        )


def read_keys(path: Path) -> tuple[str, str]:
    """Read both keys from the specified file without expanding environment variables."""
    with path.open(encoding="utf-8") as stream:
        values = dotenv_values(stream=stream, interpolate=False)
    openrouter = (values.get("OPENROUTER_API_KEY") or "").strip()
    yandex = (values.get("YANDEX_SEARCH_API_KEY") or "").strip()
    if not openrouter or not yandex:
        raise ValueError("Требуются ключи OpenRouter и Wordstat")
    return openrouter, yandex
