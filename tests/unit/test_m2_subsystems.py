"""Unit tests for M2: observability redactor, tool engine, budgets, and policy engine."""

import asyncio

import pytest
from pydantic import BaseModel

from framework.budgets.manager import (
    BudgetConfig,
    BudgetExceededError,
    BudgetManager,
)
from framework.observability.redactor import REDACTED, redact_payload
from framework.policies.engine import ExecutionPolicyEngine, TaskPolicyRequest
from framework.tools.contracts import (
    ExecutionMode,
    PermissionDeniedError,
    ToolSpec,
    ToolValidationError,
)
from framework.tools.executor import ToolExecutionEngine
from framework.tools.registry import ToolRegistry


class AddInput(BaseModel):
    a: int
    b: int


class AddOutput(BaseModel):
    sum: int


def test_secret_redactor_masks_keys_and_tokens() -> None:
    payload = {
        "api_key": "super-secret",
        "nested": {"headers": {"Authorization": "Bearer abc123xyz"}, "groq": "gsk_1234567890abcdef"},
        "log": "Sent Bearer abc123xyz",
        "safe": "hello",
    }
    cleaned = redact_payload(payload)
    assert cleaned["api_key"] == REDACTED
    assert cleaned["nested"]["headers"]["Authorization"] == REDACTED
    assert cleaned["nested"]["groq"] == REDACTED
    assert cleaned["log"] == f"Sent Bearer {REDACTED}"
    assert cleaned["safe"] == "hello"


async def test_tool_engine_validation_permissions_and_retries() -> None:
    registry = ToolRegistry()
    attempts = {"count": 0}

    async def flaky_add(args: AddInput) -> AddOutput:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient glitch")
        return AddOutput(sum=args.a + args.b)

    registry.register(
        ToolSpec(
            tool_id="math.add",
            name="Add",
            description="Add two integers",
            input_schema=AddInput,
            output_schema=AddOutput,
            required_permissions=["math:compute"],
            max_retries=1,
            retry_backoff_seconds=0.01,
            idempotent=True,
        ),
        flaky_add,
    )

    engine = ToolExecutionEngine(registry)

    with pytest.raises(PermissionDeniedError):
        await engine.invoke("math.add", {"a": 1, "b": 2}, granted_permissions=[])

    with pytest.raises(ToolValidationError):
        await engine.invoke("math.add", {"a": "bad"}, granted_permissions=["math:compute"])

    result = await engine.invoke(
        "math.add", {"a": 2, "b": 3}, granted_permissions=["math:compute"]
    )
    assert result.output.sum == 5
    assert result.attempts == 2


async def test_tool_engine_timeout() -> None:
    registry = ToolRegistry()

    async def slow_tool(_args: AddInput) -> AddOutput:
        await asyncio.sleep(0.2)
        return AddOutput(sum=0)

    registry.register(
        ToolSpec(
            tool_id="math.slow",
            name="Slow",
            description="Slow tool",
            input_schema=AddInput,
            output_schema=AddOutput,
            timeout_seconds=0.03,
            max_retries=0,
        ),
        slow_tool,
    )
    engine = ToolExecutionEngine(registry)
    with pytest.raises(Exception, match="failed after 1 attempt"):
        await engine.invoke("math.slow", {"a": 1, "b": 1})


async def test_budget_manager_multi_scope_and_reconcile() -> None:
    bm = BudgetManager(global_config=BudgetConfig(max_llm_calls=5, max_tokens=5000))
    bm.configure("session:s1", BudgetConfig(max_llm_calls=1, max_tokens=1000))

    await bm.reserve_llm(estimated_tokens=400, session_id="s1")
    await bm.reconcile_llm(estimated_tokens=400, actual_tokens=250, session_id="s1")
    assert bm.get_usage("session:s1").tokens == 250

    with pytest.raises(BudgetExceededError) as exc_info:
        await bm.reserve_llm(estimated_tokens=100, session_id="s1")
    assert exc_info.value.dimension == "max_llm_calls"


async def test_policy_engine_deterministic_first_and_escalation() -> None:
    bm = BudgetManager(global_config=BudgetConfig(max_llm_calls=1, max_tokens=1000))
    policy = ExecutionPolicyEngine(budget_manager=bm)

    # 1. Deterministic selected by default
    d1 = await policy.evaluate(
        TaskPolicyRequest(
            task_type="parse_html",
            deterministic_available=True,
            local_model_available=True,
            external_llm_available=True,
            confidence_score=0.95,
        )
    )
    assert d1.selected_mode == ExecutionMode.DETERMINISTIC
    assert d1.allowed is True

    # 2. Ambiguous -> escalates to local model first
    d2 = await policy.evaluate(
        TaskPolicyRequest(
            task_type="parse_html",
            deterministic_available=True,
            local_model_available=True,
            external_llm_available=True,
            ambiguous=True,
        )
    )
    assert d2.selected_mode == ExecutionMode.LOCAL_MODEL
    assert d2.allowed is True

    # 3. Reasoning required -> escalates to external LLM
    d3 = await policy.evaluate(
        TaskPolicyRequest(
            task_type="resolve_conflict",
            deterministic_available=True,
            local_model_available=True,
            external_llm_available=True,
            requires_reasoning=True,
        )
    )
    assert d3.selected_mode == ExecutionMode.EXTERNAL_LLM
    assert d3.allowed is True

    # 4. External LLM unavailable -> degraded, never silently faked
    d4 = await policy.evaluate(
        TaskPolicyRequest(
            task_type="resolve_conflict",
            deterministic_available=True,
            local_model_available=False,
            external_llm_available=False,
            requires_reasoning=True,
        )
    )
    assert d4.allowed is False
    assert d4.degraded is True
