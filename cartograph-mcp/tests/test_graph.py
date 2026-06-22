"""Graph build, snapshot persistence, retrieval, and contract parsing."""
import json
import os

from conftest import FIXTURES

from cartograph.graphstore import InMemoryGraphStore, open_graph, save_graph
from cartograph.indexer import build_graph, ingest_contracts, ingest_traces, load_facts_json
from cartograph.models import CodeFacts, EdgeKind, NodeKind
from cartograph.retrieval import build_context_pack, compute_blast_radius


def _store():
    store = InMemoryGraphStore()
    grill = load_facts_json(os.path.join(FIXTURES, "grill.facts.json"))
    boutique = load_facts_json(os.path.join(FIXTURES, "boutique.facts.json"))
    build_graph(store, grill, boutique)
    return store


def test_snapshot_roundtrip(tmp_path):
    store = _store()
    out = save_graph(store, str(tmp_path / "graph.json"))
    assert os.path.exists(out)
    reloaded = open_graph(out)
    assert reloaded.stats() == store.stats()
    # a query still works after reload
    assert reloaded.search_symbols("FlushDB", 1)[0].name == "FlushDB"


def test_open_graph_kuzu_falls_back_to_sidecar(tmp_path):
    store = _store()
    kuzu_path = str(tmp_path / "graph.kuzu")
    save_graph(store, kuzu_path)  # writes graph.kuzu.json sidecar
    # kuzu isn't installed in CI, so open_graph should fall back to the sidecar
    reloaded = open_graph(kuzu_path)
    assert reloaded.stats()["nodes"] == store.stats()["nodes"]


def test_blast_radius_service():
    br = compute_blast_radius(_store(), "payment")
    assert set(br.impacted_services) == {"checkout", "frontend"}
    assert "PaymentService/Charge" in br.impacted_endpoints
    assert any(h["from"] == "checkout" and h["to"] == "payment" for h in br.observed_hot_paths)


def test_context_pack_budget():
    pack = build_context_pack(_store(), seeds=["FlushDB"], budget_tokens=400)
    assert pack.total_tokens <= pack.budget
    assert pack.units and pack.units[0].kind == "focus"
    assert pack.citations


def test_ingest_traces_aggregates():
    facts = CodeFacts(repo="x", commit="HEAD")
    spans = [
        {"parent_service": "a", "child_service": "b", "duration_ms": 10, "error": False},
        {"parent_service": "a", "child_service": "b", "duration_ms": 30, "error": True},
    ]
    ingest_traces(facts, spans)
    obs = [e for e in facts.edges if e.kind == EdgeKind.OBSERVED_DEPENDS_ON]
    assert len(obs) == 1
    assert obs[0].attrs["call_count"] == 2
    assert obs[0].attrs["error_rate"] == 50.0


def test_ingest_contracts_proto(tmp_path):
    proto = tmp_path / "payment.proto"
    proto.write_text(
        'syntax = "proto3";\n'
        'message ChargeRequest { string id = 1; }\n'
        'message ChargeResponse { bool ok = 1; }\n'
        'service PaymentService {\n'
        '  rpc Charge(ChargeRequest) returns (ChargeResponse);\n'
        '}\n')
    facts = ingest_contracts(CodeFacts(repo="payment", commit="HEAD"),
                             [str(proto)], service="payment")
    kinds = {n.id: n.kind for n in facts.nodes}
    assert kinds.get("ep:PaymentService/Charge") == NodeKind.ENDPOINT
    assert kinds.get("msg:ChargeRequest") == NodeKind.MESSAGE
    edge_kinds = {e.kind for e in facts.edges}
    assert {EdgeKind.EXPOSES, EdgeKind.ACCEPTS, EdgeKind.RETURNS} <= edge_kinds
