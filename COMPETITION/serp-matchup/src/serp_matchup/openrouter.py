"""Call OpenRouter with a shared retry limit and record usage for each request."""

from __future__ import annotations

import asyncio
import json
import math
import ssl
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal, TypeVar

import httpx2
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, ConfigDict, ValidationError
from pydantic_ai import Agent, NativeOutput, PromptedOutput
from pydantic_ai.exceptions import UnexpectedModelBehavior, UserError
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits

_RETRYABLE = {"network", "timeout", "service_error", "rate_limit", "invalid_output"}
_Output = TypeVar("_Output", bound=BaseModel | str)


class _ModelOutput(BaseModel):
    """Validate model output strictly and reject unexpected fields."""

    model_config = ConfigDict(extra="forbid", strict=True)


class PageVerdict(_ModelOutput):
    """Record the author’s verdict for a page pair and any suggested edit to the site."""

    pair_id: str
    own_url: str
    rival_url: str
    verdict: Literal["mismatch", "thin", "no_material_difference"]
    evidence: str
    action: str | None


class PageAnalysis(_ModelOutput):
    """Collect the author’s verdicts for the supplied page pairs."""

    verdicts: list[PageVerdict]


class CriticNote(_ModelOutput):
    """Identify the report passage and the critic’s requested correction."""

    address: str
    note: str


class Critique(_ModelOutput):
    """Collect the critic’s notes. An empty list indicates acceptance."""

    notes: list[CriticNote]


