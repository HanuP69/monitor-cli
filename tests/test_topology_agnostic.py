"""Topology-agnosticism: the engine reasons about *any* graph, unchanged.

The product claim is that NEXUS can latch onto any pipeline. The precise,
falsifiable form of that claim is:

    the same `diagnose()` call, with the same evidence *pattern*, produces
    the correct relative answer on any dependency graph — the demo fixture,
    a published 12-service graph, a published 15-service graph, and a
    published 14-service graph that contains a cycle — with no code change.

These tests are pure: no database, no Docker. They are the acceptance
criterion for Phase 0 of `docs/agentic-orchestration-plan.md`.

Two properties are checked on every graph:

* **Structural correctness** — given a diagnostic symptom on the cause and
  milder symptoms on everything that depends on it, the engine names the
  cause.
* **Renaming invariance** — with every component renamed to an opaque
  identifier, it still names the cause. A model that memorised names would
  collapse here; a model that reasons about structure does not.
"""

from __future__ import annotations

import pytest

from nexus.rcaeval import OB_TOPOLOGY, SS_TOPOLOGY, TT_TOPOLOGY
from nexus.topology import RegistryTopology, ServiceMeta, StaticTopology
from nexus.topology.fixtures import FIXTURE_TOPOLOGY
from nexus_core.engine import Evidence, diagnose, transitive_dependencies

# Graphs of increasing size and realism. TrainTicket (TT) is the important
# one: its published graph contains a cycle, which the engine must survive.
TOPOLOGIES = {
    "fixture": FIXTURE_TOPOLOGY,
    "ob": OB_TOPOLOGY,
    "ss": SS_TOPOLOGY,
    "tt": TT_TOPOLOGY,
}


def dependents(topology: dict[str, list[str]], root: str) -> set[str]:
    """Everything that (transitively) depends on `root`."""
    return {c for c in topology if root in transitive_dependencies(c, topology)}


def rename(topology: dict[str, list[str]]) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Every component renamed to an opaque identifier, order-stable."""
    mapping = {c: f"component-{i:02d}" for i, c in enumerate(sorted(topology))}
    renamed = {
        mapping[c]: [mapping[d] for d in deps]
        for c, deps in topology.items()
    }
    return renamed, mapping


def build_evidence(topology: dict[str, list[str]], root: str) -> list[Evidence]:
    """A diagnostic symptom on the cause, milder symptoms on its dependents."""
    evidence = [Evidence(
        kind="metric", component=root, source=root,
        observed_value=150.0, baseline_value=10.0, z=15.0,
        payload={"metric": "pool_wait_ms", "service": root},
    )]
    for component in dependents(topology, root):
        evidence.append(Evidence(
            kind="metric", component=component, source=component,
            observed_value=60.0, baseline_value=10.0, z=6.0,
            payload={"metric": "latency_ms", "service": component},
        ))
    return evidence


def roots_with_dependents(topology: dict[str, list[str]]) -> list[str]:
    return sorted(root for root in topology if dependents(topology, root))


# --------------------------------------------------------------------------
# Structural correctness on every graph
# --------------------------------------------------------------------------

@pytest.mark.parametrize("name", sorted(TOPOLOGIES))
def test_the_engine_names_the_cause_on_any_topology(name: str):
    topology = TOPOLOGIES[name]
    roots = roots_with_dependents(topology)
    assert roots, f"{name} has no component with a dependent"

    for root in roots:
        evidence = build_evidence(topology, root)
        # The incident is reported on a dependent — the component nearest the
        # edge that noticed the failure.
        reporting = sorted(dependents(topology, root))[0]
        verdict = diagnose(reporting, evidence, topology)
        assert verdict.root_cause == root, (
            f"{name}: cause should be {root!r}, got {verdict.root_cause!r} "
            f"(candidates {verdict.candidates})"
        )


@pytest.mark.parametrize("name", sorted(TOPOLOGIES))
def test_the_engine_is_invariant_to_renaming_on_any_topology(name: str):
    """The decisive anti-memorisation check, on real graphs."""
    topology = TOPOLOGIES[name]
    renamed, mapping = rename(topology)
    roots = roots_with_dependents(topology)

    for root in roots:
        evidence = build_evidence(renamed, mapping[root])
        reporting = sorted(dependents(renamed, mapping[root]))[0]
        verdict = diagnose(reporting, evidence, renamed)
        assert verdict.root_cause == mapping[root], (
            f"{name}: renamed cause should be {mapping[root]!r}, "
            f"got {verdict.root_cause!r}"
        )


# --------------------------------------------------------------------------
# Cycles
# --------------------------------------------------------------------------

def test_trainticket_topology_is_actually_cyclic():
    """The published TrainTicket graph is not a tree.

    This is why it matters: a tree-only engine would look correct on the
    fixture and the Online Boutique graph and then fail on real data.
    """
    back_edges = [
        (a, b)
        for a, deps in TT_TOPOLOGY.items()
        for b in deps
        if a in transitive_dependencies(b, TT_TOPOLOGY)
    ]
    assert back_edges, "TT is expected to contain a cycle; if this fails, pick another graph"


def test_transitive_dependencies_terminates_on_a_cycle():
    cycle = {"a": ["b"], "b": ["a"]}
    closure = transitive_dependencies("a", cycle)
    assert closure == {"a", "b"}
    assert transitive_dependencies("b", cycle) == {"a", "b"}


def test_transitive_dependencies_is_unchanged_on_an_acyclic_graph():
    """The cycle guard must not change behaviour on a tree."""
    chain = {"a": ["b"], "b": ["c"], "c": []}
    assert transitive_dependencies("a", chain) == {"b", "c"}
    assert transitive_dependencies("b", chain) == {"c"}
    assert transitive_dependencies("c", chain) == set()


# --------------------------------------------------------------------------
# The provider contract
# --------------------------------------------------------------------------

def test_static_topology_round_trips_a_graph():
    provider = StaticTopology(FIXTURE_TOPOLOGY)
    assert provider.get_topology() == FIXTURE_TOPOLOGY
    assert {s.id for s in provider.get_services()} == set(FIXTURE_TOPOLOGY)
    assert provider.get_service("payment-service").dependencies == ["redis", "postgres"]
    assert provider.get_service("does-not-exist") is None
    assert provider.provenance == "STATIC"


def test_static_topology_does_not_alias_the_caller_graph():
    source = {"a": ["b"], "b": []}
    provider = StaticTopology(source)
    source["a"].append("c")
    assert provider.get_topology()["a"] == ["b"], "the provider must defensively copy"


def test_registry_topology_reads_services_meta():
    """The registry provider exposes the same contract as the static one."""
    from nexus import db

    class _Conn:  # pragma: no cover - duck-typed stand-in
        pass

    rows = [
        {"id": "payment-service", "name": "Payment", "type": "service",
         "status": "HEALTHY", "dependencies": ["redis", "postgres"]},
        {"id": "redis", "name": "Redis", "type": "datastore",
         "status": "HEALTHY", "dependencies": []},
    ]
    original = db.fetch_all
    db.fetch_all = lambda conn, query: rows
    try:
        provider = RegistryTopology(conn=_Conn())
        topo = provider.get_topology()
        assert topo == {"payment-service": ["redis", "postgres"], "redis": []}
        assert provider.get_service("redis").type == "datastore"
        assert provider.provenance == "REGISTRY"
    finally:
        db.fetch_all = original


def test_service_meta_defaults_name_to_id():
    assert ServiceMeta(id="redis").name == "redis"
    assert ServiceMeta(id="redis", name="Redis").name == "Redis"
