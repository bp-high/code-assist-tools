"""Cartograph MCP server.

The only thing the agent talks to. Agent-agnostic by protocol: the same server
works in Claude Code (.mcp.json) and opencode (opencode.json). Tools are
ergonomic so the agent rarely writes raw Cypher; graph_query is the escape hatch.

Reliability lives here (the agent is a black box): read-only, bounded result
sizes, graph early-exit when a query deterministically answers. Run:

    pip install mcp kuzu
    CARTOGRAPH_GRAPH=./graph.json python -m cartograph.server   # build it first

Point CARTOGRAPH_GRAPH at a graph produced by `cartograph build` (a portable
.json snapshot) or `cartograph index` (.kuzu). With no graph the tools have
nothing to answer from, so startup warns loudly instead of serving empty results.
"""
from __future__ import annotations

import json
import os
import sys

from mcp.server.fastmcp import FastMCP

from .context import build_contract_pack, build_smart_pack
from .graphstore import SERVICE_DEP_KINDS, open_graph
from .judgments import PackTiering, RelevanceJudge, load_jev
from .models import EdgeKind, NodeKind
from .ranking import HybridRetriever, RerankWeights
from .retrieval import build_context_pack, compute_blast_radius
from .router import route as route_query
from .runtime import fault_propagation as fault_propagation_impl
from .runtime import hot_paths as hot_paths_impl

GRAPH_PATH = os.environ.get("CARTOGRAPH_GRAPH", "./graph.json")
MAX_RESULTS = int(os.environ.get("CARTOGRAPH_MAX_RESULTS", "40"))

mcp = FastMCP("cartograph")
store = open_graph(GRAPH_PATH)  # loaded once, read-only for the session

# Jev (System One) is on when TYPESAFE_API_KEY is set (CARTOGRAPH_JEV=0 turns it off):
# it routes regex-miss queries, adds a relevance feature to `search`, and tiers
# `smart_context`. Without it every tool keeps its deterministic behaviour.
_jev = load_jev()
_judge = RelevanceJudge(_jev) if _jev else None
_tiering = PackTiering(_jev) if _jev else None

# Built once over the loaded graph; None when the graph is empty (guarded in tools).
_retriever: HybridRetriever | None = None
if store.stats().get("nodes", 0):
    weights = None
    wpath = os.environ.get("CARTOGRAPH_RERANK_WEIGHTS")
    if wpath and os.path.exists(wpath):
        with open(wpath) as fh:
            weights = RerankWeights(**json.load(fh))
    if _judge is not None and (weights is None or not weights.judge):
        from .eval_retrieval import JUDGE_WEIGHT_DEFAULT
        weights = weights or RerankWeights()
        weights.judge = JUDGE_WEIGHT_DEFAULT
    _retriever = HybridRetriever(store, weights=weights, judge=_judge)


def _dump(obj) -> str:
    return json.dumps(obj, indent=2, default=lambda o: getattr(o, "__dict__", str(o)))


@mcp.tool()
def code_search(query: str, limit: int = 10) -> str:
    """Find symbols, endpoints, services, messages, or datastores by name.
    Returns id, kind, and file:line. Use before reading or editing."""
    hits = store.search_symbols(query, limit=min(limit, MAX_RESULTS))
    return _dump([{"id": n.id, "kind": n.kind.value, "name": n.name,
                   "path": n.attrs.get("path"), "line": n.attrs.get("line")}
                  for n in hits])


@mcp.tool()
def who_calls(symbol: str, max_hops: int = 1) -> str:
    """Callers of a symbol (reverse call graph). Deterministic from the graph,
    so this answers with zero model involvement."""
    node = store.search_symbols(symbol, 1)
    if not node:
        return _dump({"error": f"symbol not found: {symbol}"})
    seed = node[0].id
    callers, frontier = set(), [seed]
    for _ in range(max_hops):
        nxt = []
        for nid in frontier:
            for e in store.in_edges(nid, {EdgeKind.CALLS}):
                if e.src not in callers:
                    callers.add(e.src)
                    nxt.append(e.src)
        frontier = nxt
    out = [store.get_node(c) for c in callers]
    return _dump([{"id": n.id, "name": n.name, "path": n.attrs.get("path")}
                  for n in out if n][:MAX_RESULTS])


