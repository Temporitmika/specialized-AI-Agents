"""Call OpenRouter and assemble the audit model phases."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import socket
import ssl
import time
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal

import httpcore2
import httpx2
import openai
from dotenv import dotenv_values
from openai import APIConnectionError, APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent, NativeOutput, PromptedOutput
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
    UserError,
)
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits

DEFAULT_MAX_OUTPUT_TOKENS = 32768


class AnalysisItem(BaseModel):
    """Keep the source schema without adding semantic consistency checks."""

    id: Literal["B9", "B10", "B11", "B12", "B13", "C12", "C13"]
    verdict: Literal["violation", "ok"]
    urls: list[str]
    note: str


class AnalysisResponse(BaseModel):
    """Accept incomplete and repeated checks as the source schema does."""

    checks: list[AnalysisItem]


class Issue(BaseModel):
    """Keep unrestricted check identifiers for critic feedback."""

    check_id: str | None
    problem: str
    fix: str


class CriticResponse(BaseModel):
    """Represent critic feedback, including an empty accepted result."""

    issues: list[Issue]


class ModelError(Exception):
    """Expose only a controlled error code, never an upstream exception body."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


_EXCEPTION_TYPES = {
    ModelError: "ModelError",
    ModelAPIError: "ModelAPIError",
    ModelHTTPError: "ModelHTTPError",
    UnexpectedModelBehavior: "UnexpectedModelBehavior",
    UserError: "UserError",
    ValidationError: "ValidationError",
    openai.OpenAIError: "OpenAIError",
    openai.APIError: "APIError",
    openai.APIResponseValidationError: "APIResponseValidationError",
    openai.APIStatusError: "APIStatusError",
    APIConnectionError: "APIConnectionError",
    APITimeoutError: "APITimeoutError",
    openai.BadRequestError: "BadRequestError",
    openai.AuthenticationError: "AuthenticationError",
    openai.PermissionDeniedError: "PermissionDeniedError",
    openai.NotFoundError: "NotFoundError",
    openai.ConflictError: "ConflictError",
    openai.UnprocessableEntityError: "UnprocessableEntityError",
    openai.RateLimitError: "RateLimitError",
    openai.InternalServerError: "InternalServerError",
    httpx2.HTTPError: "HTTPError",
    httpx2.HTTPStatusError: "HTTPStatusError",
    httpx2.RequestError: "RequestError",
    httpx2.TransportError: "TransportError",
    httpx2.NetworkError: "NetworkError",
    httpx2.ConnectError: "ConnectError",
    httpx2.ReadError: "ReadError",
    httpx2.WriteError: "WriteError",
    httpx2.CloseError: "CloseError",
    httpx2.TimeoutException: "TimeoutException",
    httpx2.ConnectTimeout: "ConnectTimeout",
    httpx2.ReadTimeout: "ReadTimeout",
    httpx2.WriteTimeout: "WriteTimeout",
    httpx2.PoolTimeout: "PoolTimeout",
    httpx2.ProtocolError: "ProtocolError",
    httpx2.LocalProtocolError: "LocalProtocolError",
    httpx2.RemoteProtocolError: "RemoteProtocolError",
    httpx2.ProxyError: "ProxyError",
    httpx2.UnsupportedProtocol: "UnsupportedProtocol",
    httpcore2.TimeoutException: "httpcore2.TimeoutException",
    httpcore2.ConnectTimeout: "httpcore2.ConnectTimeout",
    httpcore2.ReadTimeout: "httpcore2.ReadTimeout",
    httpcore2.WriteTimeout: "httpcore2.WriteTimeout",
    httpcore2.PoolTimeout: "httpcore2.PoolTimeout",
    httpcore2.NetworkError: "httpcore2.NetworkError",
    httpcore2.ConnectError: "httpcore2.ConnectError",
    httpcore2.ReadError: "httpcore2.ReadError",
    httpcore2.WriteError: "httpcore2.WriteError",
    httpcore2.ProxyError: "httpcore2.ProxyError",
    httpcore2.UnsupportedProtocol: "httpcore2.UnsupportedProtocol",
    httpcore2.ProtocolError: "httpcore2.ProtocolError",
    httpcore2.LocalProtocolError: "httpcore2.LocalProtocolError",
    httpcore2.RemoteProtocolError: "httpcore2.RemoteProtocolError",
    httpcore2.ConnectionNotAvailable: "httpcore2.ConnectionNotAvailable",
    ssl.SSLError: "SSLError",
    ssl.SSLCertVerificationError: "SSLCertVerificationError",
    ssl.SSLEOFError: "SSLEOFError",
    ssl.SSLZeroReturnError: "SSLZeroReturnError",
    socket.gaierror: "gaierror",
    socket.herror: "herror",
    OSError: "OSError",
    ConnectionError: "ConnectionError",
    ConnectionAbortedError: "ConnectionAbortedError",
    ConnectionRefusedError: "ConnectionRefusedError",
    ConnectionResetError: "ConnectionResetError",
    BrokenPipeError: "BrokenPipeError",
    TimeoutError: "TimeoutError",
    asyncio.CancelledError: "CancelledError",
    KeyboardInterrupt: "KeyboardInterrupt",
    SystemExit: "SystemExit",
}


