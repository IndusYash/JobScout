"""Provider-independent contracts for the Model Gateway."""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelMessage(BaseModel):
    """Single chat message passed to a model provider."""

    role: Literal["system", "user", "assistant", "tool"]
    content: str


class ModelRequest(BaseModel):
    """Provider-independent model generation request."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    messages: list[ModelMessage]
    capability_tier: Literal["fast", "reasoning"] = "fast"
    model_override: str | None = None
    response_schema: type[BaseModel] | None = None
    tools: list[dict[str, Any]] | None = None
    temperature: float = 0.1
    max_tokens: int = 1024
    timeout_seconds: float = 30.0
    estimated_tokens: int = 500


class ModelResponse(BaseModel):
    """Normalized response returned by any model provider."""

    provider: str
    model: str
    content: str
    parsed_output: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: float = 0.0


class ProviderError(RuntimeError):
    """Raised when a model provider fails or rate-limits a request."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        status_code: int | None = None,
        is_rate_limit: bool = False,
        retryable: bool = True,
    ) -> None:
        super().__init__(f"[{provider}] {message}")
        self.provider = provider
        self.status_code = status_code
        self.is_rate_limit = is_rate_limit
        self.retryable = retryable


class AllProvidersUnavailableError(RuntimeError):
    """Raised when no registered model provider can serve the request."""


class CircuitStateStr(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class ProviderHealth(BaseModel):
    """Live health and usage snapshot for a registered provider."""

    provider: str
    circuit_state: str
    total_requests: int = 0
    total_failures: int = 0
    rate_limit_events: int = 0
    last_error: str | None = None
