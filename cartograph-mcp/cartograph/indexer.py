"""Indexer: turn source-of-truth artifacts into CodeFacts, then into the graph.

Precise intra-service structure comes from SCIP (compiler-accurate, cross-repo,
proto<->binding aware) rather than heuristic tree-sitter call extraction. The
cross-service layer comes from proto / OpenAPI / Kafka schemas. The runtime layer
comes from OpenTelemetry traces. All normalise into CodeFacts."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Optional

from .graphstore import GraphStore
from .models import CodeFacts, Edge, EdgeKind, Node, NodeKind


# --- SCIP ------------------------------------------------------------------
# SCIP symbols are space-separated descriptor strings, e.g.
#   "scip-go gomod github.com/Swiggy/grill v0.0.0 `grill`/Runner#Run()."
# The last component is the descriptor path (package / type / method). We only
# need enough to build stable node ids and CALLS / DEFINES edges.

def parse_scip_symbol(symbol: str) -> dict:
    """Extract (scheme, package, descriptor) from a SCIP symbol string."""
    parts = symbol.split(" ")
    scheme = parts[0] if parts else ""
    package = parts[2] if len(parts) > 2 else ""
    descriptor = parts[-1] if parts else symbol
    return {"scheme": scheme, "package": package, "descriptor": descriptor,
            "name": _leaf_name(descriptor)}


def _leaf_name(descriptor: str) -> str:
    # ".../Runner#Run()." -> "Run"; ".../Assertion#" -> "Assertion".
    # Strip backticks and the trailing SCIP descriptor suffix (# . / : ! () )
    # first, otherwise a type descriptor like "Assertion#" splits to "".
    d = descriptor.replace("`", "").rstrip("#./:!() ")
    for sep in ("#", "/", ".", ":", "!"):
        if sep in d:
            d = d.rsplit(sep, 1)[-1]
    return d or descriptor


def _clean_descriptor(descriptor: str) -> str:
    """Stable, id-safe rendering of a SCIP descriptor path."""
    return descriptor.replace("`", "").replace(" ", "").rstrip(".") or descriptor


def scip_node_id(repo: str, symbol: str) -> str:
    """Stable Symbol-node id for a SCIP symbol string, scoped to its repo."""
    return f"sym:{repo}/{_clean_descriptor(parse_scip_symbol(symbol)['descriptor'])}"


# SCIP SymbolRole is a bitset; Definition is the low bit (scip.proto SymbolRole).
SCIP_DEFINITION = 0x1


def _range_tuple(r) -> tuple[int, int, int, int]:
    """SCIP ranges are [startLine, startCol, endLine, endCol] or the 3-int
    single-line form [startLine, startCol, endCol]."""
    r = list(r or [])
    if len(r) == 3:
        return (r[0], r[1], r[0], r[2])
    if len(r) >= 4:
        return (r[0], r[1], r[2], r[3])
    return (0, 0, 0, 0)


def _contains(outer: tuple[int, int, int, int], line: int, col: int) -> bool:
    sl, sc, el, ec = outer
    if line < sl or line > el:
        return False
    if line == sl and col < sc:
        return False
    if line == el and col > ec:
        return False
    return True


def _span(outer: tuple[int, int, int, int]) -> tuple[int, int]:
    sl, _, el, _ = outer
    return (el - sl, 1)  # narrower line-span wins; ties resolved by insertion order


def scip_index_to_facts(index, repo: str, commit: str = "HEAD") -> CodeFacts:
    """Walk a parsed SCIP Index (real `scip_pb2.Index` or any object exposing the
    same fields) into backend-agnostic CodeFacts.

    Mapping:
      - Document               -> File node
      - SymbolInformation      -> Symbol node + DEFINES (File -> Symbol)
      - Relationship(is_impl)  -> IMPLEMENTS (Symbol -> Symbol)
      - reference Occurrence    -> CALLS (enclosing def Symbol -> referenced Symbol)

    Field access is duck-typed (getattr with defaults) so the same walker runs
    against generated protobuf messages and lightweight test doubles."""
    facts = CodeFacts(repo=repo, commit=commit)
    sym_to_id: dict[str, str] = {}
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    def add_node(node: Node) -> None:
        if node.id not in seen_nodes:
            seen_nodes.add(node.id)
            facts.nodes.append(node)

    def add_edge(src: str, dst: str, kind: EdgeKind, attrs: Optional[dict] = None) -> None:
        if src == dst:           # drop self-loops (a symbol "implementing"/"calling" itself)
            return
        key = (src, dst, kind.value)
        if key not in seen_edges:
            seen_edges.add(key)
            facts.edges.append(Edge(src, dst, kind, attrs or {}))

    def ensure_symbol(symbol: str, path: str = "", display: str = "") -> Optional[str]:
        # `local 0`-style symbols are function-local; not useful as graph nodes.
        if not symbol or symbol.startswith("local "):
            return None
        nid = sym_to_id.get(symbol)
        if nid is None:
            parsed = parse_scip_symbol(symbol)
            nid = scip_node_id(repo, symbol)
            sym_to_id[symbol] = nid
            add_node(Node(nid, NodeKind.SYMBOL, display or parsed["name"],
                          {"path": path, "scip": symbol,
                           "package": parsed["package"]}))
        return nid

    # Skip documents outside the repo: scip-go can emit occurrences from generated
    # or cached deps (e.g. the go-build cache) with paths that escape the project
    # root. Those are not the repo's code and would pollute the graph + conventions.
    def _in_repo(path: str) -> bool:
        return bool(path) and not path.startswith("..") and not path.startswith("/")

    documents = [d for d in (getattr(index, "documents", []) or [])
                 if _in_repo(getattr(d, "relative_path", "") or "")]

    # Pass 1: files + defined symbols (+ IMPLEMENTS), so cross-file CALLS in pass 2
    # can resolve targets defined in any document.
    for doc in documents:
        path = getattr(doc, "relative_path", "") or ""
        fid = f"file:{repo}/{path}"
        add_node(Node(fid, NodeKind.FILE, path.rsplit("/", 1)[-1] or path,
                      {"path": path, "language": getattr(doc, "language", "") or ""}))
        for si in getattr(doc, "symbols", []) or []:
            nid = ensure_symbol(getattr(si, "symbol", ""), path,
                                getattr(si, "display_name", "") or "")
            if not nid:
                continue
            add_edge(fid, nid, EdgeKind.DEFINES)
            for rel in getattr(si, "relationships", []) or []:
                if getattr(rel, "is_implementation", False):
                    tid = ensure_symbol(getattr(rel, "symbol", ""))
                    if tid:
                        add_edge(nid, tid, EdgeKind.IMPLEMENTS)

    # Pass 2: occurrences -> CALLS edges. A reference is attributed to the
    # innermost definition whose enclosing_range contains it (the caller).
    for doc in documents:
        path = getattr(doc, "relative_path", "") or ""
        defs: list[tuple[tuple[int, int, int, int], str]] = []
        refs: list[tuple[int, int, str]] = []
        for occ in getattr(doc, "occurrences", []) or []:
            sym = getattr(occ, "symbol", "") or ""
            roles = int(getattr(occ, "symbol_roles", 0) or 0)
            if roles & SCIP_DEFINITION:
                enc = list(getattr(occ, "enclosing_range", []) or []) or list(getattr(occ, "range", []) or [])
                nid = sym_to_id.get(sym) or ensure_symbol(sym, path)
                if nid:
                    defs.append((_range_tuple(enc), nid))
            else:
                rng = _range_tuple(getattr(occ, "range", []))
                refs.append((rng[0], rng[1], sym))

        defs.sort(key=lambda d: _span(d[0]))  # innermost first
        for line, col, sym in refs:
            callee = sym_to_id.get(sym)
            if not callee:
                continue
            caller = next((nid for rng, nid in defs if _contains(rng, line, col)), None)
            if caller and caller != callee:
                add_edge(caller, callee, EdgeKind.CALLS)

    return facts


def load_scip_index(path: str, repo: str, commit: str = "HEAD") -> CodeFacts:
    """Parse a real SCIP index file (scip.proto) into CodeFacts.

    Generate the index first, e.g. for grill (Go):
        scip-go --output index.scip          # in the grill checkout
    Then: load_scip_index("index.scip", repo="grill").

    Needs the generated `scip_pb2` (see scripts/gen_scip_pb2.sh). The actual graph
    construction lives in scip_index_to_facts(), which is import-free and unit
    tested against SCIP test doubles."""
    try:
        from .scip_pb2 import Index  # generated from cartograph/scip.proto
    except Exception:
        try:
            from scip_pb2 import Index  # or on PYTHONPATH
        except Exception as exc:  # pragma: no cover - depends on env
            raise RuntimeError(
                "scip_pb2 not available. Run scripts/gen_scip_pb2.sh (needs protoc "
                "or grpcio-tools), or use load_facts_json() for the offline demo."
            ) from exc

    index = Index()
    with open(path, "rb") as fh:
        index.ParseFromString(fh.read())
    return scip_index_to_facts(index, repo=repo, commit=commit)


def load_facts_json(path: str) -> CodeFacts:
    """Load a normalised CodeFacts JSON fixture (the SCIP/proto/trace output,
    pre-baked). Used for the demo and for golden tests."""
    with open(path) as fh:
        raw = json.load(fh)
    nodes = [Node(n["id"], NodeKind(n["kind"]), n["name"], n.get("attrs", {}))
             for n in raw.get("nodes", [])]
    edges = [Edge(e["src"], e["dst"], EdgeKind(e["kind"]), e.get("attrs", {}))
             for e in raw.get("edges", [])]
    return CodeFacts(repo=raw.get("repo", ""), commit=raw.get("commit", "HEAD"),
                     nodes=nodes, edges=edges)


# --- contracts (cross-service) --------------------------------------------

_PROTO_SERVICE = re.compile(r"\bservice\s+(\w+)\s*\{", re.MULTILINE)
_PROTO_MESSAGE = re.compile(r"\bmessage\s+(\w+)\s*\{", re.MULTILINE)
_PROTO_RPC = re.compile(
    r"\brpc\s+(\w+)\s*\(\s*(?:stream\s+)?([\w.]+)\s*\)\s*returns\s*\(\s*(?:stream\s+)?([\w.]+)\s*\)",
    re.MULTILINE,
)


def ingest_contracts(facts: CodeFacts, proto_paths: Optional[list[str]] = None,
                     service: Optional[str] = None) -> CodeFacts:
    """Parse proto schemas into Endpoint / Message nodes and EXPOSES / ACCEPTS /
    RETURNS edges, attaching them to the owning service.

    A pragmatic regex scanner (prototype-grade) over `service` / `rpc` / `message`
    definitions; production swaps in protobuf FileDescriptors and an OpenAPI loader.
    Cross-service CONSUMES edges come from generated client stubs that SCIP already
    links to the proto via proto<->binding navigation, joined on Endpoint id."""
    if not proto_paths:
        return facts
    have = {n.id for n in facts.nodes}

    def ensure(node: Node) -> str:
        if node.id not in have:
            have.add(node.id)
            facts.nodes.append(node)
        return node.id

    for path in proto_paths:
        with open(path) as fh:
            text = fh.read()
        for m in _PROTO_MESSAGE.finditer(text):
            ensure(Node(f"msg:{m.group(1)}", NodeKind.MESSAGE, m.group(1), {"proto": path}))
        for grpc_service in _PROTO_SERVICE.finditer(text):
            grpc_name = grpc_service.group(1)
            owner = service or grpc_name
            svc_id = ensure(Node(f"svc:{owner}", NodeKind.SERVICE, owner, {}))
            body = text[grpc_service.end():]
            next_svc = _PROTO_SERVICE.search(body)
            if next_svc:
                body = body[:next_svc.start()]
            for rpc, req, resp in _PROTO_RPC.findall(body):
                ep_id = ensure(Node(f"ep:{grpc_name}/{rpc}", NodeKind.ENDPOINT,
                                    f"{grpc_name}/{rpc}", {"kind": "rpc", "proto": path}))
                facts.edges.append(Edge(svc_id, ep_id, EdgeKind.EXPOSES))
                req_id = ensure(Node(f"msg:{req.split('.')[-1]}", NodeKind.MESSAGE, req.split('.')[-1], {}))
                resp_id = ensure(Node(f"msg:{resp.split('.')[-1]}", NodeKind.MESSAGE, resp.split('.')[-1], {}))
                facts.edges.append(Edge(ep_id, req_id, EdgeKind.ACCEPTS))
                facts.edges.append(Edge(ep_id, resp_id, EdgeKind.RETURNS))
    return facts


# --- runtime (trace-fused) -------------------------------------------------

def ingest_traces(facts: CodeFacts, spans: Optional[list[dict]] = None) -> CodeFacts:
    """Fold OpenTelemetry spans into OBSERVED_DEPENDS_ON edges weighted by real
    call_count / p95_ms / error_rate. This is the differentiator: the dependency
    graph reflects what production actually does, not just static imports.

    `spans` is a list of {parent_service, child_service, duration_ms, error}.
    Stub aggregation shown; the fixture ships pre-aggregated observed edges."""
    if not spans:
        return facts
    agg: dict[tuple[str, str], dict] = {}
    for s in spans:
        key = (s["parent_service"], s["child_service"])
        a = agg.setdefault(key, {"n": 0, "ms": [], "err": 0})
        a["n"] += 1
        a["ms"].append(s["duration_ms"])
        a["err"] += int(bool(s.get("error")))
    for (p, c), a in agg.items():
        ms = sorted(a["ms"])
        p95 = ms[min(len(ms) - 1, int(len(ms) * 0.95))]
        facts.edges.append(Edge(
            src=f"svc:{p}", dst=f"svc:{c}", kind=EdgeKind.OBSERVED_DEPENDS_ON,
            attrs={"call_count": a["n"], "p95_ms": p95,
                   "error_rate": round(100 * a["err"] / a["n"], 2), "window": "1h"}))
    return facts


# --- build + incremental ---------------------------------------------------

def build_graph(store: GraphStore, *facts: CodeFacts) -> GraphStore:
    """Load one or more CodeFacts (multiple repos -> one cross-repo graph)."""
    for f in facts:
        store.add_nodes(f.nodes)
        store.add_edges(f.edges)
    return store


def file_sha(text: str) -> str:
    """Content hash for incremental indexing: re-parse only changed files."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]
