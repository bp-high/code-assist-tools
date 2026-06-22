"""SCIP walk tests.

scip_index_to_facts is duck-typed, so we drive it with SimpleNamespace doubles
shaped like scip_pb2 messages — no protoc needed for the unit test. A second test
runs the same assertions through real generated bindings when they exist."""
import importlib.util
import types

import pytest

from cartograph.indexer import scip_index_to_facts
from cartograph.models import EdgeKind, NodeKind

_HAS_SCIP_PB2 = importlib.util.find_spec("cartograph.scip_pb2") is not None

# grill symbols, SCIP string form: "<scheme> <manager> <pkg> <version> <descriptor>"
PKG = "scip-go gomod github.com/Swiggy/grill v0.0.0"
RUN = f"{PKG} grill/Run()."
STUB = f"{PKG} grill/Stub#"
ASSERTION = f"{PKG} grill/Assertion#"
CLEANER = f"{PKG} grill/Cleaner#"
FLUSHDB = f"{PKG} grill/canned/FlushDB()."

DEFINITION = 0x1


def _sym(symbol, display="", impls=()):
    rels = [types.SimpleNamespace(symbol=s, is_implementation=True) for s in impls]
    return types.SimpleNamespace(symbol=symbol, display_name=display, relationships=rels)


def _occ(rng, symbol, roles=0, enclosing=None):
    o = types.SimpleNamespace(range=rng, symbol=symbol, symbol_roles=roles)
    if enclosing is not None:
        o.enclosing_range = enclosing
    return o


def _grill_index():
    types_doc = types.SimpleNamespace(
        relative_path="types.go", language="go",
        symbols=[_sym(STUB, "Stub"), _sym(ASSERTION, "Assertion"), _sym(CLEANER, "Cleaner")],
        occurrences=[])
    runner_doc = types.SimpleNamespace(
        relative_path="runner.go", language="go",
        symbols=[_sym(RUN, "Run")],
        occurrences=[
            _occ([20, 0, 26, 1], RUN, roles=DEFINITION, enclosing=[20, 0, 26, 1]),
            _occ([22, 10, 22, 14], STUB),
            _occ([23, 10, 23, 19], ASSERTION),
            _occ([24, 10, 24, 17], CLEANER),
        ])
    redis_doc = types.SimpleNamespace(
        relative_path="canned/redis.go", language="go",
        symbols=[_sym(FLUSHDB, "FlushDB", impls=[CLEANER])],
        occurrences=[])
    return types.SimpleNamespace(documents=[types_doc, runner_doc, redis_doc])


def test_scip_walk_nodes_and_edges():
    facts = scip_index_to_facts(_grill_index(), repo="grill")
    names = {n.name for n in facts.nodes}
    assert {"Run", "Stub", "Assertion", "Cleaner", "FlushDB"} <= names

    files = {n.name for n in facts.nodes if n.kind == NodeKind.FILE}
    assert {"runner.go", "types.go", "redis.go"} <= files

    edges = {(e.src.split("/")[-1], e.dst.split("/")[-1], e.kind) for e in facts.edges}
    # CALLS attributed to the enclosing Run definition
    calls = {(s, d) for s, d, k in edges if k == EdgeKind.CALLS}
    assert ("Run()", "Stub#") in calls
    assert ("Run()", "Assertion#") in calls
    assert ("Run()", "Cleaner#") in calls
    # IMPLEMENTS from relationship
    impls = {(s, d) for s, d, k in edges if k == EdgeKind.IMPLEMENTS}
    assert ("FlushDB()", "Cleaner#") in impls
    # DEFINES File -> Symbol
    assert any(k == EdgeKind.DEFINES for _, _, k in edges)


def test_scip_walk_skips_locals_and_dedupes():
    idx = types.SimpleNamespace(documents=[types.SimpleNamespace(
        relative_path="x.go", language="go",
        symbols=[_sym(RUN, "Run"), _sym(STUB, "Stub")],
        occurrences=[
            _occ([1, 0, 9, 1], RUN, roles=DEFINITION, enclosing=[1, 0, 9, 1]),
            _occ([2, 4, 2, 8], STUB),
            _occ([3, 4, 3, 8], STUB),          # duplicate call -> single edge
            _occ([4, 4, 4, 9], "local 0"),     # local -> ignored
        ])])
    facts = scip_index_to_facts(idx, repo="grill")
    calls = [e for e in facts.edges if e.kind == EdgeKind.CALLS]
    assert len(calls) == 1
    assert not any(n.attrs.get("scip", "").startswith("local") for n in facts.nodes)


@pytest.mark.skipif(not _HAS_SCIP_PB2, reason="scip_pb2 not generated (run scripts/gen_scip_pb2.sh)")
def test_scip_roundtrip_real_protobuf(tmp_path):
    from cartograph.scip_pb2 import Index

    idx = Index()
    doc = idx.documents.add()
    doc.relative_path = "runner.go"
    doc.language = "go"
    si = doc.symbols.add()
    si.symbol = RUN
    si.display_name = "Run"
    stub = doc.symbols.add()
    stub.symbol = STUB
    stub.display_name = "Stub"
    d = doc.occurrences.add()
    d.symbol = RUN
    d.symbol_roles = DEFINITION
    d.range.extend([20, 0, 26, 1])
    d.enclosing_range.extend([20, 0, 26, 1])
    r = doc.occurrences.add()
    r.symbol = STUB
    r.range.extend([22, 10, 22, 14])

    path = tmp_path / "index.scip"
    path.write_bytes(idx.SerializeToString())

    from cartograph.indexer import load_scip_index
    facts = load_scip_index(str(path), repo="grill")
    calls = [(e.src.split("/")[-1], e.dst.split("/")[-1]) for e in facts.edges if e.kind == EdgeKind.CALLS]
    assert ("Run()", "Stub#") in calls