def _exception_chain(
    error: BaseException, *, include_context: bool = True
) -> list[BaseException]:
    """Обходит не более 16 причин без повторных объектов; причина важнее контекста."""
    chain = []
    seen = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(chain) < 16:
        seen.add(id(current))
        chain.append(current)
        cause = current.__cause__
        current = current.__context__ if cause is None and include_context else cause
    return chain


def _exception_types(error: BaseException) -> list[str]:
    """Возвращает фиксированные метки типов без имён и содержимого чужих исключений."""
    return [
        _EXCEPTION_TYPES.get(type(cause), "unknown")
        for cause in _exception_chain(error)
    ]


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
    return float(min(2 ** (attempt - 1), 15))


def _http_code(status: int) -> str:
    return {
        400: "invalid_request",
        401: "authentication",
        402: "insufficient_credits",
        403: "forbidden",
        404: "model_unavailable",
        408: "timeout",
        422: "invalid_request",
        429: "rate_limit",
    }.get(status, "service_error" if status in {500, 502, 503, 504} else "http_error")


def _error_code(error: Exception) -> str:
    chain = _exception_chain(error, include_context=False)
    for cause in chain:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return "certificate"
    for cause in chain:
        if isinstance(cause, ModelError):
            return cause.code
        if isinstance(cause, ModelHTTPError):
            return _http_code(cause.status_code)
        if isinstance(cause, (TimeoutError, APITimeoutError, httpx2.TimeoutException)):
            return "timeout"
        if isinstance(cause, (APIConnectionError, httpx2.TransportError)):
            return "network"
    if isinstance(error, (ValidationError, UnexpectedModelBehavior)):
        return "invalid_output"
    if isinstance(error, UserError):
        return "unsupported_configuration"
    return "client_error"


def _provider_id(value: object, api_key: str) -> str | None:
    """Сохраняет только короткий идентификатор без ключа и произвольного текста."""
    if (
        not isinstance(value, str)
        or re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,63}", value) is None
        or api_key in value
        or value.lower().startswith(("sk-", "bearer"))
    ):
        return None
    return value


