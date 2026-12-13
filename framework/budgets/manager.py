"""Resource and reasoning budget enforcement across global, session, agent, and task scopes."""

import asyncio
from enum import Enum

from pydantic import BaseModel

from framework.tools.contracts import ExecutionMode


class BudgetScope(str, Enum):
    """Hierarchy of budget enforcement scopes."""

    GLOBAL = "global"
    SESSION = "session"
    AGENT = "agent"
    TASK = "task"


class BudgetExceededError(RuntimeError):
    """Raised when an operation would exceed a configured resource budget."""

    def __init__(self, scope: str, dimension: str, limit: float, current: float) -> None:
        super().__init__(
            f"Budget exceeded at {scope} for {dimension}: current={current}, limit={limit}"
        )
        self.scope = scope
        self.dimension = dimension
        self.limit = limit
        self.current = current


class BudgetConfig(BaseModel):
    """Configurable resource limits for a scope."""

    max_llm_calls: int | None = None
    max_tokens: int | None = None
    max_cost_usd: float | None = None
    max_tool_calls: int | None = None
    max_retries: int | None = None


class BudgetUsage(BaseModel):
    """Tracked resource consumption for a scope."""

    llm_calls: int = 0
    tokens: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0
    deterministic_calls: int = 0
    local_model_calls: int = 0
    external_llm_calls: int = 0
    retries: int = 0
    rate_limit_events: int = 0
    duration_seconds: float = 0.0


class BudgetManager:
    """Thread/async-safe multi-scope resource and reasoning budget manager."""

    def __init__(self, global_config: BudgetConfig | None = None) -> None:
        self._lock = asyncio.Lock()
        self._configs: dict[str, BudgetConfig] = {
            BudgetScope.GLOBAL.value: global_config or BudgetConfig()
        }
        self._usage: dict[str, BudgetUsage] = {BudgetScope.GLOBAL.value: BudgetUsage()}

    @staticmethod
    def _scope_keys(
        session_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
    ) -> list[str]:
        keys = [BudgetScope.GLOBAL.value]
        if session_id:
            keys.append(f"session:{session_id}")
        if agent_id:
            keys.append(f"agent:{agent_id}")
        if task_id:
            keys.append(f"task:{task_id}")
        return keys

    def configure(self, scope_key: str, config: BudgetConfig) -> None:
        """Set budget limits for a scope key (e.g., 'global', 'session:<id>')."""
        self._configs[scope_key] = config
        self._usage.setdefault(scope_key, BudgetUsage())

    def get_usage(self, scope_key: str = "global") -> BudgetUsage:
        """Return a snapshot of current usage for a scope."""
        return self._usage.get(scope_key, BudgetUsage()).model_copy()

    async def can_afford_llm(
        self,
        *,
        estimated_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        session_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
    ) -> tuple[bool, str | None]:
        """Check whether all active scopes can afford an external LLM call."""
        async with self._lock:
            for key in self._scope_keys(session_id, agent_id, task_id):
                cfg = self._configs.get(key)
                if cfg is None:
                    continue
                usage = self._usage.setdefault(key, BudgetUsage())
                if cfg.max_llm_calls is not None and usage.llm_calls + 1 > cfg.max_llm_calls:
                    return False, f"{key}:max_llm_calls"
                if cfg.max_tokens is not None and usage.tokens + estimated_tokens > cfg.max_tokens:
                    return False, f"{key}:max_tokens"
                if (
                    cfg.max_cost_usd is not None
                    and usage.cost_usd + estimated_cost_usd > cfg.max_cost_usd
                ):
                    return False, f"{key}:max_cost_usd"
            return True, None

    async def reserve_llm(
        self,
        *,
        estimated_tokens: int = 0,
        estimated_cost_usd: float = 0.0,
        session_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        """Atomically reserve LLM call & estimated token budget across all scopes."""
        async with self._lock:
            keys = self._scope_keys(session_id, agent_id, task_id)
            for key in keys:
                cfg = self._configs.get(key)
                if cfg is None:
                    continue
                usage = self._usage.setdefault(key, BudgetUsage())
                if cfg.max_llm_calls is not None and usage.llm_calls + 1 > cfg.max_llm_calls:
                    raise BudgetExceededError(key, "max_llm_calls", cfg.max_llm_calls, usage.llm_calls)
                if cfg.max_tokens is not None and usage.tokens + estimated_tokens > cfg.max_tokens:
                    raise BudgetExceededError(key, "max_tokens", cfg.max_tokens, usage.tokens)
                if (
                    cfg.max_cost_usd is not None
                    and usage.cost_usd + estimated_cost_usd > cfg.max_cost_usd
                ):
                    raise BudgetExceededError(key, "max_cost_usd", cfg.max_cost_usd, usage.cost_usd)

            for key in keys:
                usage = self._usage.setdefault(key, BudgetUsage())
                usage.llm_calls += 1
                usage.external_llm_calls += 1
                usage.tokens += estimated_tokens
                usage.cost_usd += estimated_cost_usd

    async def reconcile_llm(
        self,
        *,
        estimated_tokens: int,
        actual_tokens: int,
        estimated_cost_usd: float = 0.0,
        actual_cost_usd: float = 0.0,
        session_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        """Adjust reserved token and cost usage to match actual provider accounting."""
        delta_tokens = actual_tokens - estimated_tokens
        delta_cost = actual_cost_usd - estimated_cost_usd
        async with self._lock:
            for key in self._scope_keys(session_id, agent_id, task_id):
                usage = self._usage.setdefault(key, BudgetUsage())
                usage.tokens = max(0, usage.tokens + delta_tokens)
                usage.cost_usd = max(0.0, usage.cost_usd + delta_cost)

    async def record_tool_call(
        self,
        mode: ExecutionMode,
        *,
        duration_seconds: float = 0.0,
        session_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        """Record a tool execution and enforce max_tool_calls if configured."""
        async with self._lock:
            keys = self._scope_keys(session_id, agent_id, task_id)
            for key in keys:
                cfg = self._configs.get(key)
                usage = self._usage.setdefault(key, BudgetUsage())
                if cfg and cfg.max_tool_calls is not None and usage.tool_calls + 1 > cfg.max_tool_calls:
                    raise BudgetExceededError(
                        key, "max_tool_calls", cfg.max_tool_calls, usage.tool_calls
                    )
            for key in keys:
                usage = self._usage.setdefault(key, BudgetUsage())
                usage.tool_calls += 1
                usage.duration_seconds += duration_seconds
                if mode == ExecutionMode.DETERMINISTIC:
                    usage.deterministic_calls += 1
                elif mode == ExecutionMode.LOCAL_MODEL:
                    usage.local_model_calls += 1

    async def record_rate_limit(
        self,
        *,
        session_id: str | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        """Increment rate-limit event counters across active scopes."""
        async with self._lock:
            for key in self._scope_keys(session_id, agent_id, task_id):
                usage = self._usage.setdefault(key, BudgetUsage())
                usage.rate_limit_events += 1
