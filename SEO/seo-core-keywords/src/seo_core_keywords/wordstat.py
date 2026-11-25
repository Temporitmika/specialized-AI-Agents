"""Fetch Wordstat measurements and count requests over a rolling hour."""

from __future__ import annotations

import sqlite3
import ssl
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Self, TypeVar

import httpx
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
)


class WordstatError(RuntimeError):
    """Expose the failure reason without including response headers or body."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class QuotaExhausted(WordstatError):
    """Signal that no further measurements can be requested in this run."""


def _count(value: object) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    if type(value) is int and value >= 0:
        return value
    raise ValueError("Некорректная частотность")


Count = Annotated[int, BeforeValidator(_count)]
Nonempty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class PhraseInfo(BaseModel):
    """An individual count for a related phrase or association."""

    phrase: Annotated[str, StringConstraints(pattern=r"\S")]
    count: Count | None = None


class TopResult(BaseModel):
    """The seed phrase's measurement and individual counts for its expansions."""

    model_config = ConfigDict(extra="forbid")
    total_count: Count | None = Field(default=None, alias="totalCount")
    results: tuple[PhraseInfo, ...] = ()
    associations: tuple[PhraseInfo, ...] = ()


class Region(BaseModel):
    """A node in the region tree with the code used for statistics requests."""

    id: Nonempty
    label: Nonempty
    children: tuple[Region, ...] = ()


class _RegionTree(BaseModel):
    """Top-level nodes in the region directory."""

    regions: tuple[Region, ...]


ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


def _network_code(error: httpx.TransportError) -> str:
    cause: BaseException | None = error
    while cause:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "certificate"
        cause = cause.__cause__ or cause.__context__
    return "timeout" if isinstance(error, httpx.TimeoutException) else "network"


class Wordstat:
    """Track usage across runs sharing a quota database for one Yandex folder.

    Reserve part of the budget for retries. Each GetTop attempt uses one slot
    in the rolling hourly window. Region lookups are counted separately.
    """

    def __init__(
        self,
        api_key: str,
        folder_id: str,
        quota_path: Path,
        *,
        hourly_limit: int = 300,
        run_limit: int = 300,
        retry_reserve: int = 0,
        retries: int = 0,
        rps: float = 30,
        timeout: float = 90,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not folder_id.strip() or len(folder_id) > 50 or not api_key.strip():
            raise ValueError("A Yandex folder ID and Wordstat API key are required")
        if not 0 <= retry_reserve < min(hourly_limit, run_limit):
            raise ValueError("The retry reserve must allow at least one measurement")
        if retries < 0 or not rps > 0 or not timeout > 0:
            raise ValueError("Invalid Wordstat limits")

        self.folder_id = folder_id
        self.hourly_limit = hourly_limit
        self.run_limit = run_limit
        self.reserve_left = retry_reserve
        self.retries = retries
        self.used = 0
        self.region_attempts = 0
        self._interval = 1 / rps
        self._stop_code: str | None = None
        self._quota = sqlite3.connect(quota_path)
        self._quota.execute(
            "CREATE TABLE IF NOT EXISTS get_top (folder TEXT NOT NULL, sent_at REAL NOT NULL)"
        )
        self._http = httpx.Client(
            base_url="https://searchapi.api.cloud.yandex.net/v2/wordstat/",
            headers={"Authorization": f"Api-Key {api_key}"},
            transport=transport
            or httpx.HTTPTransport(
                verify=ssl.create_default_context(), retries=0, trust_env=False
            ),
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the HTTP client and quota database connection."""
        self._http.close()
        self._quota.close()

    def _charge_get_top(self, retry: bool) -> None:
        reserve = 0 if retry else self.reserve_left
        while True:
            with self._quota:
                # Concurrent runs must not both claim the last quota slot.
                self._quota.execute("BEGIN IMMEDIATE")
                now = time.time()
                self._quota.execute(
                    "DELETE FROM get_top WHERE sent_at <= ?", (now - 3600,)
                )
                spent, last = self._quota.execute(
                    "SELECT COUNT(*), MAX(sent_at) FROM get_top WHERE folder = ?",
                    (self.folder_id,),
                ).fetchone()
                if (
                    spent + reserve >= self.hourly_limit
                    or self.used + reserve >= self.run_limit
                ):
                    self._stop_code = "quota_local"
                    raise QuotaExhausted(self._stop_code)
                wait = last + self._interval - now if last is not None else 0
                if wait <= 0:
                    self._quota.execute(
                        "INSERT INTO get_top VALUES (?, ?)", (self.folder_id, now)
                    )
            if wait <= 0:
                break
            time.sleep(wait)
        self.used += 1
        if retry:
            self.reserve_left -= 1

    def _post(
        self, method: str, body: dict, schema: type[ResponseModel]
    ) -> ResponseModel:
        if self._stop_code:
            raise QuotaExhausted(self._stop_code)
        measured = method == "topRequests"
        attempt = 0
        while True:
            if measured:
                self._charge_get_top(retry=attempt > 0)
            else:
                self.region_attempts += 1
            try:
                response = self._http.post(method, json=body)
            except httpx.TransportError as error:
                code = _network_code(error)
            else:
                status = response.status_code
                if status == 200:
                    try:
                        return schema.model_validate_json(response.content)
                    except ValueError:
                        raise WordstatError("invalid_response") from None
                if status == 429:
                    self._stop_code = "quota_remote"
                    raise QuotaExhausted(self._stop_code)
                if status in (401, 403):
                    raise WordstatError("access_denied")
                if status not in (408, 500, 502, 503, 504):
                    raise WordstatError("http_error")
                code = "timeout" if status in (408, 504) else "service_error"

            if (
                code == "certificate"
                or attempt == self.retries
                or (measured and not self.reserve_left)
            ):
                raise WordstatError(code)
            time.sleep(2**attempt)
            attempt += 1

    def regions_tree(self) -> tuple[Region, ...]:
        """Return the region directory, including child regions."""
        tree = self._post("getRegionsTree", {"folderId": self.folder_id}, _RegionTree)
        return tree.regions

    def get_top(
        self, phrase: str, regions: Sequence[int | str], num_phrases: int = 150
    ) -> TopResult:
        """Fetch statistics for the selected regions over the last 30 days."""
        if (
            not phrase.strip()
            or len(phrase) > 400
            or type(num_phrases) is not int
            or not 1 <= num_phrases <= 2000
        ):
            raise ValueError("Некорректная фраза или размер ответа Wordstat")
        if isinstance(regions, (str, bytes)) or not 1 <= len(regions) <= 100:
            raise ValueError("Укажите от одного до ста кодов регионов")
        codes = [str(region) for region in regions]
        if any(not code.isascii() or not code.isdecimal() for code in codes):
            raise ValueError("Код региона должен быть числовым")
        return self._post(
            "topRequests",
            {
                "folderId": self.folder_id,
                "phrase": phrase,
                "regions": codes,
                "numPhrases": num_phrases,
            },
            TopResult,
        )
