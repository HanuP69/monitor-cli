"""Runtime configuration.

Every setting is read from the environment with a sensible local default, so
that `nexus up` works on a clean clone with no `.env` file. There is no
config file format to learn and no precedence rules beyond
"environment beats default".
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path | None = None) -> None:
    """Load a ``.env`` file into ``os.environ`` if one is present.

    A deliberately small loader rather than a dependency. Real environment
    variables always win, and an existing value is never overwritten — so
    ``NEXUS_REDIS_URL=... inline`` still takes precedence over the file.
    """
    env_path = path or (_REPO_ROOT / ".env")
    if not env_path.exists():
        return
    try:
        content = env_path.read_text(encoding="utf-8")
    except OSError:
        return
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable snapshot of the runtime configuration."""

    # --- storage -----------------------------------------------------------
    database_url: str = field(
        default_factory=lambda: _env(
            "NEXUS_DATABASE_URL",
            "postgresql://nexus:nexus@localhost:5432/nexus",
        )
    )
    redis_url: str = field(
        default_factory=lambda: _env("NEXUS_REDIS_URL", "redis://localhost:6379/0")
    )

    # --- auth --------------------------------------------------------------
    session_ttl_seconds: int = field(
        default_factory=lambda: _env_int("NEXUS_SESSION_TTL", 86400)
    )
    scrypt_n: int = field(default_factory=lambda: _env_int("NEXUS_SCRYPT_N", 16384))
    scrypt_r: int = field(default_factory=lambda: _env_int("NEXUS_SCRYPT_R", 8))
    scrypt_p: int = field(default_factory=lambda: _env_int("NEXUS_SCRYPT_P", 1))
    scrypt_keylen: int = field(default_factory=lambda: _env_int("NEXUS_SCRYPT_KEYLEN", 64))

    # --- api ---------------------------------------------------------------
    api_host: str = field(default_factory=lambda: _env("NEXUS_API_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: _env_int("NEXUS_API_PORT", 8000))

    # A service-level token. The monitoring daemon uses it to raise incidents
    # without an operator session. It carries OPERATOR authority and nothing
    # more, and it is scoped to the sandbox.
    service_token: str | None = field(
        default_factory=lambda: _env("NEXUS_SERVICE_TOKEN", "") or None
    )

    # --- streams / workers -------------------------------------------------
    job_stream: str = field(default_factory=lambda: _env("NEXUS_JOB_STREAM", "nexus:jobs"))
    dlq_stream: str = field(default_factory=lambda: _env("NEXUS_DLQ_STREAM", "nexus:jobs:dlq"))
    consumer_group: str = field(
        default_factory=lambda: _env("NEXUS_CONSUMER_GROUP", "nexus-investigators")
    )
    worker_name: str = field(
        default_factory=lambda: _env("NEXUS_WORKER_NAME", "worker-1")
    )
    lease_seconds: int = field(default_factory=lambda: _env_int("NEXUS_LEASE_SECONDS", 30))
    # How long a message must sit unacknowledged before another worker may
    # reclaim it. This is the idle timeout that makes a dead worker's
    # message recoverable.
    claim_idle_ms: int = field(default_factory=lambda: _env_int("NEXUS_CLAIM_IDLE_MS", 10000))

    # --- scope -------------------------------------------------------------
    # The sandbox boundary. There is no production execution path in this
    # codebase, and `NEXUS_ENVIRONMENT=production` removes actions rather
    # than enabling them.
    environment: str = field(default_factory=lambda: _env("NEXUS_ENVIRONMENT", "local"))
    sandbox_environments: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            _env("NEXUS_SANDBOX_ENVIRONMENTS", "local,sandbox,dev,test").split(",")
        )
    )
    sandbox_container_prefixes: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            _env("NEXUS_SANDBOX_CONTAINER_PREFIXES", "nexus-").split(",")
        )
    )

    # --- chaos -------------------------------------------------------------
    # Deliberate failure injection. Used to prove that the recovery paths
    # work, rather than asserting that they would.
    chaos_crash_after_read: bool = field(
        default_factory=lambda: _env_bool("NEXUS_CHAOS_CRASH_AFTER_READ", False)
    )
    chaos_crash_after_persist: bool = field(
        default_factory=lambda: _env_bool("NEXUS_CHAOS_CRASH_AFTER_PERSIST", False)
    )

    # --- observability -----------------------------------------------------
    log_level: str = field(default_factory=lambda: _env("NEXUS_LOG_LEVEL", "INFO"))
    span_buffer_size: int = field(
        default_factory=lambda: _env_int("NEXUS_SPAN_BUFFER_SIZE", 512)
    )

    # --- feature flags -----------------------------------------------------
    pgvector_required: bool = field(
        default_factory=lambda: _env_bool("NEXUS_PGVECTOR_REQUIRED", False)
    )

    # --- agentic orchestration --------------------------------------------
    # shadow: run the LLM Judge and log fusion, but math still decides.
    # active: fused posterior decides (Judge can force gather_more/abstain).
    # off:    math only, no LLM calls.
    judge_mode: str = field(
        default_factory=lambda: _env("NEXUS_JUDGE_MODE", "shadow")
    )
    judge_alpha: float = field(
        default_factory=lambda: float(_env("NEXUS_JUDGE_ALPHA", "0.70"))
    )


def get_settings() -> Settings:
    """Return the current settings.

    Read fresh on every call so that a process which changes its environment
    (the CLI, the test suite) sees the change.
    """
    return Settings()
