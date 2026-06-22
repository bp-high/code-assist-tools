"""Optional 'with Cartograph' path.

Palate is standalone — it reads a graph-snapshot JSON. Cartograph emits exactly that
format, so the integration is just: point Palate at a Cartograph `graph.json` (or pass
a live Cartograph store, which is duck-typed on `.snapshot()`).

This module makes that explicit and, when Cartograph is importable, lets Palate reuse
its richer retrieval benchmark as the optimization task set. Importing Cartograph is
optional and lazy; nothing here is required for standalone use."""
from __future__ import annotations

from .graph import CodeGraph


def from_cartograph_graph(path: str) -> CodeGraph:
    """Load a Cartograph-produced graph.json (same snapshot format)."""
    return CodeGraph.load(path)


def cartograph_tasks(store_or_graph):
    """Use Cartograph's retrieval benchmark as Palate's tasks, if Cartograph is
    installed. Returns None when it isn't (caller falls back to palate.graph tasks)."""
    try:
        from cartograph.eval_retrieval import generate_retrieval_benchmark
    except Exception:
        return None
    # Cartograph's benchmark wants a store; a CodeGraph is snapshot-compatible but not
    # a full store, so only use this when given an actual Cartograph store.
    if type(store_or_graph).__module__.startswith("cartograph"):
        return generate_retrieval_benchmark(store_or_graph)
    return None


def available() -> bool:
    try:
        import cartograph  # noqa: F401
        return True
    except Exception:
        return False
