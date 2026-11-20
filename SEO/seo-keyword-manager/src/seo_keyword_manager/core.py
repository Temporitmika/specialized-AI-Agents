"""Read the site profile and annotated keyword core, preserving the original fields."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date as Date
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)


def phrase_key(phrase: str) -> str:
    """Build a comparison key that ignores case and differences in whitespace."""
    return " ".join(phrase.lower().split())


def region_codes(regions: Sequence[int | str]) -> tuple[str, ...]:
    """Validate numeric region codes and return them as strings in their original order."""
    if (
        not isinstance(regions, Sequence)
        or isinstance(regions, (str, bytes))
        or not regions
    ):
        raise ValueError("Укажите непустую последовательность кодов регионов")
    codes = tuple(str(region) for region in regions)
    if any(not code.isascii() or not code.isdecimal() for code in codes):
        raise ValueError("Код региона должен быть числовым")
    return codes


def _nonblank(text: str) -> str:
    if not text.strip():
        raise ValueError("Текст не должен быть пустым")
    return text


_Nonblank = Annotated[str, AfterValidator(_nonblank)]
_Count = Annotated[int, Field(ge=0)]
_Status = Literal["active", "watch", "excluded"]


class Measurement(BaseModel):
    """Record the measurement and its date, including any known measurement conditions."""

    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    value: _Count | None
    date: Date
    regions: tuple[str, ...] | None = None
    method: _Nonblank | None = None

    @field_validator("regions", mode="before")
    @classmethod
    def _validate_regions(
        cls, value: Sequence[int | str] | None
    ) -> tuple[str, ...] | None:
        return None if value is None else region_codes(value)


class CoreEntry(BaseModel):
    """Preserve the original query text and accept additional user-defined fields."""

    model_config = ConfigDict(strict=True, frozen=True, extra="allow")

    query: _Nonblank
    cluster_id: _Nonblank | None = None
    cluster_name: _Nonblank | None = None
    status: _Status
    source: _Nonblank
    found_via: _Nonblank | None = None
    measurement: Measurement | None = None
    frequency_baseline: Measurement | None = None
    zero_streak: _Count = 0
    null_streak: _Count = 0
    target_page: str | None = None
    added_at: Date | None = None
    excluded_at: Date | None = None

    @model_validator(mode="after")
    def _validate_entry(self) -> Self:
        if (self.cluster_id is None) != (self.cluster_name is None) or (
            self.status != "excluded" and self.cluster_id is None
        ):
            raise ValueError("Для кластера нужны cluster_id и cluster_name")
        if self.source == "expand" and self.found_via is None:
            raise ValueError("Для расширения нужна исходная фраза в found_via")
        if self.status == "watch":
            if self.frequency_baseline is None or self.frequency_baseline.value is None:
                raise ValueError("Для наблюдения нужна числовая база замера")
        elif self.frequency_baseline is not None:
            raise ValueError("База замера допустима только для наблюдения")
        return self


@dataclass(frozen=True)
class CoreSnapshot:
    """Keep the validated profile and the original entries in file order."""

    profile: str
    entries: tuple[CoreEntry, ...]

    def __post_init__(self) -> None:
        if not self.profile.strip():
            raise ValueError("Профиль сайта пуст")
        phrases: dict[str, int] = {}
        clusters: dict[str, tuple[str, int]] = {}
        for position, entry in enumerate(self.entries, start=1):
            key = phrase_key(entry.query)
            if key in phrases:
                raise ValueError(
                    f"Совпадающие фразы в позициях {phrases[key]} и {position}"
                )
            phrases[key] = position
            if entry.cluster_id is None or entry.cluster_name is None:
                continue
            name, first_position = clusters.setdefault(
                entry.cluster_id, (entry.cluster_name, position)
            )
            if name != entry.cluster_name:
                raise ValueError(
                    f"Разные названия кластера {entry.cluster_id!r} в позициях "
                    f"{first_position} и {position}"
                )
        if all(entry.status == "excluded" for entry in self.entries):
            raise ValueError("В ядре нужна хотя бы одна рабочая фраза")


_CORE = TypeAdapter(tuple[CoreEntry, ...])


def read_inputs(profile_path: Path, core_path: Path) -> CoreSnapshot:
    """Read and validate the UTF-8 profile and JSON array before calling either service."""
    return parse_inputs(
        profile_path.read_text(encoding="utf-8"), core_path.read_bytes()
    )


def parse_inputs(profile: str, core: bytes) -> CoreSnapshot:
    """Validate the profile and the same core bytes used to check for file changes."""
    return CoreSnapshot(profile, _CORE.validate_json(core))
