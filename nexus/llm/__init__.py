"""LLM provider abstraction.

The diagnosis decision is never made by an LLM alone (see the design
principle in `docs/agentic-orchestration-plan.md`). The LLM is a *judge*:
it scores a hypothesis space it did not create, and its output is fused
with the mathematical posterior in log space.

This package hides which model is behind that judge, so the rest of the
system can run in shadow mode with a deterministic mock, in production
with a real model, or with no model at all (math-only) — without code
changes.
"""

from .provider import (
    LLMProvider,
    MockLLMProvider,
    get_default_llm_provider,
)

__all__ = ["LLMProvider", "MockLLMProvider", "get_default_llm_provider"]
