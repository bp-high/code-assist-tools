"""Code-graph snapshot reader + eval-task generation.

Palate consumes a graph *snapshot* — `{"nodes": [{id,kind,name,attrs}], "edges":
[{src,dst,kind,attrs}]}` — which is exactly what Cartograph's `cartograph build` /
`cartograph index` emit, and what any indexer can produce. CodeGraph exposes
`.snapshot()` so the rest of Palate is backend-agnostic: a CodeGraph and a Cartograph
store are interchangeable (both are duck-typed on `.snapshot()`).

`tasks_from_snapshot` generates the eval tasks Palate optimizes against — for each
node, the structurally-relevant neighbourhood its gold solution would touch. The graph
is the answer key, so no human labels are needed. (This mirrors Cartograph's retrieval
benchmark; vendored here to keep Palate standalone.)"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from .tokens import tokenize

SEARCHABLE = {"Symbol", "Endpoint", "Service", "Message", "DataStore", "Topic"}

# Edge kinds that make a neighbour "relevant context" for understanding/editing a node.
_RELEVANT = {
    "Symbol": {"CALLS", "IMPLEMENTS", "READS", "WRITES"},
    "Service": {"EXPOSES", "CONSUMES", "DEPENDS_ON", "OBSERVED_DEPENDS_ON",
                "READS", "WRITES", "PRODUCES", "SUBSCRIBES"},
    "Endpoint": {"ACCEPTS", "RETURNS", "EXPOSES", "CONSUMES"},
    "Message": {"ACCEPTS", "RETURNS"},
    "DataStore": {"READS", "WRITES"},
    "Topic": {"PRODUCES", "SUBSCRIBES"},
}


class CodeGraph:
    """A code-graph snapshot. Load one from any tool's output."""

    def __init__(self, nodes: list, edges: list):
        self._nodes = list(nodes)
        self._edges = list(edges)

    @classmethod
    def load(cls, path: str) -> "CodeGraph":
        with open(path) as fh:
            data = json.load(fh)
        return cls(data.get("nodes", []), data.get("edges", []))

    def snapshot(self) -> dict:
        return {"nodes": self._nodes, "edges": self._edges}

    def stats(self) -> dict:
        return {"nodes": len(self._nodes), "edges": len(self._edges)}


@dataclass
class Task:
    query: str
    gold: frozenset = field(default_factory=frozenset)   # node ids a solution touches


def _describe(n: dict) -> str:
    a = n.get("attrs", {}) or {}
    hint = {"DataStore": a.get("engine", "store"), "Topic": a.get("engine", "topic"),
            "Endpoint": "endpoint rpc", "Service": "service", "Message": "message",
            "Symbol": a.get("kind", "")}.get(n["kind"], "")
    return " ".join(tokenize(n["name"]) + tokenize(hint))


def tasks_from_snapshot(snap: dict, max_items: int = 50) -> list:
    """One task per node: its description + the gold set of structurally relevant
    neighbours. Only nodes with >=2 relevant neighbours (discriminative)."""
    nodes = {n["id"]: n for n in snap["nodes"]}
    out_e: dict = {}
    in_e: dict = {}
    for e in snap["edges"]:
        out_e.setdefault(e["src"], []).append(e)
        in_e.setdefault(e["dst"], []).append(e)

    tasks: list = []
    for nid in sorted(nodes):
        n = nodes[nid]
        if n["kind"] not in SEARCHABLE:
            continue
        relevant = _RELEVANT.get(n["kind"], set())
        gold = {nid}
        for e in out_e.get(nid, []):
            if e["kind"] in relevant and nodes.get(e["dst"], {}).get("kind") in SEARCHABLE:
                gold.add(e["dst"])
        for e in in_e.get(nid, []):
            if e["kind"] in relevant and nodes.get(e["src"], {}).get("kind") in SEARCHABLE:
                gold.add(e["src"])
        if len(gold) < 2:
            continue
        tasks.append(Task(query=_describe(n), gold=frozenset(gold)))
        if len(tasks) >= max_items:
            break
    return tasks


def load_graph(source) -> "CodeGraph | object":
    """Accept a path to a snapshot JSON, an already-built CodeGraph, or any object
    exposing `.snapshot()` (e.g. a Cartograph store)."""
    if isinstance(source, str):
        return CodeGraph.load(source)
    return source  # duck-typed on .snapshot()
