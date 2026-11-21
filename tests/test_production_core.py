from __future__ import annotations

import time
import pytest

from nexus.os_core.bankers_algorithm import BankersAlgorithm
from nexus.os_core.readers_writers import ReadWriteLock
from nexus.os_core.producer_consumer import BoundedBuffer
from nexus.db_core.cache_aside import CacheAside
from nexus.patterns.command import RestartPodCommand, RemediationInvoker
from nexus.patterns.strategy import DiagnosisContext, BayesianDiagnosisStrategy, RuleBasedDiagnosisStrategy


def test_bankers_algorithm_safety_and_refusal():
    banker = BankersAlgorithm(
        available=[3, 3, 2],
        max_demand=[[7, 5, 3], [3, 2, 2], [9, 0, 2], [2, 2, 2], [4, 3, 3]],
        allocation=[[0, 1, 0], [2, 0, 0], [3, 0, 2], [2, 1, 1], [0, 0, 2]],
    )
    assert banker.is_safe() is True
    seq = banker.safe_sequence()
    assert seq is not None and len(seq) == 5

    # Request that exceeds available must be refused
    assert banker.request_resources(0, [4, 4, 4]) is False


def test_readers_writers_lock():
    lock = ReadWriteLock()
    assert lock.writer_active is False
    with lock.read():
        assert lock.readers == 1
    assert lock.readers == 0

    with lock.write():
        assert lock.writer_active is True
    assert lock.writer_active is False


def test_bounded_buffer():
    buf = BoundedBuffer(capacity=2)
    assert buf.try_get() is None
    assert buf.put("a") is True
    assert buf.put("b") is True
    assert buf.put("c", timeout=0.01) is False
    assert buf.try_get() == "a"
    assert buf.get() == "b"


def test_cache_aside_caching_and_invalidation():
    cache = CacheAside(ttl=60)
    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        return {"data": 42}

    assert cache.get("k", loader=loader) == {"data": 42}
    assert calls["n"] == 1
    assert cache.get("k") == {"data": 42}
    assert calls["n"] == 1

    cache.invalidate("k")
    assert cache.get("k") is None


def test_remediation_command_and_undo():
    invoker = RemediationInvoker()
    cmd = RestartPodCommand(service="order-service")
    result = invoker.execute(cmd)
    assert result["ok"] is True
    assert len(invoker.list_history()) == 1

    undo = invoker.undo_last()
    assert undo["ok"] is True
    assert invoker.list_history() == []


def test_diagnosis_strategy_context():
    ctx = DiagnosisContext(BayesianDiagnosisStrategy())
    assert ctx.strategy.name == "bayesian"
    ctx.set_strategy(RuleBasedDiagnosisStrategy())
    assert ctx.strategy.name == "rule_based"
    result = ctx.diagnose(service="payment-service", symptoms=[], logs=[])
    assert "rootCause" in result or "root_cause" in result
