"""Call OpenRouter, validate structured responses, and log each request sent."""

from __future__ import annotations

import asyncio
import json
import math
import re
import ssl
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TypeVar, get_args

import httpx2
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, NativeOutput, PromptedOutput
from pydantic_ai.exceptions import UnexpectedModelBehavior, UserError
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits
from pydantic_core import ErrorType

from .run_files import append_summary

RETRYABLE_ERRORS = {
    "network",
    "timeout",
    "service_error",
    "rate_limit",
    "invalid_output",
}
_Output = TypeVar("_Output", bound=BaseModel | str)


class ModelError(Exception):
    """Record a failure reason that is safe to write to the attempt log."""

    def __init__(self, code: str, detail: str | None = None):
        self.code = code
        self.detail = detail
        super().__init__(code)


class OutputIssue(ValueError):
    """Identify a failed output check and optionally its one-based record position."""

    def __init__(self, code: str, *, index: int | None = None):
        if code not in {
            "unknown_review_target",
            "missing_candidate",
            "invalid_evidence",
            "invalid_page",
            "invalid_decision",
            "conflicting_decision",
        }:
            raise ValueError("Unknown output validation code")
        if index is not None and (
            type(index) is not int or not 1 <= index <= 1_000_000
        ):
            raise ValueError("Invalid record number")
        self.detail = code if index is None else f"{code} (item {index})"
        super().__init__(self.detail)


def _schema_issue(error: ValidationError, output: type[BaseModel | str]) -> str:
    errors = error.errors(include_url=False, include_input=False, include_context=False)
    if not errors or output is str:
        return "invalid_schema"
    schema = output.model_json_schema()
    names = {
        field
        for model in (schema, *schema.get("$defs", {}).values())
        for field in model.get("properties", {})
    }
    issue = errors[0]
    path = "$"
    for part in issue["loc"][:10]:
        if type(part) is int and 0 <= part <= 1_000_000:
            path += f"[{part}]"
        elif isinstance(part, str) and part in names:
            path += f".{part}"
        else:
            # An unexpected field name can contain arbitrary model output.
            path += ".?"
            break
    kind = issue["type"]
    if kind not in get_args(ErrorType):
        kind = "invalid_schema"
    return f"{path}: {kind}"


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


def _model_error(error: Exception, output: type[BaseModel | str]) -> ModelError:
    # The SDK wraps transport and response validation errors in APIConnectionError.
    chain = []
    cause: BaseException | None = error
    while cause is not None and cause not in chain:
        chain.append(cause)
        cause = cause.__cause__
    for cause in reversed(chain):
        if isinstance(cause, ModelError):
            return cause
        if isinstance(cause, OutputIssue):
            return ModelError("invalid_output", cause.detail)
        if isinstance(cause, ssl.SSLCertVerificationError):
            return ModelError("certificate")
        if isinstance(cause, (TimeoutError, APITimeoutError, httpx2.TimeoutException)):
            return ModelError("timeout")
    if any(
        isinstance(cause, (APIConnectionError, httpx2.TransportError))
        for cause in chain
    ):
        return ModelError("network")
    for cause in reversed(chain):
        if isinstance(cause, ValidationError):
            return ModelError("invalid_output", _schema_issue(cause, output))
    if isinstance(error, UnexpectedModelBehavior):
        return ModelError("invalid_output", "invalid_response_format")
    if isinstance(error, UserError):
        return ModelError("unsupported_configuration")
    return ModelError("client_error")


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


