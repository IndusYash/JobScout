"""Provider-independent ModelGateway with circuit breakers, retries, budgets, and fallback."""

import asyncio
from dataclasses import dataclass, field

from framework.budgets.manager import BudgetManager
from framework.models.circuit_breaker import CircuitBreaker
from framework.models.contracts import (
    AllProvidersUnavailableError,
    ModelRequest,
    ModelResponse,
    ProviderError,
    ProviderHealth,
)
from framework.models.providers import BaseModelProvider
from framework.observability.tracer import TraceLogger


@dataclass
class _ProviderSlot:
    provider: BaseModelProvider
    breaker: CircuitBreaker
    total_requests: int = 0
    total_failures: int = 0
    rate_limit_events: int = 0
    last_error: str | None = None


@dataclass
class ModelGateway:
    """Routes model requests across registered providers with resilience and budget tracking."""

    budget_manager: BudgetManager | None = None
    tracer: TraceLogger | None = None
    max_retries_per_provider: int = 1
    retry_backoff_seconds: float = 0.05
    failure_threshold: int = 3
    recovery_timeout_seconds: float = 30.0
    _slots: list[_ProviderSlot] = field(default_factory=list, init=False)

    def register_provider(self, provider: BaseModelProvider) -> None:
        """Register a model provider in fallback priority order."""
        self._slots.append(
            _ProviderSlot(
                provider=provider,
                breaker=CircuitBreaker(
                    failure_threshold=self.failure_threshold,
                    recovery_timeout_seconds=self.recovery_timeout_seconds,
                ),
            )
        )

    def has_available_provider(self) -> bool:
        """Return True if at least one provider has a non-OPEN circuit breaker."""
        return any(slot.breaker.allow_request() for slot in self._slots)

    def health_report(self) -> list[ProviderHealth]:
        """Return health & circuit breaker status for all registered providers."""
        return [
            ProviderHealth(
                provider=slot.provider.name,
                circuit_state=slot.breaker.state.value,
                total_requests=slot.total_requests,
                total_failures=slot.total_failures,
                rate_limit_events=slot.rate_limit_events,
                last_error=slot.last_error,
            )
            for slot in self._slots
        ]

    async def generate(
        self,
        request: ModelRequest,
        *,
        session_id: str | None = None,
        task_id: str | None = None,
        agent_id: str | None = None,
    ) -> ModelResponse:
        """Execute a model request with budget reservation, retries, and provider fallback."""
        if not self._slots:
            raise AllProvidersUnavailableError("No model providers registered in ModelGateway.")

        if self.budget_manager is not None:
            await self.budget_manager.reserve_llm(
                estimated_tokens=request.estimated_tokens,
                session_id=session_id,
                agent_id=agent_id,
                task_id=task_id,
            )

        errors: list[str] = []
        for idx, slot in enumerate(self._slots):
            if not slot.breaker.allow_request():
                errors.append(f"{slot.provider.name}: circuit OPEN")
                continue

            resp = await self._try_slot(
                slot, request, session_id=session_id, task_id=task_id, agent_id=agent_id
            )
            if resp is not None:
                if self.budget_manager is not None:
                    actual_tokens = resp.tokens_in + resp.tokens_out
                    await self.budget_manager.reconcile_llm(
                        estimated_tokens=request.estimated_tokens,
                        actual_tokens=actual_tokens,
                        actual_cost_usd=resp.cost_usd,
                        session_id=session_id,
                        agent_id=agent_id,
                        task_id=task_id,
                    )
                if self.tracer and session_id:
                    await self.tracer.record(
                        session_id,
                        "model_called",
                        task_id=task_id,
                        agent_id=agent_id,
                        payload={
                            "provider": resp.provider,
                            "model": resp.model,
                            "tokens_in": resp.tokens_in,
                            "tokens_out": resp.tokens_out,
                            "latency_ms": round(resp.latency_ms, 2),
                            "fallback_index": idx,
                        },
                    )
                return resp

            errors.append(f"{slot.provider.name}: {slot.last_error}")

        # Reconcile reserved tokens to 0 since no provider succeeded
        if self.budget_manager is not None:
            await self.budget_manager.reconcile_llm(
                estimated_tokens=request.estimated_tokens,
                actual_tokens=0,
                session_id=session_id,
                agent_id=agent_id,
                task_id=task_id,
            )

        raise AllProvidersUnavailableError(
            "All model providers failed or are unavailable: " + "; ".join(errors)
        )

    async def _try_slot(
        self,
        slot: _ProviderSlot,
        request: ModelRequest,
        *,
        session_id: str | None,
        task_id: str | None,
        agent_id: str | None,
    ) -> ModelResponse | None:
        attempts = 1 + self.max_retries_per_provider
        for attempt in range(1, attempts + 1):
            slot.total_requests += 1
            try:
                response = await slot.provider.generate(request)
                slot.breaker.record_success()
                return response
            except ProviderError as exc:
                slot.total_failures += 1
                slot.last_error = str(exc)
                if exc.is_rate_limit:
                    slot.rate_limit_events += 1
                    if self.budget_manager is not None:
                        await self.budget_manager.record_rate_limit(
                            session_id=session_id, agent_id=agent_id, task_id=task_id
                        )
                slot.breaker.record_failure()
                if not exc.retryable or not slot.breaker.allow_request() or attempt >= attempts:
                    break
                await asyncio.sleep(self.retry_backoff_seconds * (2 ** (attempt - 1)))
        return None
