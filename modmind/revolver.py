"""Model revolver: rotate across models and keys, fan out, and judge.

The revolver is the policy layer. It does not know any provider API. A
transport callable does the network call. Tests use a fake transport.

Only the Python standard library is used.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .catalog import ModelSpec, ProviderCatalog
from .keypool import KeyPool, NoKeyAvailable
from .spine import (
    TokenBudget,
    TokenBudgetExceeded,
    TokenUsage,
    estimate_tokens,
)
from .telemetry import Telemetry


class RevolverError(RuntimeError):
    """Raised when the revolver cannot answer a request."""


class NoCandidateError(RevolverError):
    """Raised when no model and key pair can serve a request."""


class AllAttemptsFailed(RevolverError):
    """Raised when every attempt fails."""


class RateLimitError(RevolverError):
    """Raised by a transport when a provider returns 429."""

    def __init__(self, message: str = "rate limited", retry_after: float = 60.0) -> None:
        super().__init__(message)
        if isinstance(retry_after, bool) or not isinstance(
            retry_after, (int, float)
        ):
            raise TypeError("retry_after must be a number")
        if retry_after < 0:
            raise ValueError("retry_after must not be negative")
        self.retry_after = float(retry_after)


@dataclass(frozen=True, slots=True)
class Answer:
    """One model answer."""

    provider: str
    model: str
    key_id: str
    text: str
    tokens: TokenUsage | None = None


Transport = Callable[[str, ModelSpec, str], str]
Judge = Callable[[str, Sequence[Answer]], Any]


class Revolver:
    """Rotate across models and keys, then fan out and judge."""

    def __init__(
        self,
        catalog: ProviderCatalog,
        pool: KeyPool,
        transport: Transport,
        *,
        max_attempts: int = 3,
        budget: TokenBudget | None = None,
        estimator: Callable[[str], int] | None = None,
        telemetry: Telemetry | None = None,
    ) -> None:
        if not isinstance(catalog, ProviderCatalog):
            raise TypeError("catalog must be a ProviderCatalog")
        if not isinstance(pool, KeyPool):
            raise TypeError("pool must be a KeyPool")
        if not callable(transport):
            raise TypeError("transport must be callable")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
            raise TypeError("max_attempts must be an int")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if budget is not None and not isinstance(budget, TokenBudget):
            raise TypeError("budget must be a TokenBudget or None")
        if estimator is not None and not callable(estimator):
            raise TypeError("estimator must be callable or None")
        if telemetry is not None and not isinstance(telemetry, Telemetry):
            raise TypeError("telemetry must be a Telemetry or None")
        self.catalog = catalog
        self.pool = pool
        self.transport = transport
        self.max_attempts = max_attempts
        self.budget = budget
        self.estimator = estimator or estimate_tokens
        self.telemetry = telemetry
        self._cursor = 0

    def candidates(
        self,
        *,
        provider: str | None = None,
        tier: str | None = None,
        capability: str | None = None,
        prompt_tokens: int | None = None,
    ) -> list[ModelSpec]:
        """Return usable models, optionally limited by a prompt size."""
        if prompt_tokens is not None:
            if isinstance(prompt_tokens, bool) or not isinstance(prompt_tokens, int):
                raise TypeError("prompt_tokens must be an int or None")
            if prompt_tokens < 0:
                raise ValueError("prompt_tokens must not be negative")
        specs = self.catalog.list(
            provider=provider,
            tier=tier,
            capability=capability,
            enabled=True,
        )
        result = []
        for spec in specs:
            if spec.key_env and not self.pool.available(provider=spec.provider):
                continue
            if (
                prompt_tokens is not None
                and spec.context_window > 0
                and prompt_tokens > spec.context_window
            ):
                continue
            result.append(spec)
        return result

    def _estimate(self, text: str) -> int:
        value = self.estimator(text)
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("estimator must return an int")
        if value < 0:
            raise ValueError("estimator must not return a negative int")
        return value

    def ask(
        self,
        prompt: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        tier: str | None = None,
        capability: str | None = None,
    ) -> Answer:
        """Ask one model. Retry other models and keys on failure."""
        if not isinstance(prompt, str):
            raise TypeError("prompt must be a str")
        if not prompt.strip():
            raise ValueError("prompt must not be empty")
        prompt_tokens = self._estimate(prompt)
        if self.budget is not None and not self.budget.can_spend(prompt_tokens):
            raise TokenBudgetExceeded(
                f"Prompt needs {prompt_tokens} tokens, "
                f"{self.budget.remaining} remain"
            )
        specs = self.candidates(
            provider=provider,
            tier=tier,
            capability=capability,
            prompt_tokens=prompt_tokens,
        )
        if model is not None:
            specs = [spec for spec in specs if spec.model == model]
        if not specs:
            raise NoCandidateError("No model is available for this request")
        start = self._cursor % len(specs)
        specs = specs[start:] + specs[:start]
        self._cursor += 1
        last_error: Exception | None = None
        for attempt in range(self.max_attempts):
            spec = specs[attempt % len(specs)]
            key = None
            if spec.key_env:
                try:
                    key = self.pool.acquire(provider=spec.provider)
                except NoKeyAvailable as exc:
                    if self.telemetry is not None:
                        self.telemetry.record(
                            spec.provider,
                            spec.model,
                            "no_key",
                        )
                    last_error = exc
                    continue
            secret = key.secret if key is not None else ""
            key_id = key.key_id if key is not None else ""
            started = time.monotonic()
            try:
                text = self.transport(prompt, spec, secret)
                if not isinstance(text, str):
                    raise TypeError("transport must return a str")
            except RateLimitError as exc:
                if self.telemetry is not None:
                    self.telemetry.record(
                        spec.provider,
                        spec.model,
                        "rate_limit",
                        latency_seconds=time.monotonic() - started,
                        retry_after=exc.retry_after,
                    )
                if key is not None:
                    self.pool.record_rate_limit(key.key_id, exc.retry_after)
                last_error = exc
                continue
            except Exception as exc:
                if self.telemetry is not None:
                    self.telemetry.record(
                        spec.provider,
                        spec.model,
                        "failure",
                        latency_seconds=time.monotonic() - started,
                        error_type=type(exc).__name__,
                    )
                if key is not None:
                    self.pool.record_failure(key.key_id)
                last_error = exc
                continue
            if self.telemetry is not None:
                self.telemetry.record(
                    spec.provider,
                    spec.model,
                    "success",
                    latency_seconds=time.monotonic() - started,
                )
            if key is not None:
                self.pool.record_success(key.key_id)
            completion_tokens = self._estimate(text)
            usage = TokenUsage(
                prompt=prompt_tokens,
                completion=completion_tokens,
                total=prompt_tokens + completion_tokens,
                limit=self.budget.limit if self.budget is not None else 0,
                estimated=True,
            )
            if self.budget is not None:
                self.budget.spend(usage.total)
            return Answer(
                provider=spec.provider,
                model=spec.model,
                key_id=key_id,
                text=text,
                tokens=usage,
            )
        raise AllAttemptsFailed(f"All attempts failed: {last_error}") from last_error

    def fan_out(
        self,
        prompt: str,
        *,
        count: int = 3,
        provider: str | None = None,
        tier: str | None = None,
        capability: str | None = None,
    ) -> list[Answer]:
        """Ask up to ``count`` different models the same question."""
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError("count must be an int")
        if count < 1:
            raise ValueError("count must be at least 1")
        prompt_tokens = self._estimate(prompt)
        specs = self.candidates(
            provider=provider,
            tier=tier,
            capability=capability,
            prompt_tokens=prompt_tokens,
        )
        if not specs:
            raise NoCandidateError("No model is available for this request")
        answers = []
        for spec in specs[:count]:
            try:
                answers.append(
                    self.ask(
                        prompt,
                        provider=spec.provider,
                        model=spec.model,
                        tier=tier,
                        capability=capability,
                    )
                )
            except TokenBudgetExceeded:
                if not answers:
                    raise
                break
            except (NoCandidateError, AllAttemptsFailed):
                continue
        if not answers:
            raise AllAttemptsFailed("No model answered")
        return answers

    def ask_and_judge(
        self,
        prompt: str,
        *,
        count: int = 3,
        judge: Judge | None = None,
        provider: str | None = None,
        tier: str | None = None,
        capability: str | None = None,
    ) -> Any:
        """Fan out, then judge or combine the answers."""
        if judge is not None and not callable(judge):
            raise TypeError("judge must be callable")
        answers = self.fan_out(
            prompt,
            count=count,
            provider=provider,
            tier=tier,
            capability=capability,
        )
        if judge is None:
            return majority_vote(answers)
        return judge(prompt, answers)


def majority_vote(answers: Sequence[Answer]) -> str:
    """Return the most common answer. A tie goes to the first answer."""
    if not answers:
        raise RevolverError("No answers to judge")
    counts: dict[str, int] = {}
    order: list[str] = []
    for answer in answers:
        text = answer.text.strip()
        if text not in counts:
            counts[text] = 0
            order.append(text)
        counts[text] += 1
    return max(order, key=lambda text: (counts[text], -order.index(text)))


def combine(answers: Sequence[Answer], *, separator: str = "\n\n") -> str:
    """Join unique answers into one text."""
    if not answers:
        raise RevolverError("No answers to combine")
    if not isinstance(separator, str):
        raise TypeError("separator must be a str")
    seen: list[str] = []
    for answer in answers:
        text = answer.text.strip()
        if text and text not in seen:
            seen.append(text)
    return separator.join(seen)


__all__ = [
    "AllAttemptsFailed",
    "Answer",
    "Judge",
    "NoCandidateError",
    "RateLimitError",
    "Revolver",
    "RevolverError",
    "TokenBudgetExceeded",
    "Transport",
    "combine",
    "majority_vote",
]
