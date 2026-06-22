"""Retrieval: the two signature tools, backed by graph traversal.

context_pack assembles a token-budgeted, graph-expanded, cited bundle: full
bodies for focus symbols, signatures only for neighbours (the graph lets us
include dependency skeletons cheaply). blast_radius does impact analysis with a
trace-fused overlay (which impacted dependencies are actually hot in prod)."""
from __future__ import annotations

from typing import Iterable

from .graphstore import CONTEXT_KINDS, SERVICE_DEP_KINDS, GraphStore
from .models import BlastRadius, ContextPack, ContextUnit, EdgeKind, Node, NodeKind, est_tokens


def _title(n: Node) -> str:
    path = n.attrs.get("path", "")
    line = n.attrs.get("line", "")
    loc = f" - {path}:{line}" if path else ""
    return f"{n.name} [{n.kind.value}]{loc}"


def _name(store: GraphStore, nid: str) -> str:
    n = store.get_node(nid)
    return n.name if n else nid


def _resolve(store: GraphStore, ref: str) -> Node | None:
    n = store.get_node(ref)
    if n:
        return n
    hits = store.search_symbols(ref, limit=1)
    return hits[0] if hits else None


def build_context_pack(store: GraphStore, seeds: Iterable[str],
                       budget_tokens: int = 6000, max_hops: int = 2) -> ContextPack:
    seeds = list(seeds)
    focus_nodes = []
    for s in seeds:
        n = _resolve(store, s)
        if n and n.id not in {f.id for f in focus_nodes}:
            focus_nodes.append(n)

    units: list[ContextUnit] = []
    seen: set[str] = set()

    for n in focus_nodes:
        body = n.attrs.get("body") or n.attrs.get("signature") or n.name
        units.append(ContextUnit(n.id, _title(n), body, "focus",
                                 est_tokens(body) + est_tokens(_title(n))))
        seen.add(n.id)

    frontier = [n.id for n in focus_nodes]
    for _ in range(max_hops):
        nxt: list[str] = []
        for nid in frontier:
            for e in store.out_edges(nid, CONTEXT_KINDS):
                if e.dst in seen:
                    continue
                seen.add(e.dst)
                nxt.append(e.dst)
                tn = store.get_node(e.dst)
                if not tn:
                    continue
                sig = tn.attrs.get("signature") or tn.name
                units.append(ContextUnit(tn.id, _title(tn), sig, "neighbor",
                                         est_tokens(sig) + est_tokens(_title(tn))))
        frontier = nxt

    # greedy pack: focus first, then nearest neighbours, until the budget is hit
    rank = {"focus": 0, "neighbor": 1, "fact": 2}
    units.sort(key=lambda u: rank.get(u.kind, 3))
    packed, total, truncated = [], 0, False
    for u in units:
        if total + u.tokens > budget_tokens:
            truncated = True
            continue
        packed.append(u)
        total += u.tokens

    return ContextPack(task=" ".join(seeds), units=packed,
                       citations=[u.node_id for u in packed],
                       total_tokens=total, budget=budget_tokens, truncated=truncated)


def compute_blast_radius(store: GraphStore, target: str, max_hops: int = 4) -> BlastRadius:
    node = _resolve(store, target)
    if node is None:
        return BlastRadius(target, [], [], [], [], [])
    seed = node.id

    if node.kind == NodeKind.SERVICE:
        return _service_blast_radius(store, seed, max_hops)
    return _symbol_blast_radius(store, seed, max_hops)


def _symbol_blast_radius(store, seed, max_hops):
    # transitive callers (reverse CALLS)
    impacted: set[str] = set()
    frontier = [seed]
    for _ in range(max_hops):
        nxt = []
        for nid in frontier:
            for e in store.in_edges(nid, {EdgeKind.CALLS}):
                if e.src not in impacted:
                    impacted.add(e.src)
                    nxt.append(e.src)
        frontier = nxt

    files: set[str] = set()
    for sid in impacted | {seed}:
        sn = store.get_node(sid)
        if sn and sn.attrs.get("path"):
            files.add(sn.attrs["path"])
        for e in store.in_edges(sid, {EdgeKind.DEFINES}):
            fn = store.get_node(e.src)
            if fn:
                files.add(fn.attrs.get("path", fn.name))

    return BlastRadius(seed, sorted(_name(store, s) for s in impacted),
                       sorted(files), [], [], [])


def _service_blast_radius(store, seed, max_hops):
    endpoints = {e.dst for e in store.out_edges(seed, {EdgeKind.EXPOSES})}
    impacted: set[str] = set()
    # direct consumers of this service's endpoints
    for ep in endpoints:
        for e in store.in_edges(ep, {EdgeKind.CONSUMES}):
            impacted.add(e.src)
    # transitive upstreams via service dependency edges
    frontier = list(impacted) + [seed]
    for _ in range(max_hops):
        nxt = []
        for sid in frontier:
            for e in store.in_edges(sid, SERVICE_DEP_KINDS):
                up = store.get_node(e.src)
                if up and up.kind == NodeKind.SERVICE and e.src not in impacted:
                    impacted.add(e.src)
                    nxt.append(e.src)
        frontier = nxt

    hot = []
    for sid in impacted | {seed}:
        for e in store.in_edges(sid, {EdgeKind.OBSERVED_DEPENDS_ON}):
            hot.append({"from": _name(store, e.src), "to": _name(store, e.dst),
                        "call_count": e.attrs.get("call_count"),
                        "p95_ms": e.attrs.get("p95_ms"),
                        "error_rate": e.attrs.get("error_rate")})
    hot.sort(key=lambda h: -(h.get("call_count") or 0))

    return BlastRadius(seed, [], [], sorted(_name(store, s) for s in impacted),
                       sorted(_name(store, e) for e in endpoints), hot)
