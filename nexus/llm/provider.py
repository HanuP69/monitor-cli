"""LLM provider interface + implementations.

## The contract

`complete(prompt, *, system=None, temperature=0.0, max_tokens=...) -> str`

That is the only method the Judge needs. Everything else — model name,
endpoint, API key, retry policy — is the provider's business.

## Implementations

* `MockLLMProvider` — deterministic, returns a configurable response. Used
  in tests and in shadow mode when no model is configured. It never calls
  the network.
* `OpenAIProvider`, `AnthropicProvider`, `OllamaProvider` — thin wrappers
  around the installed SDKs. They are only constructed when the relevant
  environment variable is set, so a deployment with no LLM runs math-only
  without erroring at import time.
"""

from __future__ import annotations

import json
import os
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "LLMProvider",
    "MockLLMProvider",
    "OpenAIProvider",
    "AnthropicProvider",
    "OllamaProvider",
    "get_default_llm_provider",
]


@runtime_checkable
class LLMProvider(Protocol):
    """Anything that can turn a prompt into a completion."""

    name: str

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> str:
        ...


class MockLLMProvider:
    """A deterministic provider for tests and shadow mode.

    `response` may be a string (returned verbatim) or a callable that
    receives the prompt and returns a string. The mock records every prompt
    it is given, so a test can assert *what* the Judge asked.
    """

    name = "mock"

    def __init__(self, response: Any = None) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def complete(self, prompt, *, system=None, temperature=0.0, max_tokens=1024):
        self.calls.append({"prompt": prompt, "system": system, "temperature": temperature})
        if callable(self.response):
            return self.response(prompt, system=system)
        if self.response is not None:
            return self.response
        return "{}"


class OpenAIProvider:
    name = "openai"

    def __init__(self, model: str | None = None, api_key: str | None = None) -> None:
        import openai

        self._client = openai.OpenAI(api_key=api_key or os.environ.get("OPENAI_API_KEY"))
        self.model = model or os.environ.get("NEXUS_OPENAI_MODEL", "gpt-4o-mini")

    def complete(self, prompt, *, system=None, temperature=0.0, max_tokens=1024):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        result = self._client.chat.completions.create(
            model=self.model, messages=messages, temperature=temperature, max_tokens=max_tokens
        )
        return result.choices[0].message.content or ""


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str | None = None, api_key: str | None = None) -> None:
        import anthropic

        self._client = anthropic.Anthropic(api_key=api_key or os.environ.get("ANTHROPIC_API_KEY"))
        self.model = model or os.environ.get("NEXUS_ANTHROPIC_MODEL", "claude-3-5-haiku-latest")

    def complete(self, prompt, *, system=None, temperature=0.0, max_tokens=1024):
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            kwargs["system"] = system
        result = self._client.messages.create(**kwargs)
        return "".join(block.text for block in result.content if getattr(block, "text", None))


class OllamaProvider:
    name = "ollama"

    def __init__(self, model: str | None = None, host: str | None = None) -> None:
        import ollama

        self._client = ollama.Client(host=host or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434"))
        self.model = model or os.environ.get("NEXUS_OLLAMA_MODEL", "llama3.1")

    def complete(self, prompt, *, system=None, temperature=0.0, max_tokens=1024):
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        result = self._client.chat(model=self.model, messages=messages, options={"temperature": temperature})
        return result["message"]["content"]


def get_default_llm_provider() -> LLMProvider:
    """Pick a provider from the environment, or a mock if none is configured.

    Order: explicit NEXUS_LLM_PROVIDER, then Anthropic/OpenAI/Ollama if
    their keys are present, then the mock. A deployment with no LLM
    therefore runs math-only without erroring.
    """
    choice = os.environ.get("NEXUS_LLM_PROVIDER", "").strip().lower()
    if choice == "openai":
        return OpenAIProvider()
    if choice == "anthropic":
        return AnthropicProvider()
    if choice == "ollama":
        return OllamaProvider()
    if choice == "mock":
        return MockLLMProvider()
    if os.environ.get("ANTHROPIC_API_KEY"):
        return AnthropicProvider()
    if os.environ.get("OPENAI_API_KEY"):
        return OpenAIProvider()
    # Ollama is local and keyless; only try it if explicitly reachable.
    if os.environ.get("OLLAMA_HOST"):
        return OllamaProvider()
    return MockLLMProvider()