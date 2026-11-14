from nexus.db_core.cache_aside import CacheAside
from nexus.db_core.concurrency import TwoPhaseLocking, StrictTwoPhaseLocking, LockMode
from nexus.db_core.indexing import IndexDefinition, BPlusTreeIndex, explain_analyze
from nexus.db_core.schema_models import NORMALIZATION_PROOFS, normalization_report
from nexus.db_core.transactions import IsolationLevel, TransactionManager


def test_cache_aside_hit_miss_invalidation():
    cache = CacheAside(ttl=60)
    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        return {"id": 1, "value": "v"}

    assert cache.get("k", loader=loader) == {"id": 1, "value": "v"}
    assert calls["n"] == 1
    # Second read is a cache hit.
    assert cache.get("k") == {"id": 1, "value": "v"}
    assert cache.hits >= 1

    cache.invalidate("k")
    assert cache.get("k") is None
    assert cache.get("k", loader=loader) == {"id": 1, "value": "v"}
    assert calls["n"] == 2


def test_two_phase_locking_phases():
    tpl = StrictTwoPhaseLocking()
    assert tpl.growing_phase is True
    tpl.acquire("incident:1", LockMode.EXCLUSIVE)
    tpl.begin_shrinking()
    assert tpl.growing_phase is False
    try:
        tpl.acquire("incident:2", LockMode.SHARED)
        acquired = False
    except RuntimeError:
        acquired = True
    assert acquired
    tpl.release_all()


def test_index_definition_and_btree():
    idx = IndexDefinition("idx_test", "incidents", ("service", "created_at"))
    assert "CREATE INDEX" in idx.create_sql()
    tree = BPlusTreeIndex("idx_test", "incidents", ("service",), fanout=10)
    assert tree.estimated_page_accesses(1000) >= 1


def test_normalization_proofs_present():
    assert set(NORMALIZATION_PROOFS.keys()) == {"1NF", "2NF", "3NF", "BCNF"}
    report = normalization_report()
    assert "normalization" in report


def test_transactions_isolation_levels():
    assert IsolationLevel.SERIALIZABLE.value == "SERIALIZABLE"
    tm = TransactionManager(isolation_level=IsolationLevel.READ_COMMITTED)
    assert tm.isolation_level == IsolationLevel.READ_COMMITTED


def test_explain_analyze_handles_none_conn():
    assert explain_analyze(None, "SELECT 1") == ""
