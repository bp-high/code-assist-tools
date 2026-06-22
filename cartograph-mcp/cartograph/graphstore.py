"""Graph store.

Two backends behind one interface:
  - InMemoryGraphStore: zero deps, used for the demo and as a graceful fallback.
  - KuzuGraphStore: embedded, durable, source of truth in production. Holds an
    in-memory mirror for hot reads and exposes raw Cypher for the graph_query tool.

The Kuzu schema uses a single typed-property Node table and a single Edge rel
table discriminated by `kind`. That maps 1:1 to the generic property graph above,
keeps inserts uniform, and still carries the contract edges and the trace-fused
runtime edge (OBSERVED_DEPENDS_ON with call_count / p95_ms / error_rate)."""
from __future__ import annotations

import json
import os
from collections import defaultdict, deque
from typing import Iterable, Optional, Protocol

from .models import Edge, EdgeKind, Node, NodeKind

KUZU_SCHEMA = """
CREATE NODE TABLE IF NOT EXISTS Node(
    id STRING,
    kind STRING,
    name STRING,
    path STRING,
    line INT64,
    signature STRING,
    body STRING,
    language STRING,
    service STRING,
    handler STRING,
    engine STRING,
    sha STRING,
    PRIMARY KEY(id)
);

CREATE REL TABLE IF NOT EXISTS Edge(
    FROM Node TO Node,
    kind STRING,
    line INT64,
    -- contract metadata
    derived BOOLEAN,
    -- trace-fused runtime metadata (populated for OBSERVED_DEPENDS_ON)
    call_count INT64,
    p95_ms DOUBLE,
    error_rate DOUBLE,
    window STRING
);
"""

# Edge kinds that mean "service depends on service" for path / impact queries.
SERVICE_DEP_KINDS = {EdgeKind.DEPENDS_ON, EdgeKind.OBSERVED_DEPENDS_ON}
# Edge kinds expanded when assembling a context pack.
CONTEXT_KINDS = {
    EdgeKind.CALLS, EdgeKind.IMPLEMENTS, EdgeKind.DEFINES,
    EdgeKind.ACCEPTS, EdgeKind.RETURNS, EdgeKind.READS, EdgeKind.WRITES,
}


class GraphStore(Protocol):
    def add_nodes(self, nodes: Iterable[Node]) -> None: ...
    def add_edges(self, edges: Iterable[Edge]) -> None: ...
    def get_node(self, nid: str) -> Optional[Node]: ...
    def out_edges(self, nid: str, kinds: Optional[set[EdgeKind]] = None) -> list[Edge]: ...
    def in_edges(self, nid: str, kinds: Optional[set[EdgeKind]] = None) -> list[Edge]: ...
    def nodes_by_kind(self, kind: NodeKind) -> list[Node]: ...
    def search_symbols(self, query: str, limit: int = 10) -> list[Node]: ...
    def paths(self, src: str, dst: str, kinds: Optional[set[EdgeKind]], max_hops: int = 6) -> list[str]: ...
    def stats(self) -> dict: ...


