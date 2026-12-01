"""Read and validate input materials."""

from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urljoin, urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)


def phrase_key(phrase: str) -> str:
    """Normalize case and whitespace for phrase comparison."""
    return " ".join(phrase.lower().split())


def host_of(value: str) -> str:
    """Get the domain without a trailing dot or www prefix."""
    raw = value.strip()
    if raw and "//" not in raw:
        raw = "//" + raw
    try:
        host = (urlsplit(raw).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host.removeprefix("www.")


def candidate_domain(value: str, known: Collection[str]) -> str:
    """Match a domain variant to a known key without parsing URLs."""
    if value in known:
        return value
    normalized = value.lower().removesuffix(".")
    if normalized in known:
        return normalized
    if normalized.startswith("www.") and normalized[4:] in known:
        return normalized[4:]
    return value


def _url_text_valid(value: str) -> bool:
    return not any(
        char.isspace() or ord(char) < 32 or char in "\\\x7f" for char in value
    )


def http_url(value: str) -> bool:
    """Validate an absolute HTTP(S) URL without credentials."""
    if not _url_text_valid(value):
        return False
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in {"http", "https"}
        and parts.hostname is not None
        and bool(host_of(value))
        and parts.username is None
        and not parts.netloc.endswith(":")
        and port != 0
    )


def _nonblank(text: str) -> str:
    if not text.strip():
        raise ValueError("Текст не должен быть пустым")
    return text


_Nonblank = Annotated[str, AfterValidator(_nonblank)]
_Status = Literal["active", "watch", "excluded"]


class CoreEntry(BaseModel):
    """Store the original phrase and its target page."""

    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    query: _Nonblank
    cluster_id: _Nonblank | None = None
    cluster_name: _Nonblank | None = None
    status: _Status
    source: _Nonblank
    target_page: str | None = None

    @field_validator("target_page")
    @classmethod
    def _validate_target(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        site = (info.context or {}).get("site")
        if site and value.startswith("/") and not value.startswith("//"):
            if not _url_text_valid(value):
                raise ValueError("Укажите допустимый путь от корня сайта")
            value = urljoin(site, value)
        if not http_url(value):
            raise ValueError("Укажите HTTP(S)-адрес сайта или путь от его корня")
        if site and host_of(value) != host_of(site):
            raise ValueError("Адрес указывает на другой домен")
        return value

    @model_validator(mode="after")
    def _validate_entry(self) -> Self:
        if (self.cluster_id is None) != (self.cluster_name is None) or (
            self.status != "excluded" and self.cluster_id is None
        ):
            raise ValueError("Для кластера нужны cluster_id и cluster_name")
        return self


_CORE = TypeAdapter(tuple[CoreEntry, ...])


def _validate_entries(entries: tuple[CoreEntry, ...]) -> None:
    phrases: dict[str, int] = {}
    clusters: dict[str, tuple[str, int]] = {}
    for position, entry in enumerate(entries, start=1):
        key = phrase_key(entry.query)
        if key in phrases:
            raise ValueError(f"Повторяющиеся фразы в записях {phrases[key]} и {position}")
        phrases[key] = position
        if entry.cluster_id is None or entry.cluster_name is None:
            continue
        name, first_position = clusters.setdefault(
            entry.cluster_id, (entry.cluster_name, position)
        )
        if name != entry.cluster_name:
            raise ValueError(
                f"Разные названия кластера {entry.cluster_id!r} в записях "
                f"{first_position} и {position}"
            )


def read_core(path: Path, site: str) -> tuple[CoreEntry, ...]:
    """Read active records in order and report input file errors."""
    if not http_url(site):
        raise ValueError("Укажите абсолютный HTTP(S)-адрес сайта")
    try:
        entries = _CORE.validate_json(path.read_bytes(), context={"site": site})
    except ValidationError as error:
        diagnostics = []
        for issue in error.errors(
            include_url=False, include_context=False, include_input=False
        ):
            location = issue["loc"]
            position = location[0] if location else None
            record = f"Запись {position + 1}" if isinstance(position, int) else "Ядро"
            field = ".".join(map(str, location[1:]))
            message = issue["msg"].removeprefix("Value error, ")
            if field == "target_page" and issue["type"] == "string_type":
                message = "Укажите HTTP(S)-адрес сайта или путь от его корня"
            label = f"{record} ({field})" if field else record
            diagnostics.append(f"{label} — {message}")
        raise ValueError("\n".join(diagnostics)) from None
    _validate_entries(entries)
    return tuple(entry for entry in entries if entry.status == "active")


def root_url(value: str) -> bool:
    """Validate a site root HTTP(S) URL without a query or fragment."""
    return (
        http_url(value)
        and urlsplit(value).path in {"", "/"}
        and "?" not in value
        and "#" not in value
    )


def normalize_excluded_domains(values: Sequence[str]) -> tuple[str, ...]:
    """Validate and normalize exclusions while preserving domain order."""
    hosts = []
    for value in values:
        clean = value.strip()
        url = clean if "://" in clean else f"https://{clean}"
        if not root_url(url):
            raise ValueError("Укажите домены исключений без пути и параметров")
        hosts.append(host_of(url))
    return tuple(dict.fromkeys(hosts))


def read_profile(path: Path) -> str:
    """Read a nonempty UTF-8 profile."""
    profile = path.read_text(encoding="utf-8")
    if not profile.strip():
        raise ValueError("Профиль сайта пуст")
    return profile
