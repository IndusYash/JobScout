"""Unit and benchmark tests for M3: CircuitBreaker, ModelGateway, and Evaluation."""

import pytest
from pydantic import BaseModel

from framework.budgets.manager import BudgetConfig, BudgetManager
from framework.evaluation.runner import HarnessBenchmarkRunner
from framework.models.circuit_breaker import CircuitBreaker, CircuitState
from framework.models.contracts import (
    AllProvidersUnavailableError,
    ModelMessage,
    ModelRequest,
    ProviderError,
)
from framework.models.gateway import ModelGateway
from framework.models.providers import MockProvider


class _StructuredAnswer(BaseModel):
    eligible: bool
    reason: str


def test_circuit_breaker_lifecycle() -> None:
    now = {"t": 0.0}
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout_seconds=10.0, clock=lambda: now["t"])
    assert cb.state == CircuitState.CLOSED
    assert cb.allow_request() is True

    cb.record_failure()
    assert cb.state == CircuitState.CLOSED
    cb.record_failure()
    assert cb.state == CircuitState.OPEN
    assert cb.allow_request() is False

    now["t"] = 10.5
    assert cb.state == CircuitState.HALF_OPEN
    assert cb.allow_request() is True

    cb.record_success()
    assert cb.state == CircuitState.CLOSED


async def test_model_gateway_fallback_and_structured_output() -> None:
    bm = BudgetManager(global_config=BudgetConfig(max_llm_calls=5, max_tokens=5000))
    gw = ModelGateway(
        budget_manager=bm,
        max_retries_per_provider=0,
        failure_threshold=1,
    )
    gw.register_provider(
        MockProvider(
            name="groq",
            scripted_responses=[
                ProviderError("groq", "rate limited", status_code=429, is_rate_limit=True)
            ],
        )
    )
    gw.register_provider(
        MockProvider(
            name="openrouter",
            scripted_responses=[{"eligible": True, "reason": "Matches Python and FastAPI"}],
        )
    )

    resp = await gw.generate(
        ModelRequest(
            messages=[ModelMessage(role="user", content="Evaluate eligibility")],
            response_schema=_StructuredAnswer,
            estimated_tokens=200,
        ),
        session_id="s-gw",
    )
    assert resp.provider == "openrouter"
    assert resp.parsed_output == {"eligible": True, "reason": "Matches Python and FastAPI"}

    health = {h.provider: h for h in gw.health_report()}
    assert health["groq"].circuit_state == "OPEN"
    assert health["groq"].rate_limit_events == 1
    assert health["openrouter"].circuit_state == "CLOSED"

    usage = bm.get_usage("session:s-gw")
    assert usage.llm_calls == 1
    assert usage.rate_limit_events == 1


async def test_model_gateway_raises_when_all_providers_unavailable() -> None:
    gw = ModelGateway(max_retries_per_provider=0, failure_threshold=1)
    gw.register_provider(
        MockProvider(
            name="p1",
            scripted_responses=[ProviderError("p1", "down", status_code=503)],
        )
    )
    with pytest.raises(AllProvidersUnavailableError):
        await gw.generate(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))


async def test_standalone_harness_benchmark_suite() -> None:
    runner = HarnessBenchmarkRunner()
    report = await runner.run_all()

    assert len(report.scenarios) == 4
    assert report.task_completion_rate == 1.0
    assert report.recovery_success_rate == 1.0
    assert report.checkpoint_restoration_success == 1.0
    assert report.provider_fallback_success == 1.0
    assert report.deterministic_execution_pct == 100.0
    assert report.invalid_tool_arguments == 1