def input_size(value: object) -> int:
    """Estimate the serialized JSON token count for request planning."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    # Allow three characters per token for Russian and English, including JSON punctuation.
    # Allow more tokens for other scripts and emoji.
    units = len(text) + len(re.findall(r"[^\w\s]", text))
    for match in re.finditer(r"[^\x00-\x7f\u0400-\u052f]+", text):
        chunk = match.group()
        units += 2 * (len(chunk.encode("utf-8")) - len(chunk))
    return (units + 2) // 3


def log_preflight(
    attempts_path: Path,
    *,
    phase: str,
    role: str,
    model: str,
    reason: str,
    estimated_input_tokens: int,
    max_input_tokens: int,
    **limits: int,
) -> None:
    """Record the local limit and reason that blocked a request before dispatch."""
    append_summary(
        attempts_path.with_name("diagnostics.jsonl"),
        {
            "phase": phase,
            "role": role,
            "model": model,
            "reason": reason,
            "estimated_input_tokens": estimated_input_tokens,
            "max_input_tokens": max_input_tokens,
            **limits,
        },
    )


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
    model_retries: int = 6,
    timeout: float = 90,
    max_output_tokens: int = 6144,
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    validate_output: Callable[[_Output], None] | None = None,
    on_attempt: Callable[[], None] | None = None,
    max_input_tokens: int | None = None,
) -> _Output:
    """Validate the response and log each dispatched attempt, including cancellations.

    Increment the shared counter immediately before dispatch. A request blocked by
    a context or budget limit adds no entry to the attempt log.
    """
    if (
        not api_key.strip()
        or not model.strip()
        or type(model_retries) is not int
        or model_retries < 0
        or not math.isfinite(timeout)
        or timeout <= 0
        or type(max_output_tokens) is not int
        or max_output_tokens <= 0
    ):
        raise ModelError("invalid_configuration")
    prompt = json.dumps(data, ensure_ascii=False, allow_nan=False)
    if any(api_key in field for field in (model, phase, role, instructions, prompt)):
        raise ModelError("invalid_configuration")

    async def count_request(request: httpx2.Request) -> None:
        nonlocal sent
        body = json.loads(request.content)
        fields = [body["messages"], body.get("response_format", {})]
        estimate = input_size(fields)
        if max_input_tokens is not None and estimate > max_input_tokens:
            log_preflight(
                attempts_path,
                phase=phase,
                role=role,
                model=model,
                reason="context_length",
                estimated_input_tokens=estimate,
                max_input_tokens=max_input_tokens,
            )
            raise ModelError("context_length")
        if on_attempt is not None:
            on_attempt()
        sent = True
        current["estimated_input_tokens"] = estimate
        current["input_chars"] = len(request.content.decode("utf-8"))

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
            raise ModelError("invalid_output", "missing_choice")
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
                # PromptedOutput could otherwise request the provider's JSON mode.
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
                sent = False
                retry_after = None
                current = {
                    "phase": phase,
                    "role": role,
                    "model": model,
                    "input_fields": list(data),
                    "input_chars": None,
                    "attempt": number,
                    "outcome": "error",
                    "error_code": None,
                    "input_tokens": None,
                    "output_tokens": None,
                    "cost_usd": None,
                    "http_status": None,
                }
                started = time.monotonic()
                try:
                    async with asyncio.timeout(timeout):
                        result = await agent.run(
                            prompt,
                            instructions=retry_instruction,
                            usage_limits=UsageLimits(request_limit=1),
                        )
                    answer = result.output
                    if isinstance(answer, str) and not answer.strip():
                        raise ModelError("invalid_output", "empty_response")
                    if validate_output is not None:
                        try:
                            validate_output(answer)
                        except (OutputIssue, ValidationError):
                            raise
                        except ValueError:
                            raise ModelError(
                                "invalid_output", "invalid_decision"
                            ) from None
                    current["outcome"] = "ok"
                    return answer
                except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
                    current["error_code"] = "aborted"
                    raise
                except Exception as error:  # noqa: BLE001 - SDK messages may contain secrets.
                    failure = _model_error(error, output_type)
                    current["error_code"] = failure.code
                    if failure.detail:
                        current["validation_issue"] = failure.detail
                finally:
                    if sent:
                        current["duration_ms"] = round(
                            (time.monotonic() - started) * 1000, 3
                        )
                        journal.write(json.dumps(current, ensure_ascii=False) + "\n")
                        journal.flush()
                code = current["error_code"]
                if not sent or number > model_retries or code not in RETRYABLE_ERRORS:
                    raise ModelError(code, current.get("validation_issue")) from None
                if code == "invalid_output":
                    issue = current.get("validation_issue", "invalid_response_format")
                    retry_instruction = f"Correct the previous response for this phase. Validation issue: {issue}."
                else:
                    await sleep(_retry_delay(retry_after, number))
    raise AssertionError("unreachable")
