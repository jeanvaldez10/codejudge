"""Model providers other than the built-in Anthropic client.

Generation stays a CLI step. These classes never run inside the request that
serves the dashboard. Tests pass a transport; nothing here opens a socket
unless the caller constructed a real client.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from codejudge.generation import (
    SYSTEM_PROMPT,
    GeneratedSolution,
    GenerationResult,
    build_prompt,
    slug,
)
from codejudge.models import Task


@dataclass
class RetryPolicy:
    attempts: int = 3
    timeout_seconds: float = 30.0
    backoff_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")


@dataclass
class TokenBucket:
    """A small client-side limiter. ``rate_per_second`` of 0 disables it."""

    rate_per_second: float = 0.0
    _tokens: float = field(init=False)
    _updated: float = field(init=False)

    def __post_init__(self) -> None:
        self._tokens = self.rate_per_second or 0.0
        self._updated = time.monotonic()

    def take(self) -> float:
        """Return how long the caller should wait before the next request."""
        if self.rate_per_second <= 0:
            return 0.0
        now = time.monotonic()
        self._tokens = min(
            self.rate_per_second, self._tokens + (now - self._updated) * self.rate_per_second
        )
        self._updated = now
        if self._tokens >= 1:
            self._tokens -= 1
            return 0.0
        return (1 - self._tokens) / self.rate_per_second


def usage_cost(
    usage: dict[str, Any], *, input_per_million: float, output_per_million: float
) -> float | None:
    """USD estimate from token counts. Missing counts yield None, not zero."""
    incoming = usage.get("input_tokens")
    outgoing = usage.get("output_tokens")
    if not isinstance(incoming, int) or not isinstance(outgoing, int):
        return None
    return round(
        (incoming * input_per_million + outgoing * output_per_million) / 1_000_000,
        6,
    )


class OpenAIGenerator:
    """Chat Completions against an OpenAI-compatible endpoint.

    ``transport`` is a callable ``(payload: dict, timeout: float) -> dict``.
    The live HTTPS client is intentionally not constructed here.
    """

    def __init__(
        self,
        model: str,
        transport: Any,
        *,
        retry: RetryPolicy | None = None,
        limiter: TokenBucket | None = None,
        input_per_million: float = 0.0,
        output_per_million: float = 0.0,
        with_tests: bool = True,
        sleep: Any = time.sleep,
    ) -> None:
        self.model = model
        self.name = slug(model)
        self._transport = transport
        self.retry = retry or RetryPolicy()
        self.limiter = limiter or TokenBucket()
        self.input_per_million = input_per_million
        self.output_per_million = output_per_million
        self.with_tests = with_tests
        self._sleep = sleep

    def generate(self, task: Task, sample: int) -> GenerationResult:
        del sample  # each call is independent; the benchmark runner passes the index
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": build_prompt(task, with_tests=self.with_tests)},
            ],
        }
        start = time.perf_counter()
        last_error = "no attempt"
        for attempt in range(1, self.retry.attempts + 1):
            wait = self.limiter.take()
            if wait:
                self._sleep(wait)
            try:
                body = self._transport(payload, self.retry.timeout_seconds)
                return self._from_body(body, time.perf_counter() - start)
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"[:2000]
                if attempt < self.retry.attempts and self.retry.backoff_seconds:
                    self._sleep(self.retry.backoff_seconds * attempt)
        return GenerationResult(None, last_error, time.perf_counter() - start)

    def _from_body(self, body: dict[str, Any], latency: float) -> GenerationResult:
        usage_raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        usage = {
            "input_tokens": usage_raw.get("prompt_tokens"),
            "output_tokens": usage_raw.get("completion_tokens"),
            "served_by": body.get("model"),
        }
        cost = usage_cost(
            usage,
            input_per_million=self.input_per_million,
            output_per_million=self.output_per_million,
        )
        if cost is not None:
            usage["estimated_usd"] = cost
        try:
            content = body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            return GenerationResult(None, f"unexpected provider payload: {exc}", latency, usage)
        if not isinstance(content, str):
            return GenerationResult(None, "provider content was not text", latency, usage)
        try:
            parsed = GeneratedSolution.model_validate_json(content)
        except Exception as exc:
            return GenerationResult(
                None, f"provider output was not a solution: {exc}", latency, usage
            )
        files = {item.path.strip().removeprefix("./"): item.content for item in parsed.files}
        return GenerationResult(files, None, latency, usage)


def resume_pending(meta: dict[str, Any]) -> bool:
    """True when a sample directory should be generated again."""
    if meta.get("error"):
        return True
    return not meta.get("files")
