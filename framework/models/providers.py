"""Model provider implementations: Mock, Groq, OpenRouter, and Local HTTP."""

import json
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import ValidationError

from framework.models.contracts import ModelRequest, ModelResponse, ProviderError


class BaseModelProvider(ABC):
    """Abstract provider interface for the ModelGateway."""

    name: str

    @abstractmethod
    async def generate(self, request: ModelRequest) -> ModelResponse:
        """Execute a model generation request and return a normalized ModelResponse."""


def _validate_structured_content(
    provider_name: str, content: str, schema: type[Any] | None
) -> dict[str, Any] | None:
    if schema is None:
        return None
    try:
        raw = json.loads(content)
        validated = schema.model_validate(raw)
        return validated.model_dump(mode="json")
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ProviderError(
            provider_name,
            f"Invalid structured output: {exc}",
            retryable=True,
        ) from exc


class MockProvider(BaseModelProvider):
    """Deterministic mock provider for offline testing, replay, and benchmarks."""

    def __init__(
        self,
        name: str = "mock",
        responder: Callable[[ModelRequest], str | dict[str, Any] | Awaitable[str | dict[str, Any]]]
        | None = None,
        *,
        scripted_responses: list[str | dict[str, Any] | Exception] | None = None,
        model_name: str = "mock-deterministic-v1",
    ) -> None:
        self.name = name
        self._responder = responder
        self._scripted = list(scripted_responses or [])
        self._model_name = model_name

    async def generate(self, request: ModelRequest) -> ModelResponse:
        started = time.perf_counter()
        if self._scripted:
            item = self._scripted.pop(0)
            if isinstance(item, Exception):
                raise item
            raw_out = item
        elif self._responder is not None:
            res = self._responder(request)
            raw_out = await res if hasattr(res, "__await__") else res
        else:
            raw_out = json.dumps({"ok": True, "echo": request.messages[-1].content})

        content = raw_out if isinstance(raw_out, str) else json.dumps(raw_out)
        parsed = _validate_structured_content(self.name, content, request.response_schema)
        latency_ms = (time.perf_counter() - started) * 1000.0
        tokens_in = sum(max(1, len(m.content) // 4) for m in request.messages)
        tokens_out = max(1, len(content) // 4)
        return ModelResponse(
            provider=self.name,
            model=request.model_override or self._model_name,
            content=content,
            parsed_output=parsed,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
        )


class OpenAICompatibleProvider(BaseModelProvider):
    """Shared async HTTPX client for OpenAI-compatible chat completion APIs."""

    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str | None,
        default_models: dict[str, str],
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.default_models = default_models
        self.extra_headers = extra_headers or {}

    def _select_model(self, request: ModelRequest) -> str:
        if request.model_override:
            return request.model_override
        return self.default_models.get(request.capability_tier, next(iter(self.default_models.values())))

    async def generate(self, request: ModelRequest) -> ModelResponse:
        model = self._select_model(request)
        headers: dict[str, str] = {"Content-Type": "application/json", **self.extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.response_schema is not None:
            payload["response_format"] = {"type": "json_object"}
        if request.tools:
            payload["tools"] = request.tools

        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=request.timeout_seconds) as client:
                resp = await client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(self.name, f"Request timed out: {exc}", retryable=True) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(self.name, f"HTTP transport error: {exc}", retryable=True) from exc

        if resp.status_code == 429:
            raise ProviderError(
                self.name,
                f"Rate limited (429): {resp.text[:200]}",
                status_code=429,
                is_rate_limit=True,
                retryable=True,
            )
        if resp.status_code >= 500:
            raise ProviderError(
                self.name,
                f"Server error ({resp.status_code}): {resp.text[:200]}",
                status_code=resp.status_code,
                retryable=True,
            )
        if resp.status_code >= 400:
            raise ProviderError(
                self.name,
                f"Client error ({resp.status_code}): {resp.text[:200]}",
                status_code=resp.status_code,
                retryable=False,
            )

        data = resp.json()
        choice = data["choices"][0]["message"]
        content = choice.get("content") or ""
        tool_calls = choice.get("tool_calls") or []
        usage = data.get("usage") or {}
        parsed = _validate_structured_content(self.name, content, request.response_schema)
        latency_ms = (time.perf_counter() - started) * 1000.0

        return ModelResponse(
            provider=self.name,
            model=data.get("model", model),
            content=content,
            parsed_output=parsed,
            tool_calls=tool_calls,
            tokens_in=int(usage.get("prompt_tokens", 0)),
            tokens_out=int(usage.get("completion_tokens", 0)),
            latency_ms=latency_ms,
        )


class GroqProvider(OpenAICompatibleProvider):
    """Groq API provider."""

    def __init__(
        self,
        api_key: str,
        default_models: dict[str, str] | None = None,
    ) -> None:
        super().__init__(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key=api_key,
            default_models=default_models
            or {
                "fast": "llama-3.1-8b-instant",
                "reasoning": "llama-3.3-70b-versatile",
            },
        )


class OpenRouterProvider(OpenAICompatibleProvider):
    """OpenRouter API provider."""

    def __init__(
        self,
        api_key: str,
        default_models: dict[str, str] | None = None,
    ) -> None:
        super().__init__(
            name="openrouter",
            base_url="https://openrouter.ai/api/v1",
            api_key=api_key,
            default_models=default_models
            or {
                "fast": "meta-llama/llama-3.1-8b-instruct:free",
                "reasoning": "meta-llama/llama-3.3-70b-instruct:free",
            },
            extra_headers={"X-Title": "Agentic-Harness"},
        )


class LocalHttpProvider(OpenAICompatibleProvider):
    """Local inference adapter (Ollama / llama.cpp OpenAI-compatible endpoint)."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434/v1",
        default_models: dict[str, str] | None = None,
    ) -> None:
        super().__init__(
            name="local",
            base_url=base_url,
            api_key=None,
            default_models=default_models
            or {
                "fast": "qwen2.5:3b",
                "reasoning": "qwen2.5:7b",
            },
        )
