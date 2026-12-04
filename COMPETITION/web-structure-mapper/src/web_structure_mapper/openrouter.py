"""Call OpenRouter through Pydantic AI, accounting for every permitted submission."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic
from typing import Generic, TypeVar, cast

import httpx2
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, PromptedOutput
from pydantic_ai.exceptions import UnexpectedModelBehavior, UserError
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits

from .config import RoleSettings
from .model_schemas import Advice, CompareAnswer, ReviseAnswer, RowDraft
from .run_files import Role, RunFiles

_RETRYABLE = {"network", "timeout", "service_error", "rate_limit", "invalid_output"}
_CORRECTION = {
    "en": "Correct the response format. Return the result according to the schema using only the supplied data.",
    "ru": "Исправь формат ответа. Верни результат по схеме и используй только переданные данные.",
}
_SCHEMA_INSTRUCTION = {
    "en": "Return the response as JSON according to the schema.",
    "ru": "Верни ответ в формате JSON по схеме.",
}
_Output = TypeVar("_Output", bound=BaseModel | str)
_JSON_SPACE = re.compile(r"[ \t\r\n]*")


class ModelError(Exception):
    """Store a safe error code and attempt number if the submission was permitted."""

    def __init__(self, code: str, call_id: int | None = None):
        self.code = code
        self.call_id = call_id
        super().__init__(code)


@dataclass(frozen=True)
class ModelResult(Generic[_Output]):
    """Associate the result with the submission and original row numbers of a truncated response."""

    output: _Output
    call_id: int
    truncated: bool = False
    row_numbers: tuple[int, ...] | None = None


def _reject_json_constant(value: str) -> None:
    raise ValueError(value)


def _compare_records(content: str) -> Iterator[tuple[str, int, object]]:
    """Read complete top-level array elements before a JSON truncation."""
    def skip_space(offset: int) -> int:
        return _JSON_SPACE.match(content, offset).end()

    decode = json.JSONDecoder(parse_constant=_reject_json_constant).raw_decode
    offset = skip_space(0)
    if content[offset:offset + 1] != "{":
        return
    offset = skip_space(offset + 1)
    seen: set[str] = set()
    try:
        while content[offset:offset + 1] == '"':
            key, end = decode(content, offset)
            offset = skip_space(end)
            if key in seen or content[offset:offset + 1] != ":":
                return
            seen.add(key)
            offset = skip_space(offset + 1)
            if key in ("rows", "recommendations") and content[offset:offset + 1] == "[":
                offset = skip_space(offset + 1)
                number = 0
                if content[offset:offset + 1] != "]":
                    while True:
                        value, end = decode(content, offset)
                        offset = skip_space(end)
                        delimiter = content[offset:offset + 1]
                        if delimiter not in ("", ",", "]"):
                            return
                        number += 1
                        yield key, number, value
                        if delimiter != ",":
                            break
                        offset = skip_space(offset + 1)
                if content[offset:offset + 1] != "]":
                    return
                offset = skip_space(offset + 1)
            else:
                _, end = decode(content, offset)
                offset = skip_space(end)
            if content[offset:offset + 1] != ",":
                return
            offset = skip_space(offset + 1)
    except (ValueError, RecursionError):
        return


def _partial_compare(
    content: str, call_id: int, previous_numbers: set[int],
) -> ModelResult[CompareAnswer] | None:
    rows = []
    row_numbers = []
    recommendations = []
    for key, number, value in _compare_records(content):
        try:
            if key == "rows":
                rows.append(RowDraft.model_validate(value, strict=True))
                row_numbers.append(number)
            else:
                recommendations.append(Advice.model_validate(value, strict=True))
        except ValidationError:
            continue
    if not rows and not any(advice.row_number in previous_numbers for advice in recommendations):
        return None
    return ModelResult(
        CompareAnswer(rows=rows, recommendations=recommendations),
        call_id,
        truncated=True,
        row_numbers=tuple(row_numbers),
    )


def _input_size(value: object) -> int:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    units = len(text) + len(re.findall(r"[^\w\s]", text))
    for match in re.finditer(r"[^\x00-\x7f\u0400-\u052f]+", text):
        chunk = match.group()
        units += 2 * (len(chunk.encode("utf-8")) - len(chunk))
    return (units + 2) // 3


def _failure_code(error: BaseException) -> str:
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__
    for item in reversed(chain):
        if isinstance(item, ModelError):
            return item.code
        if isinstance(item, (TimeoutError, APITimeoutError, httpx2.TimeoutException)):
            return "timeout"
        if isinstance(item, (ValidationError, UnexpectedModelBehavior)):
            return "invalid_output"
        if isinstance(item, UserError):
            return "unsupported_configuration"
    if any(isinstance(item, (APIConnectionError, httpx2.TransportError)) for item in chain):
        return "network"
    return "client_error"


def _status(status: int) -> str:
    return {
        400: "invalid_request",
        401: "authentication",
        402: "insufficient_credits",
        403: "forbidden",
        404: "model_unavailable",
        408: "timeout",
        422: "invalid_request",
        429: "rate_limit",
    }.get(status, "service_error" if status >= 500 else "http_error")


def _usage(payload: dict) -> dict:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return {}
    record = {}
    for source, target in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
        value = usage.get(source)
        if type(value) is int and value >= 0:
            record[target] = value
    cost = usage.get("cost")
    if (type(cost) is int or (type(cost) is float and math.isfinite(cost))) and cost >= 0:
        record["cost_usd"] = cost
    return record


class _JournalTransport(httpx2.AsyncBaseTransport):
    """Check actual input and save permitted requests and raw responses."""

    def __init__(
        self,
        inner: httpx2.AsyncBaseTransport,
        *,
        run: RunFiles,
        role: Role,
        settings: RoleSettings,
        api_key: str,
        details: dict,
    ):
        self.inner = inner
        self.run = run
        self.role = role
        self.settings = settings
        self.api_key = api_key
        self.details = details
        self.call_id: int | None = None
        self.started = 0.0
        self.usage: dict = {}
        self.truncated_content: str | None = None

    def has_call_budget(self) -> bool:
        """Check the remaining phase budget before submission or retry."""
        return self.run.has_call_budget(
            self.role, self.details.get("competitor"), phase=self.details["phase"],
            round_number=self.details.get("round_number"),
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Record the attempt immediately before handing it to the transport."""
        if self.call_id is not None:
            raise ModelError("unexpected_request")
        if not self.has_call_budget():
            raise ModelError("call_budget")
        body = json.loads(request.content)
        model_input = {
            key: body[key]
            for key in ("messages", "response_format", "tools")
            if key in body
        }
        if self.api_key in json.dumps([self.details, model_input], ensure_ascii=False):
            raise ModelError("invalid_configuration")
        limit = min(
            self.settings.max_input_tokens,
            self.settings.context_tokens - self.settings.max_output_tokens,
        )
        if _input_size(model_input) > limit:
            raise ModelError("context_length")
        try:
            call_id = self.run.start_attempt(self.role, self.details, model_input)
        except OSError:
            raise ModelError("journal_error") from None
        if call_id is None:
            raise ModelError("call_budget")
        self.call_id = call_id
        self.started = monotonic()
        response = await self.inner.handle_async_request(request)
        try:
            await response.aread()
            try:
                self._record_response(response, call_id)
            except OSError:
                raise ModelError("journal_error") from None
            return response
        except BaseException:
            with suppress(Exception):
                await response.aclose()
            raise

    def _record_response(self, response: httpx2.Response, call_id: int) -> None:
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        self.usage = _usage(payload)
        choices = payload.get("choices")
        choice = (
            choices[0]
            if isinstance(choices, list) and choices and isinstance(choices[0], dict)
            else {}
        )
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if content is not None:
            encoded = json.dumps(content, ensure_ascii=False)
            if self.api_key in encoded:
                safe = encoded.replace(self.api_key, "[скрыто]")
                self.run.save_response(call_id, json.loads(safe))
                raise ModelError("invalid_output")
            self.run.save_response(call_id, content)
        error = payload.get("error") or choice.get("error")
        if not response.is_success or error:
            code = response.status_code
            if response.is_success:
                code = error.get("code") if isinstance(error, dict) else None
            raise ModelError(_status(code) if type(code) is int else "service_error")
        if not choice:
            raise ModelError("invalid_output")
        finish = choice.get("finish_reason")
        if finish == "length" and isinstance(content, str):
            self.truncated_content = content
        if finish != "stop":
            raise ModelError(
                {
                    "length": "length",
                    "content_filter": "content_filter",
                    "error": "service_error",
                    "tool_calls": "invalid_output",
                }.get(finish, "incomplete")
            )

    def finish(self, error_code: str | None = None) -> int | None:
        """Record the check result and return the last submission number."""
        call_id, self.call_id = self.call_id, None
        if call_id is not None:
            self.run.finish_attempt(
                call_id, duration=monotonic() - self.started, error_code=error_code, usage=self.usage
            )
            self.usage = {}
        return call_id

    async def aclose(self) -> None:
        """Close the underlying transport."""
        await self.inner.aclose()


