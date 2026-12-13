"""Deterministic-first execution policy engine with budget- and availability-aware escalation."""

from pydantic import BaseModel

from framework.budgets.manager import BudgetManager
from framework.observability.tracer import TraceLogger
from framework.tools.contracts import ExecutionMode


class TaskPolicyRequest(BaseModel):
    """Inputs evaluated by the policy engine to choose an execution tier."""

    task_type: str
    session_id: str | None = None
    agent_id: str | None = None
    task_id: str | None = None
    deterministic_available: bool = True
    local_model_available: bool = False
    external_llm_available: bool = False
    ambiguous: bool = False
    confidence_score: float | None = None
    confidence_threshold: float = 0.7
    requires_reasoning: bool = False
    requires_approval: bool = False
    estimated_tokens: int = 1000
    estimated_cost_usd: float = 0.0


class PolicyDecision(BaseModel):
    """Structured decision explaining which execution tier was selected and why."""

    selected_mode: ExecutionMode
    allowed: bool
    requires_approval: bool = False
    degraded: bool = False
    reason: str


class ExecutionPolicyEngine:
    """Determines whether a task executes deterministically, locally, via LLM, or needs approval."""

    def __init__(
        self,
        budget_manager: BudgetManager | None = None,
        tracer: TraceLogger | None = None,
    ) -> None:
        self.budget_manager = budget_manager
        self.tracer = tracer

    async def evaluate(self, req: TaskPolicyRequest) -> PolicyDecision:
        """Select the lowest-cost reliable execution mode, escalating only when necessary."""
        decision = await self._decide(req)
        if self.tracer and req.session_id:
            await self.tracer.record(
                req.session_id,
                "policy_decision",
                task_id=req.task_id,
                agent_id=req.agent_id,
                payload=decision.model_dump(mode="json"),
            )
        return decision

    async def _decide(self, req: TaskPolicyRequest) -> PolicyDecision:
        low_confidence = (
            req.confidence_score is not None and req.confidence_score < req.confidence_threshold
        )
        needs_escalation = req.requires_reasoning or req.ambiguous or low_confidence

        # Tier 1: Deterministic first when reliable
        if req.deterministic_available and not needs_escalation:
            return PolicyDecision(
                selected_mode=ExecutionMode.DETERMINISTIC,
                allowed=True,
                requires_approval=req.requires_approval,
                reason="Deterministic execution is available and meets confidence requirements.",
            )

        # Tier 2: Escalate to local model if available (skipping external LLM unless required)
        if req.local_model_available and not req.requires_reasoning:
            return PolicyDecision(
                selected_mode=ExecutionMode.LOCAL_MODEL,
                allowed=True,
                requires_approval=req.requires_approval,
                reason="Escalated to local model due to ambiguity or low deterministic confidence.",
            )

        # Tier 3: Escalate to external LLM if available and within budget
        if req.external_llm_available:
            if self.budget_manager is not None:
                affordable, limit_reason = await self.budget_manager.can_afford_llm(
                    estimated_tokens=req.estimated_tokens,
                    estimated_cost_usd=req.estimated_cost_usd,
                    session_id=req.session_id,
                    agent_id=req.agent_id,
                    task_id=req.task_id,
                )
                if not affordable:
                    return PolicyDecision(
                        selected_mode=ExecutionMode.EXTERNAL_LLM,
                        allowed=False,
                        degraded=True,
                        requires_approval=req.requires_approval,
                        reason=f"External LLM escalation blocked by budget limit ({limit_reason}).",
                    )
            return PolicyDecision(
                selected_mode=ExecutionMode.EXTERNAL_LLM,
                allowed=True,
                requires_approval=req.requires_approval,
                reason="Escalated to external LLM for reasoning/ambiguity resolution.",
            )

        # Fallback: Never silently substitute an unreliable deterministic result for reasoning
        return PolicyDecision(
            selected_mode=ExecutionMode.EXTERNAL_LLM,
            allowed=False,
            degraded=True,
            requires_approval=req.requires_approval,
            reason="Reasoning escalation required, but no local or external LLM provider is available.",
        )
