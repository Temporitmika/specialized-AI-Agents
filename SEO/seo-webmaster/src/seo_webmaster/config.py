"""Load run settings and credentials from the selected configuration directory."""

from pathlib import Path
from typing import Annotated, Literal

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .openrouter import Models

_Positive = Annotated[int, Field(strict=True, gt=0)]
_Count = Annotated[int, Field(strict=True, ge=0)]
_Seconds = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class _Window(BaseModel):
    """Set independent date ranges for indexing and search query data."""

    indexing_days: _Positive = 28
    queries_days: Annotated[int, Field(strict=True, ge=1, le=14)] = 14


class _Queries(BaseModel):
    """Set the number of top queries and outliers sent to the models."""

    top_by_impressions: _Positive = 100
    outliers: _Count = 25


class _Diagnostics(BaseModel):
    """List diagnostic types to omit from the findings."""

    skip: list[str] = Field(default_factory=list)


class _Webmaster(BaseModel):
    """Limit each request attempt and the number of retries after a transient failure."""

    timeout: _Seconds = 30
    retries: _Count = 2


class _Review(BaseModel):
    """Set the maximum number of reviews, including the first."""

    max_iterations: _Positive = 2


class _Output(BaseModel):
    """Set the run directory and shared journal path."""

    directory: Path = Path("runs")
    journal: Path = Path("runs.jsonl")


class Config(BaseModel):
    """Store collection and model settings for a single site."""

    site: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    models: Models
    language: Literal["en", "ru"] = "en"
    window: _Window = Field(default_factory=_Window)
    queries: _Queries = Field(default_factory=_Queries)
    diagnostics: _Diagnostics = Field(default_factory=_Diagnostics)
    webmaster: _Webmaster = Field(default_factory=_Webmaster)
    run_timeout: _Seconds = 900
    review: _Review = Field(default_factory=_Review)
    output: _Output = Field(default_factory=_Output)


class ConfigError(ValueError):
    """Report invalid settings in the language available from the configuration."""


def load_config(path: Path) -> Config:
    """Read YAML and resolve both output paths relative to the configuration file."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        config = Config.model_validate(raw, extra="forbid")
    except yaml.YAMLError:
        raise ConfigError("Invalid YAML configuration") from None
    except ValidationError as exc:
        fields = [".".join(map(str, item["loc"])) for item in exc.errors()]
        label = (
            "Недопустимые поля конфигурации"
            if isinstance(raw, dict) and raw.get("language") == "ru"
            else "Invalid configuration fields"
        )
        raise ConfigError(f"{label}: {', '.join(fields)}") from None
    config.output.directory = (path.parent / config.output.directory).resolve()
    journal = (path.parent / config.output.journal).resolve()
    for protected in (path, path.with_name(".env"), config.output.directory):
        if journal == protected.resolve() or (
            journal.exists() and protected.exists() and journal.samefile(protected)
        ):
            raise ConfigError(
                "Путь к журналу совпадает с другим путём в настройках"
                if config.language == "ru"
                else "Journal path conflicts with another configured path"
            )
    config.output.journal = journal
    return config


def load_keys(path: Path) -> tuple[str, str]:
    """Read both credentials from the adjacent .env with interpolation disabled."""
    with path.with_name(".env").open(encoding="utf-8") as stream:
        keys = dotenv_values(stream=stream, interpolate=False)
    yandex = (keys.get("YANDEX_WEBMASTER_TOKEN") or "").strip()
    openrouter = (keys.get("OPENROUTER_API_KEY") or "").strip()
    if not yandex or not openrouter:
        raise ValueError("YANDEX_WEBMASTER_TOKEN and OPENROUTER_API_KEY are required")
    return yandex, openrouter