async def call_model(
    *,
    run: RunFiles,
    role: Role,
    phase: str,
    api_key: str,
    instructions: str,
    data: dict,
    output_type: type[_Output],
    reason: str,
    site: str | None = None,
    recommendations: tuple[tuple[int, int], ...] = (),
    retries: int = 0,
    transport: httpx2.AsyncBaseTransport | None = None,
    validate_output: Callable[[_Output], None] | None = None,
    competitors: tuple[str, ...] | None = None,
    pair: str | None = None,
    round_number: int | None = None,
) -> ModelResult[_Output]:
    """Return the response and submission number with site, recommendation version, or round context.

    Retries consume the phase budget. Revision permits one submission per round.
    If a comparison is truncated, return complete records when a row or a recommendation for a previously submitted row exists.
    An injected transport is closed along with the client.
    For comparison and revision, the competitor list restricts the field in the model schema."""
    round_context = phase in ("review", "revise") and round_number is not None
    if (
        not api_key.strip()
        or retries < 0
        or role not in ("author", "critic")
        or not phase.strip()
        or not reason.strip()
        or (pair is not None and not pair.strip())
        or (not (site and site.strip()) and not recommendations and not round_context)
        or (round_number is not None and (type(round_number) is not int or not 1 <= round_number <= 3))
        or any(number < 1 or version < 1 for number, version in recommendations)
    ):
        raise ModelError("invalid_configuration")
    try:
        prompt = json.dumps(data | {"language": run.config.language}, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError):
        raise ModelError("invalid_configuration") from None
    previous_numbers = set()
    previous_rows = data.get("previous_rows")
    if output_type is CompareAnswer and isinstance(previous_rows, (list, tuple)):
        previous_numbers = {
            number for row in previous_rows
            if isinstance(row, dict) and type(number := row.get("number")) is int
        }
    output = str if output_type is str else PromptedOutput(output_type)
    if competitors is not None:
        advice_output = {"compare": CompareAnswer, "revise": ReviseAnswer}.get(phase)
        if not competitors or advice_output is None or output_type is not advice_output:
            raise ModelError("invalid_configuration")
        schema = advice_output.model_json_schema()
        schema["$defs"]["Advice"]["properties"]["competitor"]["enum"] = list(dict.fromkeys(competitors))
        instructions = (
            f"{instructions}\n\n{_SCHEMA_INSTRUCTION[run.config.language]}\n"
            + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        )
        # Strict enum validation here would discard valid rows along with an invalid recommendation.
        output = PromptedOutput(output_type, template=False)
    settings = run.config.models.author if role == "author" else run.config.models.critic
    details = {
        "phase": phase,
        "model": settings.model,
        "site": site,
        "recommendations": [
            {"number": number, "version": version} for number, version in recommendations
        ],
        "reason": reason,
    }
    if pair is not None:
        details["competitor"] = pair
    if role == "author" and phase == "revise":
        retries = 0
    if round_number is not None:
        details["round_number"] = round_number
    inner = transport if transport is not None else httpx2.AsyncHTTPTransport(retries=0, trust_env=False)
    journal = _JournalTransport(
        inner, run=run, role=role, settings=settings, api_key=api_key, details=details
    )
    async with httpx2.AsyncClient(
        transport=journal, timeout=settings.timeout, follow_redirects=False, trust_env=False
    ) as http:
        sdk = AsyncOpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            http_client=http,
            max_retries=0,
        )
        try:
            model = OpenRouterModel(
                settings.model,
                provider=OpenRouterProvider(openai_client=sdk),
                profile={"supports_json_object_output": False},
            )
            agent = Agent(
                model,
                instructions=instructions,
                output_type=output,
                retries=0,
                model_settings={
                    "max_tokens": settings.max_output_tokens,
                    "openrouter_provider": {"require_parameters": True, "allow_fallbacks": False},
                },
            )
        except UserError:
            raise ModelError("unsupported_configuration") from None
        correction = None
        last_failure: ModelError | None = None
        for number in range(retries + 1):
            try:
                async with asyncio.timeout(settings.timeout):
                    result = await agent.run(
                        prompt, instructions=correction, usage_limits=UsageLimits(request_limit=1)
                    )
                if isinstance(result.output, str) and not result.output.strip():
                    raise ModelError("invalid_output")
                if validate_output is not None:
                    validate_output(result.output)
            # Even an unexpected client failure requires closing the record of an attempt that actually started.
            except Exception as error:  # noqa: BLE001
                code = _failure_code(error)
                call_id = journal.finish(code)
                if (
                    code == "length"
                    and output_type is CompareAnswer
                    and call_id is not None
                    and journal.truncated_content is not None
                ):
                    partial = _partial_compare(journal.truncated_content, call_id, previous_numbers)
                    if partial is not None:
                        return cast("ModelResult[_Output]", partial)
                if code == "call_budget" and last_failure is not None:
                    raise last_failure from None
                failure = ModelError(code, call_id)
                if number == retries or code not in _RETRYABLE or not journal.has_call_budget():
                    raise failure from None
                if call_id is not None:
                    last_failure = failure
                journal.details = details | {"reason": f"retry:{code}"}
                if code == "invalid_output":
                    correction = _CORRECTION[run.config.language]
                else:
                    await asyncio.sleep(min(2**number, 15))
            else:
                call_id = journal.finish()
                assert call_id is not None
                return ModelResult(result.output, call_id)
    raise AssertionError("unreachable")
