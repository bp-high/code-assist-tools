"""Trace-fusion tools — Cartograph's strongest novelty claim.

The research splits cleanly: telemetry-side root-cause analysis works on
trace-derived service graphs (ThinkFL, Eadro) and has no source-level view; static
code-graph agents (RepoGraph, LocAgent, CGM) have no production telemetry. Nothing
in the 2025/26 literature fuses OpenTelemetry production spans with a
compiler-accurate cross-repo static code graph for a general coding agent. These two
tools sit in that gap.

  - hot_paths      : the runtime_edges overlay (which static deps are actually hot)
  - fault_propagation: rank likely root causes downstream of a symptom, weighting
                       graph proximity by observed error rate (SWE-Debate-style
                       fault-propagation over the contract + call graph)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .graphstore import GraphStore
from .models import EdgeKind, NodeKind

# Edges we follow downstream from a symptom toward a root cause.
_DOWNSTREAM = {EdgeKind.OBSERVED_DEPENDS_ON, EdgeKind.DEPENDS_ON,
               EdgeKind.CONSUMES, EdgeKind.CALLS}


@dataclass
class HotPath:
    src: str
    dst: str
    call_count: int
    p95_ms: float
    error_rate: float
    window: str = ""


def hot_paths(store: GraphStore, limit: int = 20) -> list[HotPath]:
    """The runtime_edges overlay: every trace-fused dependency edge, ranked by a
    risk score (traffic x latency x error). This is the static graph annotated with
    what production actually does — the join the telemetry-only and code-only camps
    each lack."""
    snap = store.snapshot()
    names = {n["id"]: n["name"] for n in snap["nodes"]}
    paths = []
    for e in snap["edges"]:
        if e["kind"] != EdgeKind.OBSERVED_DEPENDS_ON.value:
            continue
        a = e.get("attrs", {}) or {}
        paths.append(HotPath(
            src=names.get(e["src"], e["src"]), dst=names.get(e["dst"], e["dst"]),
            call_count=a.get("call_count", 0) or 0, p95_ms=a.get("p95_ms", 0.0) or 0.0,
            error_rate=a.get("error_rate", 0.0) or 0.0, window=a.get("window", "")))

    def risk(h: HotPath) -> float:
        return h.call_count * (h.p95_ms / 1000.0) * (1.0 + h.error_rate)

    paths.sort(key=lambda h: -risk(h))
    return paths[:limit]


@dataclass
class FaultCandidate:
    node_id: str
    name: str
    kind: str
    score: float
    path: list = field(default_factory=list)   # symptom -> ... -> candidate (names)
    why: str = ""


def fault_propagation(store: GraphStore, symptom: str, max_hops: int = 4,
                      limit: int = 10) -> list[FaultCandidate]:
    """Given a symptom (an erroring service/endpoint/symbol), walk downstream along
    dependency edges and rank candidate root causes. Proximity decays per hop and is
    amplified by the observed error rate on the traversed edge, so a noisy downstream
    dependency outranks a quiet one at the same distance. Deterministic; uses only
    graph + trace facts (no model)."""
    hits = store.search_symbols(symptom, 1)
    if not hits:
        return []
    seed = hits[0].id
    seed_name = hits[0].name

    best: dict[str, tuple[float, list]] = {}
    frontier: list[tuple[str, list[str], float]] = [(seed, [seed_name], 1.0)]
    visited = {seed}
    for _ in range(max_hops):
        nxt: list[tuple[str, list[str], float]] = []
        for nid, path, score in frontier:
            for e in store.out_edges(nid, _DOWNSTREAM):
                err = (e.attrs or {}).get("error_rate", 0.0) or 0.0
                child_score = score * 0.6 * (1.0 + err / 100.0 * 5.0)
                tgt = store.get_node(e.dst)
                if not tgt:
                    continue
                tpath = path + [tgt.name]
                if e.dst not in best or child_score > best[e.dst][0]:
                    best[e.dst] = (child_score, tpath)
                if e.dst not in visited:
                    visited.add(e.dst)
                    nxt.append((e.dst, tpath, child_score))
        frontier = nxt

    out = []
    for nid, (score, path) in best.items():
        n = store.get_node(nid)
        if not n:
            continue
        note = "reached via dependency chain"
        if n.kind == NodeKind.SERVICE:
            note = "downstream service on the failing path"
        out.append(FaultCandidate(nid, n.name, n.kind.value, round(score, 4), path, note))
    out.sort(key=lambda c: (-c.score, c.node_id))
    return out[:limit]