class ModelError(Exception):
    """Expose the failure code without disclosing the upstream error message."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _http_error(status: int, error: dict) -> str:
    if status in (400, 404, 413, 422):
        message = str(error.get("message", "")).lower()
        code = error.get("code")
        if (
            status == 413
            or code == "context_length_exceeded"
            or any(
                marker in message
                for marker in ("context length", "context window", "context_length")
            )
        ):
            return "context_length"
        if any(
            marker in message
            for marker in (
                "response_format",
                "structured output",
                "support the requested parameters",
            )
        ):
            return "unsupported_configuration"
    return {
        400: "invalid_request",
        401: "authentication",
        402: "insufficient_credits",
        403: "forbidden",
        404: "model_unavailable",
        408: "timeout",
        422: "invalid_request",
        429: "rate_limit",
    }.get(status, "service_error" if 500 <= status < 600 else "http_error")


def _exception_code(error: Exception) -> str:
    # The SDK wraps transport and response-processing errors in APIConnectionError.
    chain = []
    cause: BaseException | None = error
    while cause is not None and cause not in chain:
        chain.append(cause)
        cause = cause.__cause__
    for cause in reversed(chain):
        if isinstance(cause, ModelError):
            return cause.code
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "certificate"
        if isinstance(cause, (TimeoutError, APITimeoutError, httpx2.TimeoutException)):
            return "timeout"
    if any(
        isinstance(cause, (APIConnectionError, httpx2.TransportError))
        for cause in chain
    ):
        return "network"
    if isinstance(error, (ValidationError, UnexpectedModelBehavior)):
        return "invalid_output"
    if isinstance(error, UserError):
        return "unsupported_configuration"
    return "client_error"


def _retry_delay(value: str | None, attempt: int) -> float:
    if value:
        try:
            seconds = float(value)
        except ValueError:
            try:
                seconds = (
                    parsedate_to_datetime(value) - datetime.now(timezone.utc)
                ).total_seconds()
            except (ValueError, TypeError, OverflowError):
                seconds = -1
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    return min(2 ** (attempt - 1), 15)


def _remaining(run_deadline: float | None) -> float:
    if run_deadline is None:
        return math.inf
    seconds = run_deadline - time.monotonic()
    if seconds <= 0:
        raise ModelError("run_timeout")
    return seconds


async def call_model(
    *,
    model: str,
    api_key: str,
    instructions: str,
    data: dict,
    output_type: type[_Output],
    attempts_path: Path,
    phase: str,
    role: str,
    structured_output: bool = False,
    model_retries: int = 2,
    timeout: float = 30,
    run_deadline: float | None = None,
    max_output_tokens: int = 2048,
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    validate_output: Callable[[_Output], None] | None = None,
) -> _Output:
    """Return validated output and account for each request sent.

    The caller supplies the phase data and creates the journal directory.
    Output validation shares the retry limit. Each sent request is recorded
    before the next attempt, including when cancellation interrupts it.
    The monotonic run deadline bounds requests and retry delays.
    """
    if (
        not api_key.strip()
        or not (api_key.isascii() and api_key.isprintable())
        or any(char.isspace() for char in api_key)
        or not model.strip()
        or type(model_retries) is not int
        or model_retries < 0
        or not math.isfinite(timeout)
        or timeout <= 0
        or (run_deadline is not None and not math.isfinite(run_deadline))
        or type(max_output_tokens) is not int
        or max_output_tokens <= 0
    ):
        raise ModelError("invalid_configuration")
    prompt = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if any(api_key in field for field in (model, phase, role, instructions, prompt)):
        raise ModelError("invalid_configuration")
    _remaining(run_deadline)

    async def count_request(request: httpx2.Request) -> None:
        nonlocal sent
        payload = request.content.decode("utf-8")
        if api_key in payload:
            raise ModelError("invalid_configuration")
        sent = True
        current["input_chars"] = len(payload)

    async def capture(response: httpx2.Response) -> None:
        nonlocal retry_after
        current["http_status"] = response.status_code
        retry_after = response.headers.get("retry-after")
        await response.aread()
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        usage = body.get("usage")
        if isinstance(usage, dict):
            for source, dest in (
                ("prompt_tokens", "input_tokens"),
                ("completion_tokens", "output_tokens"),
            ):
                value = usage.get(source)
                if type(value) is int and value >= 0:
                    current[dest] = value
            cost = usage.get("cost")
            if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0:
                current["cost_usd"] = cost
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict):
            choice = {}
        error = body.get("error") or choice.get("error")
        if not response.is_success or error:
            detail = error if isinstance(error, dict) else {}
            status = (
                response.status_code if not response.is_success else detail.get("code")
            )
            code = (
                _http_error(status, detail) if type(status) is int else "service_error"
            )
            raise ModelError(code)
        if not choice:
            raise ModelError("invalid_output")
        finish = choice.get("finish_reason")
        if not isinstance(finish, str):
            raise ModelError("incomplete")
        if finish != "stop":
            raise ModelError(
                {
                    "length": "length",
                    "content_filter": "content_filter",
                    "error": "service_error",
                }.get(finish, "incomplete")
            )

    if transport is None:
        transport = httpx2.AsyncHTTPTransport(
            verify=ssl.create_default_context(), retries=0, trust_env=False
        )
    async with httpx2.AsyncClient(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        event_hooks={"request": [count_request], "response": [capture]},
    ) as http:
        sdk = AsyncOpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            http_client=http,
            max_retries=0,
        )
        llm = OpenRouterModel(
            model,
            provider=OpenRouterProvider(openai_client=sdk),
            profile={
                # Otherwise PromptedOutput may enable the provider’s JSON mode.
                "supports_json_object_output": False,
                "supports_json_schema_output": structured_output,
            },
        )
        if output_type is str:
            output = str
        elif structured_output:
            output = NativeOutput(output_type, strict=True)
        else:
            output = PromptedOutput(output_type)
        agent = Agent(
            llm,
            instructions=instructions,
            output_type=output,
            retries=0,
            model_settings={
                "max_tokens": max_output_tokens,
                "openrouter_provider": {
                    "require_parameters": True,
                    "allow_fallbacks": False,
                },
            },
        )
        retry_instruction = None
        with attempts_path.open("a", encoding="utf-8") as journal:
            for number in range(1, model_retries + 2):
                remaining = _remaining(run_deadline)
                sent = False
                retry_after = None
                current = {
                    "phase": phase,
                    "role": role,
                    "model": model,
                    "input_fields": list(data),
                    "input_chars": None,
                    "attempt": number,
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "outcome": "error",
                    "error_code": None,
                    "input_tokens": None,
                    "output_tokens": None,
                    "cost_usd": None,
                    "http_status": None,
                }
                started = time.monotonic()
                deadline_is_limit = remaining <= timeout
                attempt_limit = asyncio.timeout(min(timeout, remaining))
                try:
                    async with attempt_limit:
                        result = await agent.run(
                            prompt,
                            instructions=retry_instruction,
                            usage_limits=UsageLimits(request_limit=1),
                        )
                    answer = result.output
                    if isinstance(answer, str) and not answer.strip():
                        raise ModelError("invalid_output")
                    serialized = (
                        answer if isinstance(answer, str) else answer.model_dump_json()
                    )
                    if api_key in serialized:
                        raise ModelError("invalid_output")
                    if validate_output is not None:
                        try:
                            validate_output(answer)
                        except ValueError as error:
                            raise ModelError("invalid_output") from error
                    current["outcome"] = "ok"
                    return answer
                except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                    current["error_code"] = "aborted"
                    raise
                except Exception as error:  # noqa: BLE001 - SDK messages may contain secrets.
                    current["error_code"] = (
                        "run_timeout"
                        if deadline_is_limit and attempt_limit.expired()
                        else _exception_code(error)
                    )
                finally:
                    if sent:
                        current["duration_ms"] = round(
                            (time.monotonic() - started) * 1000, 3
                        )
                        journal.write(json.dumps(current, ensure_ascii=False) + "\n")
                        journal.flush()
                code = current["error_code"]
                if not sent or number > model_retries or code not in _RETRYABLE:
                    raise ModelError(code) from None
                if code == "invalid_output":
                    retry_instruction = "Return a complete result satisfying all output requirements for this phase."
                else:
                    remaining = _remaining(run_deadline)
                    try:
                        async with asyncio.timeout(
                            None if run_deadline is None else remaining
                        ):
                            await sleep(_retry_delay(retry_after, number))
                    except TimeoutError:
                        raise ModelError("run_timeout") from None
    raise AssertionError("unreachable")