@mcp.tool()
def callees(symbol: str) -> str:
    """Direct callees of a symbol (forward call graph)."""
    node = store.search_symbols(symbol, 1)
    if not node:
        return _dump({"error": f"symbol not found: {symbol}"})
    edges = store.out_edges(node[0].id, {EdgeKind.CALLS})
    out = [store.get_node(e.dst) for e in edges]
    return _dump([{"id": n.id, "name": n.name} for n in out if n][:MAX_RESULTS])


@mcp.tool()
def endpoints_of_service(service: str) -> str:
    """Endpoints a service exposes, with the messages they accept and return."""
    node = store.search_symbols(service, 1)
    if not node or node[0].kind != NodeKind.SERVICE:
        return _dump({"error": f"service not found: {service}"})
    result = []
    for e in store.out_edges(node[0].id, {EdgeKind.EXPOSES}):
        ep = store.get_node(e.dst)
        if not ep:
            continue
        accepts = [store.get_node(a.dst).name for a in store.out_edges(ep.id, {EdgeKind.ACCEPTS}) if store.get_node(a.dst)]
        returns = [store.get_node(r.dst).name for r in store.out_edges(ep.id, {EdgeKind.RETURNS}) if store.get_node(r.dst)]
        result.append({"endpoint": ep.name, "accepts": accepts, "returns": returns})
    return _dump(result)


@mcp.tool()
def data_flow(src_service: str, dst_service: str) -> str:
    """Service-to-service request path (the route a call takes across services)."""
    a = store.search_symbols(src_service, 1)
    b = store.search_symbols(dst_service, 1)
    if not a or not b:
        return _dump({"error": "service not found"})
    path = store.paths(a[0].id, b[0].id, SERVICE_DEP_KINDS, max_hops=8)
    return _dump({"path": [store.get_node(p).name for p in path if store.get_node(p)]})


@mcp.tool()
def blast_radius(target: str) -> str:
    """Impact of changing a symbol or service: impacted symbols/files/services/
    endpoints plus trace-fused hot paths (which impacted deps are hot in prod)."""
    br = compute_blast_radius(store, target)
    return _dump(br.__dict__)


@mcp.tool()
def context_pack(task: str, seeds: list[str] | None = None,
                 budget_tokens: int = 6000) -> str:
    """Assemble a token-budgeted, graph-expanded, cited context bundle for a task.
    Full bodies for focus symbols, signatures for neighbours. Prefer this over
    blind grep: it is smaller and structurally complete."""
    pack = build_context_pack(store, seeds or [task], budget_tokens=budget_tokens)
    return _dump({"task": pack.task, "total_tokens": pack.total_tokens,
                  "truncated": pack.truncated, "citations": pack.citations,
                  "units": [{"title": u.title, "kind": u.kind, "content": u.content}
                            for u in pack.units]})


@mcp.tool()
def graph_query(cypher: str) -> str:
    """Read-only Cypher escape hatch over the code knowledge graph. Use only when
    the ergonomic tools above do not fit."""
    if hasattr(store, "raw_query"):
        rows = store.raw_query(cypher)
        out = []
        while rows.has_next():
            out.append([str(c) for c in rows.get_next()])
            if len(out) >= MAX_RESULTS:
                break
        return _dump(out)
    return _dump({"error": "raw Cypher requires the Kuzu backend"})


@mcp.tool()
def search(query: str, limit: int = 10) -> str:
    """Hybrid code search: lexical + dense + graph-proximity recall, reranked with
    structural and trace signals. Prefer this over grep or plain code_search — it
    returns the relevant neighbourhood (callers, interfaces, datastores), not just
    name matches, each with a score and a one-line 'why'."""
    if _retriever is None:
        return _dump({"error": "graph is empty; build one with `cartograph build`"})
    hits = _retriever.search(query, limit=min(limit, MAX_RESULTS))
    return _dump([{"id": h.node_id, "name": h.name, "kind": h.kind,
                   "score": h.score, "why": h.why} for h in hits])


@mcp.tool()
def find_similar(symbol: str, limit: int = 5) -> str:
    """Find code with the same structural shape as `symbol` (e.g. other Cleaner
    implementations, services that write the same datastore). Surfaces
    implementation patterns by graph structure, not text similarity."""
    if _retriever is None:
        return _dump({"error": "graph is empty"})
    node = store.search_symbols(symbol, 1)
    if not node:
        return _dump({"error": f"not found: {symbol}"})
    hits = _retriever.find_similar(node[0].id, limit=min(limit, MAX_RESULTS))
    return _dump([{"id": h.node_id, "name": h.name, "kind": h.kind, "similarity": h.score}
                  for h in hits])