class InMemoryGraphStore:
    """Adjacency-list property graph. Reliable, fast for prototype-scale repos."""

    def __init__(self) -> None:
        self._nodes: dict[str, Node] = {}
        self._out: dict[str, list[Edge]] = defaultdict(list)
        self._in: dict[str, list[Edge]] = defaultdict(list)

    def add_nodes(self, nodes: Iterable[Node]) -> None:
        for n in nodes:
            self._nodes[n.id] = n

    def add_edges(self, edges: Iterable[Edge]) -> None:
        for e in edges:
            self._out[e.src].append(e)
            self._in[e.dst].append(e)

    def get_node(self, nid: str) -> Optional[Node]:
        return self._nodes.get(nid)

    def out_edges(self, nid, kinds=None):
        return [e for e in self._out.get(nid, []) if kinds is None or e.kind in kinds]

    def in_edges(self, nid, kinds=None):
        return [e for e in self._in.get(nid, []) if kinds is None or e.kind in kinds]

    def nodes_by_kind(self, kind):
        return [n for n in self._nodes.values() if n.kind == kind]

    def search_symbols(self, query, limit=10):
        # Lexical only here. Production fuses this with vector recall + graph
        # centrality, then reranks (see plan section 2).
        q = query.lower()
        searchable = (NodeKind.SYMBOL, NodeKind.ENDPOINT, NodeKind.SERVICE,
                      NodeKind.MESSAGE, NodeKind.DATASTORE, NodeKind.TOPIC)
        scored = []
        for n in self._nodes.values():
            if n.kind not in searchable:
                continue
            name = n.name.lower()
            if q in name:
                score = 100 - abs(len(name) - len(q))
                if name == q:
                    score += 1000
                scored.append((score, n))
        scored.sort(key=lambda x: -x[0])
        return [n for _, n in scored[:limit]]

    def paths(self, src, dst, kinds, max_hops=6):
        if src not in self._nodes or dst not in self._nodes:
            return []
        queue = deque([(src, [src])])
        seen = {src}
        while queue:
            cur, path = queue.popleft()
            if cur == dst:
                return path
            if len(path) > max_hops:
                continue
            for e in self._out.get(cur, []):
                if kinds and e.kind not in kinds:
                    continue
                if e.dst not in seen:
                    seen.add(e.dst)
                    queue.append((e.dst, path + [e.dst]))
        return []

    def stats(self):
        return {"nodes": len(self._nodes),
                "edges": sum(len(v) for v in self._out.values())}

    def snapshot(self) -> dict:
        """Serialise the whole graph to the fixture JSON shape. This is what lets
        `cartograph build` persist a portable graph the MCP server loads later,
        without requiring Kuzu to be installed."""
        return {
            "nodes": [{"id": n.id, "kind": n.kind.value, "name": n.name, "attrs": n.attrs}
                      for n in self._nodes.values()],
            "edges": [{"src": e.src, "dst": e.dst, "kind": e.kind.value, "attrs": e.attrs}
                      for lst in self._out.values() for e in lst],
        }

    def load_snapshot(self, data: dict) -> "InMemoryGraphStore":
        self.add_nodes(Node(n["id"], NodeKind(n["kind"]), n["name"], n.get("attrs", {}))
                       for n in data.get("nodes", []))
        self.add_edges(Edge(e["src"], e["dst"], EdgeKind(e["kind"]), e.get("attrs", {}))
                       for e in data.get("edges", []))
        return self


