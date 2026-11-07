"""Agentic orchestration layer.

Each module here is one agent in the investigation. They communicate only
through the shared `InvestigationState` (see `nexus.workflow`), and none
of them is allowed to make the final decision alone: the math engine
decides, the LLM judges, and the supervisor fuses.

See `docs/agentic-orchestration-plan.md` §2 for the roster.
"""

from .critic import CriticVerdict, critic
from .judge import JudgeVerdict, judge

__all__ = ["judge", "JudgeVerdict", "critic", "CriticVerdict"]