@mcp.tool()
def smart_context(task: str, budget_tokens: int = 6000) -> str:
    """Assemble a ranked, token-budgeted, trace-grounded context bundle for a task:
    full bodies for the focus, compressed cards for dependencies. Smaller and more
    structurally complete than reading files."""
    if _retriever is None:
        return _dump({"error": "graph is empty"})
    pack, ledger = build_smart_pack(store, task, budget_tokens=budget_tokens, retriever=_retriever,
                                    tiering=_tiering)
    return _dump({"task": pack.task, "total_tokens": pack.total_tokens,
                  "truncated": pack.truncated, "citations": pack.citations,
                  "units": [{"title": u.title, "tier": u.kind, "content": u.content}
                            for u in pack.units]})


@mcp.tool()
def contract_pack(service_or_endpoint: str) -> str:
    """Cross-service contract surface: each endpoint with the messages it accepts/
    returns, who exposes it, who consumes it, and its hot-path runtime facts. Use
    before editing anything that crosses a service boundary."""
    pack = build_contract_pack(store, service_or_endpoint)
    return _dump({"task": pack.task, "units": [{"title": u.title, "content": u.content}
                                               for u in pack.units]})


@mcp.tool()
def hot_paths(limit: int = 15) -> str:
    """The runtime_edges overlay: trace-fused dependency edges ranked by risk
    (traffic x latency x error). Shows which static dependencies production actually
    exercises — use to prioritise where a change is risky."""
    return _dump([h.__dict__ for h in hot_paths_impl(store, limit=min(limit, MAX_RESULTS))])


@mcp.tool()
def fault_propagation(symptom: str, max_hops: int = 4, limit: int = 10) -> str:
    """Given a failing service/endpoint/symbol, rank likely root causes downstream,
    weighting graph proximity by observed error rate. A trace-fused fault-localization
    candidate generator over the contract + call graph."""
    cands = fault_propagation_impl(store, symptom, max_hops=max_hops, limit=min(limit, MAX_RESULTS))
    return _dump([{"name": c.name, "kind": c.kind, "score": c.score,
                   "path": c.path, "why": c.why} for c in cands])


@mcp.tool()
def route(query: str) -> str:
    """Classify a request: if it is a structural question the graph answers exactly,
    return the deterministic tool to call (no model needed); otherwise recommend a
    model tier and context budget. The cost/correctness control surface. With Jev
    configured, phrasings the rules miss are still classified and their entity
    arguments selected from graph symbols."""
    candidates = None
    if _jev is not None:
        seen: list[str] = []
        for tok in _identifier_tokens(query):
            for n in store.search_symbols(tok, 3):
                if n.name not in seen:
                    seen.append(n.name)
        candidates = seen[:24]
    r = route_query(query, jev=_jev, candidates=candidates)
    return _dump({"strategy": r.strategy, "tool": r.tool, "args": r.args,
                  "deterministic": r.deterministic, "model": r.model,
                  "budget_tokens": r.budget_tokens, "reason": r.reason,
                  "confidence": r.confidence})


_STOP = {"the", "a", "an", "of", "to", "from", "what", "which", "who", "how", "does", "do",
         "is", "are", "in", "on", "for", "and", "or", "if", "change", "changes", "calls",
         "call", "path", "flow", "breaks", "break", "impact", "service", "endpoint", "endpoints"}


def _identifier_tokens(query: str) -> list[str]:
    """Words in the query that could name a graph entity (skip stopwords/short words)."""
    import re
    out = []
    for w in re.findall(r"[A-Za-z_][\w./-]*", query):
        if len(w) >= 3 and w.lower() not in _STOP and w not in out:
            out.append(w)
    return out


def main() -> None:
    if store.stats().get("nodes", 0) == 0:
        print(f"cartograph: graph at {GRAPH_PATH!r} is empty. Build one first, e.g. "
              f"`cartograph build` or `cartograph index --scip index.scip --repo grill`.",
              file=sys.stderr)
    else:
        print(f"cartograph: serving {store.stats()} from {GRAPH_PATH!r}"
              + (f"; jev on ({_jev.model})" if _jev else "; jev off (set TYPESAFE_API_KEY)"),
              file=sys.stderr)
    mcp.run()  # stdio transport


if __name__ == "__main__":
    main()
