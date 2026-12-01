"""Call OpenRouter while accounting for every actual submission."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import httpx2
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, NativeOutput, PromptedOutput
from pydantic_ai.exceptions import UnexpectedModelBehavior, UserError
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits

from .config import RoleSettings

_Output = TypeVar("_Output", bound=BaseModel | str)


class ModelError(Exception):
    """Store a safe error code without response content or the key."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _input_size(value: object) -> int:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    units = len(text) + len(re.findall(r"[^\w\s]", text))
    for match in re.finditer(r"[^\x00-\x7f\u0400-\u052f]+", text):
        chunk = match.group()
        units += 2 * (len(chunk.encode("utf-8")) - len(chunk))
    return (units + 2) // 3


def _failure(error: BaseException) -> ModelError:
    chain = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__
    for item in reversed(chain):
        if isinstance(item, ModelError):
            return item
        if isinstance(item, (TimeoutError, APITimeoutError, httpx2.TimeoutException)):
            return ModelError("timeout")
        if isinstance(item, (ValidationError, UnexpectedModelBehavior)):
            return ModelError("invalid_output")
        if isinstance(item, UserError):
            return ModelError("unsupported_configuration")
    if any(
        isinstance(item, (APIConnectionError, httpx2.TransportError)) for item in chain
    ):
        return ModelError("network")
    return ModelError("client_error")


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


class _JournalTransport(httpx2.AsyncBaseTransport):
    """Check limits and record each request outcome before continuing."""

    def __init__(self, inner, *, path, role, phase, settings, on_attempt):
        self.inner = inner
        self.path = path
        self.role = role
        self.phase = phase
        self.settings = settings
        self.on_attempt = on_attempt
        self.pending = None

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        """Check the budget and count one submission regardless of its outcome."""
        body = json.loads(request.content)
        if (
            _input_size(
                [
                    body.get("messages", []),
                    body.get("response_format", {}),
                    body.get("tools", []),
                ]
            )
            > self.settings.max_input_tokens
        ):
            raise ModelError("context_length")
        self.on_attempt()
        record = {
            "role": self.role,
            "phase": self.phase,
            "model": self.settings.model,
            "outcome": "error",
            "cost_usd": None,
            "input_tokens": None,
            "output_tokens": None,
        }
        response = None
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread()
            try:
                payload = response.json()
            except ValueError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            usage = payload.get("usage")
            if isinstance(usage, dict):
                for source, target in (
                    ("prompt_tokens", "input_tokens"),
                    ("completion_tokens", "output_tokens"),
                ):
                    value = usage.get(source)
                    if type(value) is int and value >= 0:
                        record[target] = value
                cost = usage.get("cost")
                if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0:
                    record["cost_usd"] = cost
            choices = payload.get("choices")
            choice = (
                choices[0]
                if isinstance(choices, list)
                and choices
                and isinstance(choices[0], dict)
                else {}
            )
            error = payload.get("error") or choice.get("error")
            if not response.is_success or error:
                code = response.status_code
                if response.is_success:
                    code = error.get("code") if isinstance(error, dict) else None
                raise ModelError(
                    _status(code) if type(code) is int else "service_error"
                )
            if not choice:
                raise ModelError("invalid_output")
            finish = choice.get("finish_reason")
            if finish != "stop":
                raise ModelError(
                    {
                        "length": "length",
                        "content_filter": "content_filter",
                        "error": "service_error",
                        "tool_calls": "invalid_output",
                    }.get(finish, "incomplete")
                )
            record["outcome"] = "ok"
            self.pending = record
            return response
        except BaseException as error:
            if response is not None:
                await response.aclose()
            record["error_code"] = _failure(error).code
            self._write(record)
            raise

    def _write(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as journal:
            journal.write(
                json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
            )
            journal.flush()

    def finish(self, error_code: str | None = None) -> None:
        """Record the outcome of the last response after validation."""
        if self.pending is None:
            return
        record, self.pending = self.pending, None
        if error_code is not None:
            record["outcome"] = "error"
            record["error_code"] = error_code
        self._write(record)

    async def aclose(self) -> None:
        """Close the underlying transport."""
        await self.inner.aclose()


async def call_model(
    *,
    role: str,
    phase: str,
    settings: RoleSettings,
    api_key: str,
    instructions: str,
    data: dict,
    output_type: type[_Output],
    attempts_path: Path,
    on_attempt: Callable[[], None],
    transport=None,
    validate_output: Callable[[_Output], None] | None = None,
) -> _Output:
    """Call the model, checking the limit before every submission and recording the outcome."""
    if not api_key.strip():
        raise ModelError("invalid_configuration")
    try:
        prompt = json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        raise ModelError("invalid_configuration") from None
    if any(
        api_key in item for item in (role, phase, settings.model, instructions, prompt)
    ):
        raise ModelError("invalid_configuration")
    inner = (
        transport
        if transport is not None
        else httpx2.AsyncHTTPTransport(retries=0, trust_env=False)
    )
    journal_transport = _JournalTransport(
        inner,
        path=attempts_path,
        role=role,
        phase=phase,
        settings=settings,
        on_attempt=on_attempt,
    )
    async with httpx2.AsyncClient(
        transport=journal_transport,
        timeout=settings.timeout,
        follow_redirects=False,
        trust_env=False,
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
                profile={
                    "supports_json_object_output": False,
                    "supports_json_schema_output": settings.structured_output,
                },
            )
        except UserError:
            raise ModelError("unsupported_configuration") from None
        if output_type is str:
            output = str
        elif settings.structured_output:
            output = NativeOutput(output_type, strict=True)
        else:
            output = PromptedOutput(output_type)
        agent = Agent(
            model,
            instructions=instructions,
            output_type=output,
            retries=0,
            model_settings={
                "max_tokens": settings.max_output_tokens,
                "openrouter_provider": {
                    "require_parameters": True,
                    "allow_fallbacks": False,
                },
            },
        )
        correction = None
        for number in range(settings.model_retries + 1):
            try:
                async with asyncio.timeout(settings.timeout):
                    result = await agent.run(
                        prompt,
                        instructions=correction,
                        usage_limits=UsageLimits(request_limit=None),
                    )
                if isinstance(result.output, str) and not result.output.strip():
                    raise ModelError("invalid_output")
                if validate_output is not None:
                    validate_output(result.output)
                journal_transport.finish()
                return result.output
            except Exception as error:  # noqa: BLE001 — SDK messages may contain the key.
                failure = _failure(error)
                journal_transport.finish(failure.code)
                if number == settings.model_retries or failure.code not in {
                    "network",
                    "timeout",
                    "service_error",
                    "rate_limit",
                    "invalid_output",
                }:
                    raise failure from None
                if failure.code == "invalid_output":
                    correction = "Исправь ответ. Соблюдай схему и используй только домены из запроса."
                else:
                    await asyncio.sleep(min(2**number, 15))
            finally:
                journal_transport.finish("aborted")
    raise AssertionError("unreachable")
