"""Contracts and exceptions for registered tools."""

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ExecutionMode(str, Enum):
    """Execution tier of a tool or policy decision."""

    DETERMINISTIC = "deterministic"
    LOCAL_MODEL = "local_model"
    EXTERNAL_LLM = "external_llm"
    BROWSER = "browser"


class ToolValidationError(ValueError):
    """Raised when tool input or output fails schema validation."""


class PermissionDeniedError(PermissionError):
    """Raised when the caller lacks required permissions to invoke a tool."""


class ApprovalRequiredError(RuntimeError):
    """Raised when a tool requires explicit human approval before execution."""

    def __init__(self, tool_id: str, action_type: str, payload: dict[str, Any]) -> None:
        super().__init__(f"Human approval required for tool '{tool_id}' ({action_type})")
        self.tool_id = tool_id
        self.action_type = action_type
        self.payload = payload


class ToolExecutionError(RuntimeError):
    """Raised when a tool fails after exhausting its retry policy."""


class ToolSpec(BaseModel):
    """Metadata and schema contract for a registered tool."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    tool_id: str
    name: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    execution_mode: ExecutionMode = ExecutionMode.DETERMINISTIC
    required_permissions: list[str] = Field(default_factory=list)
    requires_approval: bool = False
    timeout_seconds: float = 30.0
    max_retries: int = 2
    retry_backoff_seconds: float = 0.05
    idempotent: bool = True
    cost_weight: float = 0.0
    secret_fields: tuple[str, ...] = ()
    observability_tags: dict[str, str] = Field(default_factory=dict)


class ToolInvocationResult(BaseModel):
    """Structured outcome of a validated tool invocation."""

    tool_id: str
    execution_mode: ExecutionMode
    output: BaseModel
    duration_ms: float
    attempts: int