async def call_model(
    *,
    model: str,
    api_key: str,
    prompt: str,
    output_type: type[BaseModel] | type[str],
    attempts: list[dict],
    structured_output: bool = False,
    retries: int = 2,
    timeout: float = 30,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    phase: str = "analysis",
    role: str = "author",
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    on_attempt: Callable[[dict], None] | None = None,
) -> BaseModel | str:
    """Make at most retries + 1 requests and retain accounting on every outcome.

    The injected transport is for offline tests. Calls are sequential; the caller
    owns the attempt list; on_attempt persists each completed attempt before retry.
    """
    if (
        not api_key.strip()
        or retries < 0
        or not math.isfinite(timeout)
        or timeout <= 0
        or type(max_output_tokens) is not int
        or max_output_tokens <= 0
    ):
        raise ModelError("invalid_configuration")

    current: dict = {}
    retry_after: str | None = None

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
        current["provider"] = _provider_id(body.get("provider"), api_key)
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else {}
        if not isinstance(choice, dict):
            choice = {}
        finish = choice.get("finish_reason")
        if isinstance(finish, str) and finish in {
            "stop",
            "length",
            "content_filter",
            "tool_calls",
            "error",
        }:
            current["finish_reason"] = finish
        message = choice.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            current["visible_output_chars"] = len(message["content"])
        usage = body.get("usage")
        if isinstance(usage, dict):
            for source, target in (
                ("prompt_tokens", "input_tokens"),
                ("completion_tokens", "output_tokens"),
                ("cost", "cost_usd"),
            ):
                value = usage.get(source)
                if type(value) in (int, float) and math.isfinite(value) and value >= 0:
                    current[target] = value
            details = usage.get("completion_tokens_details")
            if isinstance(details, dict):
                reasoning = details.get("reasoning_tokens")
                if type(reasoning) is int and reasoning >= 0:
                    current["reasoning_tokens"] = reasoning
        if response.status_code >= 300:
            current["error_code"] = _http_code(response.status_code)
            return
        error = body.get("error")
        if error:
            status = error.get("code") if isinstance(error, dict) else None
            current["error_code"] = (
                _http_code(status) if type(status) is int else "service_error"
            )
        else:
            current["error_code"] = {
                "stop": None,
                "length": "length",
                "content_filter": "content_filter",
                "error": "service_error",
            }.get(current["finish_reason"], "incomplete")
        # Reject truncation before even a syntactically valid response is accepted.
        if current["error_code"]:
            raise ModelError(current["error_code"])

    tls = ssl.create_default_context()
    http_transport = transport or httpx2.AsyncHTTPTransport(
        verify=tls, retries=0, trust_env=False
    )
    async with httpx2.AsyncClient(
        transport=http_transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        event_hooks={"response": [capture]},
    ) as http:
        sdk = AsyncOpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            http_client=http,
            max_retries=0,
        )
        provider = OpenRouterProvider(openai_client=sdk)
        # PromptedOutput otherwise enables JSON mode on supported profiles.
        # require_parameters makes the gateway enforce native schema support;
        # static downstream profiles can omit capabilities available through it.
        llm = OpenRouterModel(
            model,
            provider=provider,
            profile={
                "supports_json_object_output": False,
                "supports_json_schema_output": structured_output,
            },
        )
        output = (
            str
            if output_type is str
            else NativeOutput(output_type, strict=True)
            if structured_output
            else PromptedOutput(output_type)
        )
        agent = Agent(
            llm,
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
        request_prompt = prompt
        for number in range(1, retries + 2):
            current = dict(
                phase=phase.replace(api_key, "[redacted]"),
                role=role.replace(api_key, "[redacted]"),
                model=model.replace(api_key, "[redacted]"),
                attempt=number,
                duration_ms=0,
                outcome="error",
                error_code=None,
                exception_types=[],
                input_tokens=None,
                output_tokens=None,
                reasoning_tokens=None,
                visible_output_chars=None,
                finish_reason="unknown",
                provider=None,
                cost_usd=None,
                http_status=None,
            )
            retry_after = None
            started = time.monotonic()
            try:
                async with asyncio.timeout(timeout):
                    result = await agent.run(
                        request_prompt, usage_limits=UsageLimits(request_limit=1)
                    )
                if isinstance(result.output, str) and not result.output.strip():
                    raise ModelError("invalid_output")
                current["outcome"] = "ok"
                return result.output
            except asyncio.CancelledError as error:
                current["error_code"] = "aborted"
                current["exception_types"] = _exception_types(error)
                raise
            except Exception as error:
                current["exception_types"] = _exception_types(error)
                current["error_code"] = current["error_code"] or _error_code(error)
            except BaseException as error:
                current["error_code"] = "aborted"
                current["exception_types"] = _exception_types(error)
                raise
            finally:
                current["duration_ms"] = round((time.monotonic() - started) * 1000, 3)
                attempts.append(current)
                if on_attempt is not None:
                    on_attempt(dict(current))
            code = current["error_code"]
            if number > retries or code not in {
                "timeout",
                "network",
                "rate_limit",
                "service_error",
                "invalid_output",
            }:
                raise ModelError(code) from None
            if code == "invalid_output":
                request_prompt = (
                    prompt + "\nReturn a complete result matching the supplied schema."
                )
            else:
                await sleep(_retry_delay(retry_after, number))
    raise AssertionError("unreachable")


def read_key(path: Path) -> str:
    """Read only the specified dotenv file without changing process environment."""
    try:
        key = dotenv_values(path, interpolate=False).get("OPENROUTER_API_KEY")
    except (OSError, UnicodeError):
        raise ModelError("dotenv_unreadable") from None
    if not key or not key.strip():
        raise ModelError("missing_key")
    return key


ROOT = Path(__file__).resolve().parents[1]
EXCEPTION_IDS = {"B1", "B2", "B5", "B6", "B8", "C3", "C4"}
PHASES = {
    "analysis": "Analysis",
    "draft": "Draft",
    "critic": "Review",
    "revise": "Revise",
}


def _sections(text: str, required: tuple[str, ...]) -> dict[str, str]:
    sections = {}
    for match in re.finditer(r"^## ([^\n]+)\n(.*?)(?=^## |\Z)", text, re.M | re.S):
        name, body = match.groups()
        if name in sections:
            raise ValueError("duplicate_instruction_section")
        sections[name] = body.strip()
    if any(not sections.get(name) for name in required):
        raise ValueError("missing_instruction_section")
    return sections


def load_resources(root: Path = ROOT) -> dict:
    """Load required local instructions before credentials or network access."""
    files = {
        "author": "prompts/author.md",
        "critic": "prompts/critic.md",
        "guide": "docs/instructions/en/guide.md",
        "template": "prompts/report-template.md",
    }
    texts = {
        name: (root / path).read_text(encoding="utf-8") for name, path in files.items()
    }
    resources = {
        "author": _sections(
            texts["author"],
            ("Role", "Analysis", "Draft", "Revise"),
        ),
        "critic": _sections(texts["critic"], ("Role", "Review")),
        "guide": texts["guide"],
        "template": texts["template"],
        "resource_sha256": {
            files[name]: hashlib.sha256(text.encode()).hexdigest()
            for name, text in texts.items()
        },
    }
    if not resources["guide"].strip() or not resources["template"].strip():
        raise ValueError("empty_instruction_resource")
    return resources


def report_data(data: dict) -> dict:
    """Prepare totals and display examples without changing supplied records."""
    result = deepcopy(data)
    totals = dict.fromkeys(("critical", "important", "minor"), 0)
    presentation = []
    candidates = set()
    for name in ("findings", "analysis"):
        for index, record in enumerate(result[name]["checks"]):
            if record["status"] != "violation":
                continue
            totals[record["severity"]] += 1
            urls = [finding["url"] for finding in record["findings"]]
            presentation.append(
                {
                    "source_file": name + ".json",
                    "record_index": index,
                    "examples": urls[:5],
                    "remaining": max(0, len(urls) - 5),
                }
            )
            if record["id"] in EXCEPTION_IDS:
                candidates.update(urls)
    result["report_totals"] = totals
    result["presentation"] = {"checks": presentation}
    result["page_evidence"] = [
        page for page in result.get("page_evidence", []) if page["url"] in candidates
    ]
    return result


def build_prompt(phase: str, language: str, data: dict, resources: dict) -> str:
    """Assemble a phase from prepared evidence without evaluation-only fields."""
    if language not in {"en", "ru"}:
        raise ValueError("unsupported_language")
    if phase not in PHASES:
        raise ValueError("unsupported_phase")
    role = "critic" if phase == "critic" else "author"
    sections = resources[role]
    parts = [
        sections["Role"],
        "# Task\n\n" + sections[PHASES[phase]],
        "# Output language\n\n" + json.dumps({"output_language": language}),
        "# Guide\n\n" + resources["guide"],
    ]
    if phase != "analysis":
        parts.append("# Report template\n\n" + resources["template"])
    parts.append("# Data\n\n" + json.dumps(data, ensure_ascii=False, indent=2))
    return "\n\n".join(parts)
