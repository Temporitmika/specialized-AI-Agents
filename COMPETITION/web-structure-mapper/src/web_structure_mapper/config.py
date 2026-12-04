"""Read project settings and the key for accessing OpenRouter."""

from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    ValidationError,
)

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Language = Literal["en", "ru"]


class _Settings(BaseModel):
    """Reject unknown fields, implicit conversions, and infinite numbers."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class CrawlSettings(_Settings):
    """Limit pages read and requests separately for each site."""

    max_pages_per_site: int = Field(default=100, gt=0)
    max_requests_per_site: int = Field(default=300, gt=0)
    delay_sec: float = Field(default=1, ge=0)
    timeout_sec: float = Field(default=30, gt=0)


class RoleSettings(_Settings):
    """Specify the role model, its context, input and output limits, and timeout."""

    model: _Text
    context_tokens: int = Field(default=221184, gt=0)
    max_input_tokens: int = Field(default=196608, gt=0)
    max_output_tokens: int = Field(default=24576, gt=0)
    timeout: float = Field(default=270, gt=0)


class ModelSettings(_Settings):
    """Specify models and submission limits for comparisons and reviews per run."""

    author: RoleSettings
    critic: RoleSettings
    author_max_calls: int = Field(default=16, gt=0)
    critic_max_calls: int = Field(default=3, ge=1, le=3)


class _Output(_Settings):
    """Specify the output directory and whether to save model exchanges."""

    directory: _Text = "runs"
    save_model_io: bool = True


class _File(_Settings):
    """Validate the YAML structure before resolving paths and comparing sites."""

    site: _Text
    language: Language = "en"
    competitors: list[_Text] = Field(min_length=1)
    crawl: CrawlSettings = Field(default_factory=CrawlSettings)
    models: ModelSettings
    output: _Output = Field(default_factory=_Output)


class RunConfig(_Settings):
    """Store validated settings, site addresses, and absolute paths."""

    site: str
    language: Language = "en"
    competitors: tuple[str, ...]
    crawl: CrawlSettings
    models: ModelSettings
    directory: Path
    resources: Path
    save_model_io: bool


def _site_host(address: str, field: str, language: Language) -> str:
    try:
        parts = urlsplit(address)
        url = HttpUrl(address)
        host = (url.host or "").rstrip(".").removeprefix("www.")
        if (
            not parts.hostname
            or parts.username is not None
            or parts.netloc.endswith(":")
            or parts.port == 0
            or not host
            or any(c.isspace() or ord(c) < 32 or c in "\\\x7f" for c in address)
        ):
            raise ValueError
    except ValueError:
        detail = ("укажите HTTP(S)-адрес сайта без данных для входа" if language == "ru"
                  else "enter an HTTP(S) site URL without credentials")
        raise ValueError(f"{field} — {detail}") from None
    return host


def load_config(path: Path) -> RunConfig:
    """Read YAML and resolve the output path relative to the selected file directory."""
    path = Path(path).expanduser().absolute()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"Cannot read YAML / Не удалось прочитать YAML — {error}") from None
    except (yaml.YAMLError, UnicodeError):
        raise ValueError("Expected valid UTF-8 YAML / Требуется корректный YAML в UTF-8") from None
    if not isinstance(raw, dict):
        raise ValueError("Expected a YAML mapping / Укажите настройки в виде словаря YAML")
    language = raw.get("language", "en")
    if language not in ("en", "ru"):
        raise ValueError("language — choose en or ru / укажите en или ru")
    try:
        data = _File.model_validate(raw)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, issue["loc"])) or "YAML"
        if language == "en":
            raise ValueError(f"Invalid setting {field}: {issue['msg']}") from None
        descriptions = {
            "missing": "обязательное поле", "extra_forbidden": "неизвестное поле",
            "int_type": "требуется целое число", "float_type": "требуется число",
            "finite_number": "требуется конечное число", "bool_type": "укажите true или false",
            "string_type": "требуется строка", "string_too_short": "строка пуста",
            "list_type": "требуется список", "too_short": "список пуст",
            "model_type": "требуется словарь настроек",
            "greater_than": "значение должно быть больше {gt}",
            "greater_than_equal": "значение должно быть не меньше {ge}",
            "less_than_equal": "значение должно быть не больше {le}",
        }
        detail = descriptions.get(issue["type"], "недопустимое значение").format(**issue.get("ctx", {}))
        raise ValueError(f"Неверная настройка {field}: {detail}") from None

    own_host = _site_host(data.site, "site", language)
    competitors: dict[str, str] = {}
    for index, address in enumerate(data.competitors):
        field = f"competitors.{index}"
        host = _site_host(address, field, language)
        if host == own_host:
            detail = ("собственный сайт указан среди конкурентов" if language == "ru"
                      else "the competitor list contains your own site")
            raise ValueError(f"{field} — {detail}")
        competitors.setdefault(host, address)

    for name, role in (("author", data.models.author), ("critic", data.models.critic)):
        if role.max_input_tokens + role.max_output_tokens > role.context_tokens:
            detail = ("в контексте нет места для входа и ответа" if language == "ru"
                      else "input and output limits exceed the context size")
            raise ValueError(f"models.{name}.context_tokens — {detail}")

    directory = (path.parent / data.output.directory).resolve()
    if directory in (path.resolve(), path.with_name(".env").resolve()) or (
        directory.exists() and not directory.is_dir()
    ):
        detail = "укажите путь к каталогу результатов" if language == "ru" else "enter a path to an output directory"
        raise ValueError(f"output.directory — {detail}")
    return RunConfig(
        language=data.language,
        site=data.site,
        competitors=tuple(competitors.values()),
        crawl=data.crawl,
        models=data.models,
        directory=directory,
        resources=Path(__file__).resolve().parents[2],
        save_model_io=data.output.save_model_io,
    )


def read_keys(path: Path, language: Language = "en") -> str:
    """Read the key only from the selected file, without interpolating environment variables."""
    try:
        with Path(path).open(encoding="utf-8") as stream:
            values = dotenv_values(stream=stream, interpolate=False)
    except (OSError, UnicodeError) as error:
        detail = "не удалось прочитать" if language == "ru" else "could not read"
        raise ValueError(f"OPENROUTER_API_KEY — {detail} {path}: {error}") from None
    key = (values.get("OPENROUTER_API_KEY") or "").strip()
    if not key:
        message = f"Укажите OPENROUTER_API_KEY в {path}" if language == "ru" else f"Set OPENROUTER_API_KEY in {path}"
        raise ValueError(message)
    return key
