"""Tests for the model revolver."""

import unittest
from datetime import datetime, timezone
from unittest import mock

from modmind.catalog import PAID, ModelSpec, ProviderCatalog
from modmind.keypool import KeyPool, NoKeyAvailable
from modmind.revolver import (
    AllAttemptsFailed,
    Answer,
    NoCandidateError,
    RateLimitError,
    Revolver,
    RevolverError,
    combine,
    majority_vote,
)
from modmind.spine import TokenBudget, TokenBudgetExceeded
from modmind.telemetry import Telemetry


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeTransport:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, prompt, spec, secret):
        self.calls.append((prompt, spec.id, secret))
        if not self.results:
            raise AssertionError("transport called too many times")
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class RevolverTestBase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.catalog = ProviderCatalog()
        self.catalog.add(
            ModelSpec(provider="google", model="gemini", key_env="GEMINI_API_KEY")
        )
        self.catalog.add(
            ModelSpec(
                provider="mistral",
                model="codestral",
                key_env="MISTRAL_API_KEY",
            )
        )
        self.catalog.add(
            ModelSpec(provider="groq", model="llama", key_env="GROQ_API_KEY")
        )
        self.catalog.add(ModelSpec(provider="local", model="ollama"))
        self.catalog.add(
            ModelSpec(
                provider="paid",
                model="gpt",
                tier=PAID,
                key_env="OPENAI_API_KEY",
            )
        )
        self.pool = KeyPool(clock=self.clock)
        self.pool.add("g", "google", "secret-g")
        self.pool.add("m", "mistral", "secret-m")
        self.pool.add("q", "groq", "secret-q")
        self.pool.add("p", "paid", "secret-p")

    def make(self, transport, **kwargs):
        return Revolver(self.catalog, self.pool, transport, **kwargs)


class AskTests(RevolverTestBase):
    def test_ask_returns_answer(self):
        transport = FakeTransport("hello")
        revolver = self.make(transport)

        answer = revolver.ask("prompt")

        self.assertEqual(answer.provider, "google")
        self.assertEqual(answer.model, "gemini")
        self.assertEqual(answer.key_id, "g")
        self.assertEqual(answer.text, "hello")
        self.assertEqual(
            transport.calls,
            [("prompt", "google/gemini", "secret-g")],
        )
        self.assertEqual(self.pool.get("g").total_requests, 1)

    def test_ask_rotates_models(self):
        transport = FakeTransport("one", "two")
        revolver = self.make(transport)

        first = revolver.ask("prompt")
        second = revolver.ask("prompt")

        self.assertEqual(first.provider, "google")
        self.assertEqual(second.provider, "groq")

    def test_ask_with_model_filter(self):
        transport = FakeTransport("code")
        revolver = self.make(transport)

        answer = revolver.ask("prompt", model="codestral")

        self.assertEqual(answer.provider, "mistral")
        self.assertEqual(transport.calls[0][1], "mistral/codestral")

    def test_ask_with_provider_filter(self):
        transport = FakeTransport("code")
        revolver = self.make(transport)

        answer = revolver.ask("prompt", provider="mistral")

        self.assertEqual(answer.provider, "mistral")

    def test_ask_no_candidates(self):
        revolver = self.make(FakeTransport())

        with self.assertRaises(NoCandidateError):
            revolver.ask("prompt", provider="missing")

    def test_ask_handles_no_key_race(self):
        catalog = ProviderCatalog()
        catalog.add(
            ModelSpec(
                provider="google",
                model="gemini",
                key_env="GEMINI_API_KEY",
            )
        )
        pool = KeyPool(clock=self.clock)
        pool.add("g", "google", "secret-g")
        revolver = Revolver(catalog, pool, FakeTransport("ok"))

        with mock.patch.object(
            pool,
            "acquire",
            side_effect=NoKeyAvailable("none"),
        ):
            with self.assertRaises(AllAttemptsFailed):
                revolver.ask("prompt")

    def test_ask_no_key_for_provider(self):
        catalog = ProviderCatalog()
        catalog.add(
            ModelSpec(provider="google", model="gemini", key_env="GEMINI_API_KEY")
        )
        revolver = Revolver(catalog, KeyPool(clock=self.clock), FakeTransport())

        with self.assertRaises(NoCandidateError):
            revolver.ask("prompt")

    def test_ask_rate_limit_retries_next(self):
        transport = FakeTransport(RateLimitError("429", retry_after=30), "ok")
        revolver = self.make(transport)

        answer = revolver.ask("prompt")

        self.assertEqual(answer.provider, "groq")
        self.assertEqual(self.pool.get("g").failures, 1)
        self.assertEqual(self.pool.available(provider="google"), [])

    def test_ask_failure_retries_next(self):
        transport = FakeTransport(RuntimeError("boom"), "ok")
        revolver = self.make(transport)

        answer = revolver.ask("prompt")

        self.assertEqual(answer.provider, "groq")
        self.assertEqual(self.pool.get("g").failures, 1)

    def test_ask_all_fail(self):
        transport = FakeTransport(
            RuntimeError("one"),
            RuntimeError("two"),
            RuntimeError("three"),
        )
        revolver = self.make(transport)

        with self.assertRaises(AllAttemptsFailed):
            revolver.ask("prompt")

    def test_ask_local_model_uses_empty_secret(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="local", model="ollama"))
        transport = FakeTransport("local answer")
        revolver = Revolver(catalog, KeyPool(clock=self.clock), transport)

        answer = revolver.ask("prompt")

        self.assertEqual(answer.key_id, "")
        self.assertEqual(transport.calls[0][2], "")

    def test_ask_transport_must_return_text(self):
        revolver = self.make(FakeTransport(1), max_attempts=1)

        with self.assertRaises(AllAttemptsFailed):
            revolver.ask("prompt")

    def test_prompt_validation(self):
        revolver = self.make(FakeTransport())

        with self.assertRaises(ValueError):
            revolver.ask(" ")
        with self.assertRaises(TypeError):
            revolver.ask(1)


