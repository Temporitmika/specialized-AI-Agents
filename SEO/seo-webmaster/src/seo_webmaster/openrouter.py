"""Draft and review SEO reports through OpenRouter."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import httpx2
from openai import APIConnectionError, APIError, APIStatusError, AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from pydantic_ai import Agent, NativeOutput
from pydantic_ai.exceptions import (
    AgentRunError,
    ModelHTTPError,
    UnexpectedModelBehavior,
    UserError,
)
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.usage import UsageLimits

from .metrics import model_facts

_ROOT = Path(__file__).resolve().parents[2]
_NonEmpty = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]


class Role(BaseModel):
    """Select the OpenRouter model for one role."""

    model: _NonEmpty


class CriticRole(Role):
    """Control whether the reviewer sends a response schema to the API."""

    structured_output: bool = False


class Models(BaseModel):
    """Apply the same per-attempt limits to the author and critic."""

    author: Role
    critic: CriticRole
    timeout: float = Field(default=180, gt=0, allow_inf_nan=False)
    max_output_tokens: int = Field(default=24576, gt=0)
    model_retries: int = Field(default=1, ge=0)


class Finding(BaseModel):
    """A review finding applies to a diagnostic type or to the report as a whole."""

    model_config = ConfigDict(extra="forbid", strict=True)
    finding: _NonEmpty | None
    problem: _NonEmpty
    fix: _NonEmpty


class Critique(BaseModel):
    """An empty findings list means the critic accepts the reviewed version."""

    model_config = ConfigDict(extra="forbid", strict=True)
    findings: list[Finding]


class ReviewedReport(BaseModel):
    """Pair the last review with the report version it assessed."""

    report: str
    findings: list[Finding]
    reviews: int


class ModelError(Exception):
    """Report why the model call stopped without exposing the request contents."""


class _ReportModel(OpenRouterModel):
    """Accept complete reports and reviews even when usage data is incomplete."""

    def _validate_completion(self, response):
        # The SDK requires all three counts. The HTTP hook saved the available values.
        if response.usage is not None:
            counts = (
                getattr(response.usage, field, None)
                for field in ("prompt_tokens", "completion_tokens", "total_tokens")
            )
            if not all(type(count) is int and count >= 0 for count in counts):
                response = response.model_copy(update={"usage": None})
        return super()._validate_completion(response)


class _Exchange:
    """Time each HTTP request and capture usage before the SDK parses the response."""

    def __init__(self, on_attempt: Callable[[dict], None] | None) -> None:
        self.on_attempt = on_attempt
        self.started: float | None = None
        self.usage: dict = {}
        self.response_details: dict = {}

    async def start(self, request: httpx2.Request) -> None:
        """Start timing when the client passes the request to its transport."""
        self.started = time.monotonic()
        self.usage = {"input_tokens": None, "output_tokens": None, "cost_usd": None}
        self.response_details = {}

    async def check(self, response: httpx2.Response) -> None:
        """Capture status, error details, and usage before the SDK parses the response."""
        details = self.response_details
        details["http_status"] = response.status_code
        key = response.request.headers.get("authorization", "").partition(" ")[2]

        def record_text(name: str, value: object) -> None:
            if isinstance(value, str) and value:
                safe = value.replace(key, "[redacted]") if key else value
                details[name] = safe[:500]

        record_text("request_id", response.headers.get("x-request-id"))
        record_text("generation_id", response.headers.get("x-generation-id"))
        await response.aread()
        try:
            body = response.json()
        except ValueError:
            body = None
            content_type = response.headers.get("content-type", "")
            if not response.is_success and content_type.startswith("text/plain"):
                record_text("error_message", response.text)
        if isinstance(body, dict):
            if "request_id" not in details:
                record_text("request_id", body.get("request_id"))
            if "generation_id" not in details:
                record_text("generation_id", body.get("id"))
            choices = body.get("choices")
            error = body.get("error")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                error = error or choices[0].get("error")
            if isinstance(error, dict):
                code = error.get("code")
                if type(code) is int:
                    details["error_code"] = code
                else:
                    record_text("error_code", code)
                record_text("error_message", error.get("message"))
            else:
                record_text("error_message", error)
        usage = body.get("usage") if isinstance(body, dict) else None
        if isinstance(usage, dict):
            for source, target in (
                ("prompt_tokens", "input_tokens"),
                ("completion_tokens", "output_tokens"),
            ):
                value = usage.get(source)
                if type(value) is int and value >= 0:
                    self.usage[target] = value
            cost = usage.get("cost")
            if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0:
                self.usage["cost_usd"] = cost
        if not response.is_success:
            return
        try:
            choice = body["choices"][0]
            if choice.get("error"):
                raise ModelError("service_error")
            finish = choice["finish_reason"]
        except (KeyError, TypeError, IndexError, AttributeError):
            raise ModelError("invalid_output") from None
        if finish == "length":
            raise ModelError("length")
        if finish != "stop":
            raise ModelError("incomplete")

    def finish(self, phase: str, model: str, attempt: int, outcome: str) -> None:
        """Emit one record for each request actually sent, including retries."""
        started, self.started = self.started, None
        if started is not None and self.on_attempt is not None:
            self.on_attempt(
                {
                    "phase": phase,
                    "role": "critic" if phase == "review" else "author",
                    "model": model,
                    "attempt": attempt,
                    "duration_seconds": time.monotonic() - started,
                    "outcome": outcome,
                    **self.usage,
                    **(self.response_details if outcome != "ok" else {}),
                }
            )


def _error_code(error: Exception) -> str:
    # The SDK may wrap a response hook error in a connection error.
    cause: BaseException | None = error
    network_failure = False
    while cause is not None:
        if isinstance(cause, ModelError):
            return str(cause)
        if isinstance(cause, (APIStatusError, ModelHTTPError)):
            status = cause.status_code
            return (
                "service_error"
                if status in (408, 429) or status >= 500
                else f"http_{status}"
            )
        if isinstance(cause, (TimeoutError, APIConnectionError, httpx2.TransportError)):
            network_failure = True
        cause = cause.__cause__
    if network_failure:
        return "network"
    if isinstance(error, (UnexpectedModelBehavior, ValidationError)):
        return "invalid_output"
    return "client_error"


async def _call(
    provider: OpenRouterProvider,
    models: Models,
    instruction: str,
    data: dict,
    *,
    phase: Literal["draft", "revision", "review"],
    exchange: _Exchange,
    run_timeout: asyncio.Timeout,
    allow_fallbacks: bool = False,
) -> str | Critique:
    review = phase == "review"
    role = models.critic if review else models.author
    native = review and models.critic.structured_output
    model = _ReportModel(
        role.model,
        provider=provider,
        profile={
            "supports_json_schema_output": native,
            "supports_json_object_output": False,
        },
    )
    if review and not native:
        instruction += (
            "\nReturn only a JSON object matching this schema:\n"
            + json.dumps(Critique.model_json_schema(), ensure_ascii=False)
        )
    agent = Agent(
        model,
        instructions=instruction,
        output_type=NativeOutput(Critique, strict=True) if native else str,
        retries=0,
        model_settings={
            "max_tokens": models.max_output_tokens,
            "openrouter_provider": {
                "require_parameters": True,
                "allow_fallbacks": allow_fallbacks,
            },
        },
    )
    prompt = json.dumps(data, ensure_ascii=False, allow_nan=False)
    for attempt in range(models.model_retries + 1):
        code = "client_error"
        try:
            async with asyncio.timeout(models.timeout):
                result = await agent.run(
                    prompt, usage_limits=UsageLimits(request_limit=1)
                )
            answer = result.output
            if review and not native:
                answer = Critique.model_validate_json(answer)
            if not review:
                answer = answer.strip()
                if not answer:
                    raise ModelError("invalid_output")
            code = "ok"
            return answer
        except (asyncio.CancelledError, KeyboardInterrupt):
            code = "deadline" if run_timeout.expired() else "aborted"
            raise
        except (
            AgentRunError,
            UserError,
            APIError,
            httpx2.HTTPError,
            TimeoutError,
            ValidationError,
            ModelError,
        ) as error:
            code = _error_code(error)
        finally:
            exchange.finish(phase, role.model, attempt + 1, code)
        if attempt == models.model_retries or code not in {
            "network",
            "service_error",
            "invalid_output",
        }:
            raise ModelError(code)
        if code != "invalid_output":
            await asyncio.sleep(min(2**attempt, 15))
    raise AssertionError("Предел попыток должен завершить вызов")


async def review_report(
    snapshot: dict,
    *,
    language: Literal["en", "ru"],
    models: Models,
    max_iterations: int,
    api_key: str,
    deadline: float,
    transport: httpx2.AsyncBaseTransport | None = None,
    on_attempt: Callable[[dict], None] | None = None,
    on_report: Callable[[str], None] | None = None,
    on_review: Callable[[Critique], None] | None = None,
) -> ReviewedReport:
    """Draft and revise the report until acceptance or the final allowed review.

    All phases use the same facts from the full snapshot, with only the selected
    queries. The deadline uses time.monotonic() from the start of the run and
    includes time spent waiting between attempts.

    Pass each completed report to on_report before requesting a review. Pass a
    review to on_review only after successfully parsing it for that version.
    Pass one record to on_attempt for each request sent.
    """
    if (
        language not in ("ru", "en")
        or type(max_iterations) is not int
        or max_iterations < 1
        or not api_key.strip()
        or not math.isfinite(deadline)
    ):
        raise ValueError("Недопустимые параметры рецензирования")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ModelError("deadline")
    common = {
        "language": language,
        "guide": (_ROOT / "docs/instructions/en/guide.md").read_text(encoding="utf-8"),
        "template": (_ROOT / "prompts/report-template.md").read_text(encoding="utf-8"),
        "facts": model_facts(snapshot),
    }
    author = (_ROOT / "prompts/author.md").read_text(encoding="utf-8")
    critic = (_ROOT / "prompts/critic.md").read_text(encoding="utf-8")
    exchange = _Exchange(on_attempt)
    try:
        async with (
            asyncio.timeout(deadline - time.monotonic()) as run_timeout,
            httpx2.AsyncClient(
                transport=transport,
                timeout=models.timeout,
                trust_env=False,
                follow_redirects=False,
                event_hooks={"request": [exchange.start], "response": [exchange.check]},
            ) as http,
        ):
            sdk = AsyncOpenAI(
                api_key=api_key,
                base_url="https://openrouter.ai/api/v1",
                max_retries=0,
                http_client=http,
            )
            provider = OpenRouterProvider(openai_client=sdk)
            author_data = common
            for number in range(1, max_iterations + 1):
                report = await _call(
                    provider,
                    models,
                    author,
                    author_data,
                    phase="draft" if number == 1 else "revision",
                    exchange=exchange,
                    run_timeout=run_timeout,
                )
                if on_report is not None:
                    on_report(report)
                review_data = {**common, "report": report}
                critique = await _call(
                    provider,
                    models,
                    critic,
                    review_data,
                    phase="review",
                    exchange=exchange,
                    run_timeout=run_timeout,
                    allow_fallbacks=True,
                )
                if on_review is not None:
                    on_review(critique)
                if not critique.findings or number == max_iterations:
                    return ReviewedReport(
                        report=report, findings=critique.findings, reviews=number
                    )
                author_data = {**review_data, **critique.model_dump()}
    except TimeoutError:
        raise ModelError("deadline") from None
    raise AssertionError("Последняя рецензия должна завершить цикл")
