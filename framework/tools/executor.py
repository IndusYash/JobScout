"""Centralized tool invocation engine with validation, permissions, timeouts, and tracing."""

import asyncio
import time
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from framework.observability.tracer import TraceLogger
from framework.tools.contracts import (
    ApprovalRequiredError,
    PermissionDeniedError,
    ToolExecutionError,
    ToolInvocationResult,
    ToolValidationError,
)
from framework.tools.registry import ToolRegistry


class ToolExecutionEngine:
    """Executes registered tools with strict I/O validation, permissions, retries, and tracing."""

    def __init__(self, registry: ToolRegistry, tracer: TraceLogger | None = None) -> None:
        self.registry = registry
        self.tracer = tracer

    async def invoke(
        self,
        tool_id: str,
        raw_args: dict[str, Any],
        *,
        session_id: str | None = None,
        task_id: str | None = None,
        agent_id: str | None = None,
        granted_permissions: Iterable[str] = (),
        approved_tools: Iterable[str] = (),
    ) -> ToolInvocationResult:
        """Validate, authorize, execute, and trace a tool invocation."""
        entry = self.registry.get(tool_id)
        spec = entry.spec

        # 1. Permission check
        granted = set(granted_permissions)
        missing = [perm for perm in spec.required_permissions if perm not in granted]
        if missing:
            raise PermissionDeniedError(
                f"Tool '{tool_id}' missing permissions: {', '.join(missing)}"
            )

        # 2. Input schema validation
        try:
            validated_input = spec.input_schema.model_validate(raw_args)
        except ValidationError as exc:
            raise ToolValidationError(f"Invalid arguments for tool '{tool_id}': {exc}") from exc

        # 3. Human approval gate
        if spec.requires_approval and tool_id not in set(approved_tools):
            raise ApprovalRequiredError(
                tool_id=tool_id,
                action_type=spec.name,
                payload=validated_input.model_dump(mode="json"),
            )

        # 4. Execute with timeout & idempotency-aware retries
        max_attempts = (1 + spec.max_retries) if spec.idempotent else 1
        started = time.perf_counter()
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                raw_output = await asyncio.wait_for(
                    entry.handler(validated_input),
                    timeout=spec.timeout_seconds,
                )
                validated_output = (
                    raw_output
                    if isinstance(raw_output, spec.output_schema)
                    else spec.output_schema.model_validate(raw_output)
                )
                duration_ms = (time.perf_counter() - started) * 1000.0
                if self.tracer and session_id:
                    await self.tracer.record(
                        session_id,
                        "tool_invoked",
                        task_id=task_id,
                        agent_id=agent_id,
                        payload={
                            "tool_id": tool_id,
                            "execution_mode": spec.execution_mode.value,
                            "attempts": attempt,
                            "duration_ms": round(duration_ms, 2),
                            "input": validated_input.model_dump(mode="json"),
                            "output": validated_output.model_dump(mode="json"),
                        },
                        secret_fields=spec.secret_fields,
                    )
                return ToolInvocationResult(
                    tool_id=tool_id,
                    execution_mode=spec.execution_mode,
                    output=validated_output,
                    duration_ms=duration_ms,
                    attempts=attempt,
                )
            except ValidationError as exc:
                # Output validation failure is not retried as a transient error
                raise ToolValidationError(
                    f"Invalid output from tool '{tool_id}': {exc}"
                ) from exc
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                if attempt < max_attempts:
                    await asyncio.sleep(spec.retry_backoff_seconds * (2 ** (attempt - 1)))

        duration_ms = (time.perf_counter() - started) * 1000.0
        if self.tracer and session_id:
            await self.tracer.record(
                session_id,
                "tool_failed",
                task_id=task_id,
                agent_id=agent_id,
                payload={
                    "tool_id": tool_id,
                    "attempts": max_attempts,
                    "duration_ms": round(duration_ms, 2),
                    "error": str(last_error),
                    "input": validated_input.model_dump(mode="json"),
                },
                secret_fields=spec.secret_fields,
            )
        raise ToolExecutionError(
            f"Tool '{tool_id}' failed after {max_attempts} attempt(s): {last_error}"
        ) from last_error
