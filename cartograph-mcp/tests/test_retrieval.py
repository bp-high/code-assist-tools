"""Hybrid retrieval, the offline ablation, routing, and context engineering."""
import os

from conftest import FIXTURES

from cartograph.context import build_contract_pack, build_smart_pack, symbol_card
from cartograph.eval_retrieval import (ABLATION_CONFIGS, faithfulness, generate_retrieval_benchmark,
                                       ndcg_at_k, recall_at_k, run_ablation, train_reranker)
from cartograph.graphstore import InMemoryGraphStore
from cartograph.indexer import build_graph, load_facts_json
from cartograph.ranking import BM25, HashingEmbedder, HybridRetriever, RetrievalConfig, tokenize
from cartograph.router import recommend_budget, route


def _store():
    s = InMemoryGraphStore()
    build_graph(s, load_facts_json(os.path.join(FIXTURES, "grill.facts.json")),
                load_facts_json(os.path.join(FIXTURES, "boutique.facts.json")))
    return s


# --- ranking primitives ----------------------------------------------------

def test_tokenize_splits_identifiers():
    assert tokenize("FlushDB") == ["flush", "db"]
    assert tokenize("canned/redis.go") == ["canned", "redis", "go"]


def test_bm25_ranks_exact_over_partial():
    docs = {"a": tokenize("flush db redis"), "b": tokenize("create table dynamo")}
    top = BM25(docs).search(tokenize("flush redis"), limit=2)
    assert top[0][0] == "a"


def test_embedder_is_deterministic():
    e = HashingEmbedder()
    assert e.embed("FlushDB") == e.embed("FlushDB")


def test_hybrid_beats_lexical_on_disambiguation():
    r = HybridRetriever(_store())
    hits = r.search("flush redis cleaner", limit=3)
    assert hits[0].name == "FlushDB"
    # graph channel pulls in the interface it implements, which lexical can't
    names = {h.name for h in r.search("flush redis cleaner", limit=6)}
    assert "Cleaner" in names


def test_find_similar_structural():
    r = HybridRetriever(_store())
    fid = next(n for n in r.nodes if r.nodes[n]["name"] == "FlushDB")
    sims = {h.name for h in r.find_similar(fid, limit=4)}
    assert "Set" in sims or "SetObject" in sims  # other datastore-writing funcs


# --- the offline ablation (graph = gold) -----------------------------------

def test_benchmark_generates_from_graph():
    bench = generate_retrieval_benchmark(_store())
    assert len(bench) >= 10
    assert all(len(t.gold) >= 2 for t in bench)


def test_ablation_graph_channel_lifts_recall():
    rows = {r["config"]: r for r in run_ablation(_store(), k=5)}
    # the graph channel is the thesis: it must beat lexical-only on recall
    assert rows["+graph(ppr)"]["recall"] > rows["lexical"]["recall"]
    assert rows["+rerank"]["recall"] >= rows["+graph(ppr)"]["recall"]


def test_ablation_is_deterministic():
    a = run_ablation(_store(), k=5)
    b = run_ablation(_store(), k=5)
    assert a == b


def test_metrics_basic():
    assert recall_at_k(["a", "b", "c"], {"a", "z"}, 3) == 0.5
    assert ndcg_at_k(["a", "b"], {"a"}, 2) == 1.0  # gold at rank 1 is ideal


def test_train_reranker_does_not_regress():
    _, report = train_reranker(_store(), k=5)
    assert report["train_ndcg_trained"] >= report["train_ndcg_default"]


def test_faithfulness():
    assert faithfulness(["a", "b"], ["a"]) == 1.0
    assert faithfulness(["a"], ["a", "z"]) == 0.5   # cited z was never retrieved


# --- routing ---------------------------------------------------------------

def test_route_deterministic_structural_queries():
    assert route("who calls FlushDB").tool == "who_calls"
    assert route("path from frontend to payment").tool == "data_flow"
    assert route("what breaks if I change payment").tool == "blast_radius"
    assert all(route(q).deterministic for q in
               ["who calls X", "path from A to B", "what breaks if I change X"])


def test_route_edit_task_picks_strong_model():
    r = route("implement a Tile38 cleaner mirroring FlushDB")
    assert r.strategy == "model" and r.model == "strong"
    assert not r.deterministic


def test_recommend_budget_zero_for_deterministic():
    assert recommend_budget("who calls FlushDB", 5000) == 0
    assert recommend_budget("refactor the runner", 5000) > 0


# --- context engineering ---------------------------------------------------

def test_smart_pack_respects_budget_and_tiers():
    pack, ledger = build_smart_pack(_store(), "add a Tile38 cleaner like FlushDB", budget_tokens=300)
    assert pack.total_tokens <= 300
    assert pack.units[0].kind == "focus"
    assert any(u.kind == "card" for u in pack.units)  # compression tier present


def test_ledger_utilization_tracks_usage():
    _, ledger = build_smart_pack(_store(), "tile38 cleaner", budget_tokens=400)
    ledger.mark_used([ledger.entries[0].node_id])
    assert 0.0 < ledger.utilization() <= 1.0


def test_symbol_card_is_compressed_skeleton():
    s = _store()
    flushdb = s.search_symbols("FlushDB", 1)[0]
    c = symbol_card(s, flushdb)
    assert "implements Cleaner" in c and "writes Redis" in c
    assert len(c) < len(flushdb.attrs.get("body", "") or "x" * 999)


def test_contract_pack_assembles_cross_service():
    cp = build_contract_pack(_store(), "checkout")
    assert cp.units
    blob = "\n".join(u.content for u in cp.units)
    assert "accepts" in blob and "consumed by" in blob
