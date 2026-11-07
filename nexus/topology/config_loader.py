"""Loading a pipeline description from `nexus.config.json`.

The config file is the format the inherited stack used to describe its
topology (a list of nodes and a list of `from -> to` edges). This module
turns that into the `{component: [dependencies]}` shape the engine and the
providers consume, so an existing deployment can be onboarded by pointing
NEXUS at its config file instead of re-describing the graph.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .provider import StaticTopology, TopologyProvider

__all__ = ["load_config", "config_to_topology", "topology_from_config"]


def load_config(path: Any) -> dict[str, Any]:
    path = Path(path)
    return json.loads(path.read_text(encoding="utf-8"))


def config_to_topology(config: dict[str, Any]) -> dict[str, list[str]]:
    """`{from: [to, ...]}`? No — the config edges are `from -> to` meaning
    `from` depends on `to` (matches the registry convention). Build the
    adjacency list accordingly."""
    topology: dict[str, list[str]] = {}

    for node in config.get("nodes", []) or []:
        nid = node.get("id") if isinstance(node, dict) else None
        if nid:
            topology.setdefault(nid, [])

    for edge in config.get("topology", []) or []:
        if not isinstance(edge, dict):
            continue
        src = edge.get("from")
        dst = edge.get("to")
        if not src or not dst:
            continue
        topology.setdefault(src, [])
        topology.setdefault(dst, [])
        if dst not in topology[src]:
            topology[src].append(dst)

    # Allow a compact `dependencies` form too.
    for node in config.get("nodes", []) or []:
        if not isinstance(node, dict):
            continue
        nid = node.get("id")
        deps = node.get("dependencies")
        if nid and isinstance(deps, list):
            topology.setdefault(nid, [])
            for d in deps:
                if d not in topology[nid]:
                    topology[nid].append(d)

    return topology


def topology_from_config(path: Any) -> TopologyProvider:
    config = load_config(path)
    topology = config_to_topology(config)
    return StaticTopology(topology, provenance="CONFIG")