class TelemetryTests(RevolverTestBase):
    def setUp(self):
        super().setUp()
        self.telemetry = Telemetry(
            clock=lambda: datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        )

    def test_success_records_attempt(self):
        revolver = self.make(
            FakeTransport("hello"),
            telemetry=self.telemetry,
        )

        revolver.ask("prompt")

        record = self.telemetry.attempts()[0]
        self.assertEqual(record.provider, "google")
        self.assertEqual(record.model, "gemini")
        self.assertEqual(record.outcome, "success")
        self.assertGreaterEqual(record.latency_seconds, 0)
        self.assertNotIn("prompt", record.to_dict())

    def test_rate_limit_records_attempt(self):
        transport = FakeTransport(RateLimitError("slow", retry_after=12))
        revolver = self.make(
            transport,
            telemetry=self.telemetry,
            max_attempts=1,
        )

        with self.assertRaises(AllAttemptsFailed):
            revolver.ask("prompt")

        record = self.telemetry.attempts()[0]
        self.assertEqual(record.outcome, "rate_limit")
        self.assertEqual(record.retry_after, 12)

    def test_failure_records_attempt(self):
        transport = FakeTransport(RuntimeError("boom"))
        revolver = self.make(
            transport,
            telemetry=self.telemetry,
            max_attempts=1,
        )

        with self.assertRaises(AllAttemptsFailed):
            revolver.ask("prompt")

        record = self.telemetry.attempts()[0]
        self.assertEqual(record.outcome, "failure")
        self.assertEqual(record.error_type, "RuntimeError")

    def test_no_key_records_attempt(self):
        revolver = self.make(
            FakeTransport(),
            telemetry=self.telemetry,
            max_attempts=1,
        )

        with mock.patch.object(
            self.pool,
            "acquire",
            side_effect=NoKeyAvailable("none"),
        ):
            with self.assertRaises(AllAttemptsFailed):
                revolver.ask("prompt")

        self.assertEqual(self.telemetry.attempts()[0].outcome, "no_key")

    def test_fan_out_records_each_attempt(self):
        revolver = self.make(
            FakeTransport("one", "two"),
            telemetry=self.telemetry,
        )

        answers = revolver.fan_out("prompt", count=2)

        self.assertEqual(len(answers), 2)
        self.assertEqual(self.telemetry.count(), 2)

    def test_telemetry_validation(self):
        with self.assertRaises(TypeError):
            self.make(FakeTransport(), telemetry="x")