class KuzuGraphStore:
    """Reference backend. Kuzu is the durable source of truth; reads are served
    from an in-memory mirror; raw Cypher backs the graph_query tool. Exercised in
    your environment (`pip install kuzu`); the demo uses InMemoryGraphStore."""

    def __init__(self, path: str):
        import kuzu  # raises if not installed; open_graph() falls back

        self._db = kuzu.Database(path)
        self._conn = kuzu.Connection(self._db)
        for stmt in filter(str.strip, KUZU_SCHEMA.split(";")):
            self._conn.execute(stmt + ";")
        self._mirror = InMemoryGraphStore()
        self._load_mirror()

    def _load_mirror(self) -> None:
        rows = self._conn.execute("MATCH (n:Node) RETURN n.id, n.kind, n.name, n;")
        while rows.has_next():
            r = rows.get_next()
            self._mirror.add_nodes([Node(r[0], NodeKind(r[1]), r[2], dict(r[3]))])
        rels = self._conn.execute(
            "MATCH (a:Node)-[e:Edge]->(b:Node) RETURN a.id, b.id, e.kind, e;")
        while rels.has_next():
            r = rels.get_next()
            self._mirror.add_edges([Edge(r[0], r[1], EdgeKind(r[2]), dict(r[3]))])

    def add_nodes(self, nodes):
        for n in nodes:
            self._conn.execute(
                "MERGE (x:Node {id: $id}) SET x.kind=$kind, x.name=$name, "
                "x.path=$path, x.line=$line, x.signature=$sig, x.body=$body, "
                "x.language=$lang, x.service=$svc, x.handler=$h, x.engine=$eng;",
                {"id": n.id, "kind": n.kind.value, "name": n.name,
                 "path": n.attrs.get("path"), "line": n.attrs.get("line"),
                 "sig": n.attrs.get("signature"), "body": n.attrs.get("body"),
                 "lang": n.attrs.get("language"), "svc": n.attrs.get("service"),
                 "h": n.attrs.get("handler"), "eng": n.attrs.get("engine")})
        self._mirror.add_nodes(nodes)

    def add_edges(self, edges):
        for e in edges:
            self._conn.execute(
                "MATCH (a:Node {id:$s}), (b:Node {id:$d}) "
                "MERGE (a)-[r:Edge {kind:$k}]->(b) SET r.call_count=$cc, "
                "r.p95_ms=$p, r.error_rate=$er, r.window=$w, r.line=$ln;",
                {"s": e.src, "d": e.dst, "k": e.kind.value,
                 "cc": e.attrs.get("call_count"), "p": e.attrs.get("p95_ms"),
                 "er": e.attrs.get("error_rate"), "w": e.attrs.get("window"),
                 "ln": e.attrs.get("line")})
        self._mirror.add_edges(edges)

    def raw_query(self, cypher: str):
        # Read-only escape hatch for the graph_query MCP tool. Guard writes upstream.
        return self._conn.execute(cypher)

    # reads delegate to the mirror
    def get_node(self, nid): return self._mirror.get_node(nid)
    def out_edges(self, nid, kinds=None): return self._mirror.out_edges(nid, kinds)
    def in_edges(self, nid, kinds=None): return self._mirror.in_edges(nid, kinds)
    def nodes_by_kind(self, kind): return self._mirror.nodes_by_kind(kind)
    def search_symbols(self, q, limit=10): return self._mirror.search_symbols(q, limit)
    def paths(self, s, d, kinds, max_hops=6): return self._mirror.paths(s, d, kinds, max_hops)
    def stats(self): return self._mirror.stats()
    def snapshot(self): return self._mirror.snapshot()


def _load_snapshot_file(path: str) -> InMemoryGraphStore:
    with open(path) as fh:
        return InMemoryGraphStore().load_snapshot(json.load(fh))


def open_graph(path: Optional[str] = None, backend: str = "auto") -> GraphStore:
    """Resolve a backend from a graph path.

    - ``*.kuzu`` with kuzu importable -> durable KuzuGraphStore (source of truth).
    - ``*.json`` (or a ``<path>.json`` sidecar next to a .kuzu) -> in-memory graph
      loaded from a snapshot written by `cartograph build`. This is the portable
      path that runs with zero installs, so the MCP server still serves real data
      when Kuzu is not present.
    - otherwise -> empty in-memory graph.
    """
    if path and path.endswith(".kuzu") and backend in ("kuzu", "auto"):
        try:
            return KuzuGraphStore(path)
        except Exception:
            if backend == "kuzu":
                raise
            sidecar = path + ".json"
            if os.path.exists(sidecar):
                return _load_snapshot_file(sidecar)
    if path and path.endswith(".json") and os.path.exists(path):
        return _load_snapshot_file(path)
    if path and path.endswith(".kuzu") and os.path.exists(path + ".json"):
        return _load_snapshot_file(path + ".json")
    return InMemoryGraphStore()


def save_graph(store: GraphStore, path: str) -> str:
    """Persist a graph as a portable JSON snapshot and return the file written.

    Kuzu (when used) is already durable on disk; we additionally write a ``.json``
    sidecar so the graph is loadable without Kuzu installed. For a ``*.json`` path
    the snapshot is the artifact itself."""
    snap = store.snapshot()
    out = path if path.endswith(".json") else path + ".json"
    with open(out, "w") as fh:
        json.dump(snap, fh, indent=2)
    return out