class ContextWindowTests(RevolverTestBase):
    def test_candidates_skip_small_context_window(self):
        self.catalog.add(
            ModelSpec(provider="tiny", model="tiny", context_window=1)
        )
        self.catalog.add(
            ModelSpec(provider="large", model="large", context_window=100)
        )
        revolver = self.make(FakeTransport())

        specs = revolver.candidates(prompt_tokens=50)
        ids = [spec.id for spec in specs]

        self.assertIn("large/large", ids)
        self.assertNotIn("tiny/tiny", ids)

    def test_candidates_without_prompt_tokens_keep_small(self):
        self.catalog.add(
            ModelSpec(provider="tiny", model="tiny", context_window=1)
        )
        revolver = self.make(FakeTransport())

        ids = [spec.id for spec in revolver.candidates()]

        self.assertIn("tiny/tiny", ids)

    def test_ask_skips_model_with_small_context(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="tiny", model="tiny", context_window=1))
        catalog.add(
            ModelSpec(provider="large", model="large", context_window=100)
        )
        pool = KeyPool(clock=self.clock)
        revolver = Revolver(catalog, pool, FakeTransport("ok"))

        answer = revolver.ask("abcdefgh")

        self.assertEqual(answer.model, "large")

    def test_ask_raises_when_no_context_fits(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="tiny", model="tiny", context_window=1))
        pool = KeyPool(clock=self.clock)
        transport = FakeTransport()
        revolver = Revolver(catalog, pool, transport)

        with self.assertRaises(NoCandidateError):
            revolver.ask("abcdefgh")

        self.assertEqual(transport.calls, [])

    def test_candidates_prompt_tokens_validation(self):
        revolver = self.make(FakeTransport())

        with self.assertRaises(TypeError):
            revolver.candidates(prompt_tokens=True)
        with self.assertRaises(ValueError):
            revolver.candidates(prompt_tokens=-1)

    def test_fan_out_raises_when_no_context_fits(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="tiny", model="tiny", context_window=1))
        pool = KeyPool(clock=self.clock)
        transport = FakeTransport()
        revolver = Revolver(catalog, pool, transport)

        with self.assertRaises(NoCandidateError):
            revolver.fan_out("abcdefgh", count=3)

        self.assertEqual(transport.calls, [])


class TokenBudgetTests(RevolverTestBase):
    def test_ask_records_tokens(self):
        budget = TokenBudget(limit=100)
        transport = FakeTransport("abcdefgh")
        revolver = self.make(transport, budget=budget)

        answer = revolver.ask("abcd")

        self.assertEqual(answer.tokens.prompt, 1)
        self.assertEqual(answer.tokens.completion, 2)
        self.assertEqual(answer.tokens.total, 3)
        self.assertEqual(answer.tokens.limit, 100)
        self.assertEqual(budget.used, 3)

    def test_ask_blocks_oversized_prompt(self):
        budget = TokenBudget(limit=1)
        transport = FakeTransport()
        revolver = self.make(transport, budget=budget)

        with self.assertRaises(TokenBudgetExceeded):
            revolver.ask("abcdefgh")

        self.assertEqual(transport.calls, [])

    def test_ask_without_budget_reports_tokens(self):
        revolver = self.make(FakeTransport("abcdefgh"))

        answer = revolver.ask("abcd")

        self.assertEqual(answer.tokens.limit, 0)
        self.assertEqual(answer.tokens.total, 3)

    def test_fan_out_stops_at_budget(self):
        budget = TokenBudget(limit=3)
        transport = FakeTransport("abcdefgh")
        revolver = self.make(transport, budget=budget, max_attempts=1)

        answers = revolver.fan_out("abcd", count=3)

        self.assertEqual(len(answers), 1)
        self.assertEqual(budget.used, 3)

    def test_fan_out_raises_when_budget_too_small(self):
        budget = TokenBudget(limit=0)
        transport = FakeTransport()
        revolver = self.make(transport, budget=budget, max_attempts=1)

        with self.assertRaises(TokenBudgetExceeded):
            revolver.fan_out("a", count=3)

        self.assertEqual(transport.calls, [])

    def test_custom_estimator(self):
        budget = TokenBudget(limit=100)
        revolver = self.make(
            FakeTransport("answer"),
            budget=budget,
            estimator=lambda text: 10,
        )

        answer = revolver.ask("prompt")

        self.assertEqual(answer.tokens.prompt, 10)
        self.assertEqual(answer.tokens.completion, 10)
        self.assertEqual(answer.tokens.total, 20)

    def test_ask_uses_context_window_after_budget(self):
        budget = TokenBudget(limit=100)
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="tiny", model="tiny", context_window=1))
        pool = KeyPool(clock=self.clock)
        revolver = Revolver(catalog, pool, FakeTransport(), budget=budget)

        with self.assertRaises(NoCandidateError):
            revolver.ask("abcdefgh")

        self.assertEqual(budget.used, 0)

    def test_estimator_must_return_int(self):
        revolver = self.make(
            FakeTransport("answer"),
            estimator=lambda text: "x",
        )

        with self.assertRaises(TypeError):
            revolver.ask("prompt")

    def test_estimator_must_not_return_negative(self):
        revolver = self.make(
            FakeTransport("answer"),
            estimator=lambda text: -1,
        )

        with self.assertRaises(ValueError):
            revolver.ask("prompt")

    def test_constructor_budget_validation(self):
        with self.assertRaises(TypeError):
            self.make(FakeTransport(), budget="x")
        with self.assertRaises(TypeError):
            self.make(FakeTransport(), estimator=1)


class FanOutTests(RevolverTestBase):
    def test_fan_out_uses_different_models(self):
        transport = FakeTransport("a", "b", "c")
        revolver = self.make(transport, max_attempts=1)

        answers = revolver.fan_out("prompt", count=3)

        self.assertEqual(
            [answer.provider for answer in answers],
            ["google", "groq", "local"],
        )
        self.assertEqual(len(transport.calls), 3)

    def test_fan_out_fewer_candidates(self):
        catalog = ProviderCatalog()
        catalog.add(
            ModelSpec(provider="google", model="gemini", key_env="GEMINI_API_KEY")
        )
        pool = KeyPool(clock=self.clock)
        pool.add("g", "google", "secret-g")
        revolver = Revolver(catalog, pool, FakeTransport("only"), max_attempts=1)

        answers = revolver.fan_out("prompt", count=3)

        self.assertEqual(len(answers), 1)

    def test_fan_out_all_fail(self):
        transport = FakeTransport(
            RuntimeError("one"),
            RuntimeError("two"),
            RuntimeError("three"),
        )
        revolver = self.make(transport, max_attempts=1)

        with self.assertRaises(AllAttemptsFailed):
            revolver.fan_out("prompt", count=3)

    def test_fan_out_no_candidates(self):
        revolver = Revolver(
            ProviderCatalog(),
            KeyPool(clock=self.clock),
            FakeTransport(),
        )

        with self.assertRaises(NoCandidateError):
            revolver.fan_out("prompt")

    def test_fan_out_count_validation(self):
        revolver = self.make(FakeTransport())

        with self.assertRaises(ValueError):
            revolver.fan_out("prompt", count=0)
        with self.assertRaises(TypeError):
            revolver.fan_out("prompt", count=True)


class JudgeTests(unittest.TestCase):
    def answer(self, text):
        return Answer("google", "gemini", "g", text)

    def test_majority_vote(self):
        answers = [self.answer("a"), self.answer("b"), self.answer("a")]

        self.assertEqual(majority_vote(answers), "a")

    def test_majority_vote_tie_goes_first(self):
        answers = [self.answer("a"), self.answer("b")]

        self.assertEqual(majority_vote(answers), "a")

    def test_majority_vote_empty(self):
        with self.assertRaises(RevolverError):
            majority_vote([])

    def test_combine_unique(self):
        answers = [self.answer("a"), self.answer("b"), self.answer("a")]

        self.assertEqual(combine(answers), "a\n\nb")

    def test_combine_empty(self):
        with self.assertRaises(RevolverError):
            combine([])

    def test_combine_bad_separator(self):
        with self.assertRaises(TypeError):
            combine([self.answer("a")], separator=1)


class AskAndJudgeTests(RevolverTestBase):
    def test_default_judge(self):
        transport = FakeTransport("a", "b", "a")
        revolver = self.make(transport, max_attempts=1)

        self.assertEqual(revolver.ask_and_judge("prompt", count=3), "a")

    def test_custom_judge(self):
        transport = FakeTransport("a", "b", "c")
        revolver = self.make(transport, max_attempts=1)

        result = revolver.ask_and_judge(
            "prompt",
            count=3,
            judge=lambda prompt, answers: answers[1].text,
        )

        self.assertEqual(result, "b")

    def test_bad_judge(self):
        transport = FakeTransport()
        revolver = self.make(transport)

        with self.assertRaises(TypeError):
            revolver.ask_and_judge("prompt", judge=1)

        self.assertEqual(transport.calls, [])


class ValidationTests(RevolverTestBase):
    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            Revolver(None, self.pool, FakeTransport())
        with self.assertRaises(TypeError):
            Revolver(self.catalog, None, FakeTransport())
        with self.assertRaises(TypeError):
            Revolver(self.catalog, self.pool, None)
        with self.assertRaises(ValueError):
            Revolver(self.catalog, self.pool, FakeTransport(), max_attempts=0)
        with self.assertRaises(TypeError):
            Revolver(self.catalog, self.pool, FakeTransport(), max_attempts=True)

    def test_rate_limit_error_validation(self):
        with self.assertRaises(ValueError):
            RateLimitError(retry_after=-1)
        with self.assertRaises(TypeError):
            RateLimitError(retry_after=True)

    def test_answer_fields(self):
        answer = Answer("google", "gemini", "g", "text")

        self.assertEqual(answer.provider, "google")
        self.assertEqual(answer.model, "gemini")
        self.assertEqual(answer.key_id, "g")
        self.assertEqual(answer.text, "text")


if __name__ == "__main__":
    unittest.main()
