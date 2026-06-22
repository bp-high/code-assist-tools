"""Research-grounded additions: trace-fusion tools, contract integrity, hard-negative
intrusion, perf-per-dollar, lost-in-the-middle ordering, context-rot instrumentation."""
import os

from conftest import FIXTURES

from cartograph.context import _lost_in_the_middle, build_smart_pack, token_growth
from cartograph.eval_retrieval import (estimate_cost_usd, generate_retrieval_benchmark,
                                       hard_negative_intrusion, run_ablation)
from cartograph.eval_tasks import blast_radius_precision, contract_integrity
from cartograph.graphstore import InMemoryGraphStore
from cartograph.indexer import build_graph, load_facts_json
from cartograph.models import EdgeKind, Node, NodeKind
from cartograph.ranking import RetrievalConfig
from cartograph.runtime import fault_propagation, hot_paths


def _store():
    s = InMemoryGraphStore()
    build_graph(s, load_facts_json(os.path.join(FIXTURES, "grill.facts.json")),
                load_facts_json(os.path.join(FIXTURES, "boutique.facts.json")))
    return s


# --- trace fusion ----------------------------------------------------------

def test_hot_paths_ranked_by_risk():
    hp = hot_paths(_store(), limit=5)
    assert hp and all(h.call_count > 0 for h in hp)
    # checkout->payment (9k calls, 240ms, 1.2% err) outranks checkout->cart (15k, 35ms, 0.1%)
    pairs = [(h.src, h.dst) for h in hp]
    assert pairs.index(("checkout", "payment")) < pairs.index(("checkout", "cart"))


def test_fault_propagation_reaches_downstream_culprit():
    cands = fault_propagation(_store(), "frontend", limit=10)
    names = [c.name for c in cands]
    assert "payment" in names                 # 2 hops down the failing path
    assert all(c.path[0] == "frontend" for c in cands)


def test_fault_propagation_unknown_symptom():
    assert fault_propagation(_store(), "nonexistent") == []


# --- contract integrity verifier -------------------------------------------

def test_contract_integrity_clean_graph():
    assert contract_integrity(_store()) == []


def test_contract_integrity_flags_unexposed_endpoint():
    s = _store()
    # a new service consumes an endpoint nobody exposes (a removed RPC)
    s.add_nodes([Node("svc:promo", NodeKind.SERVICE, "promo", {}),
                 Node("ep:Ghost", NodeKind.ENDPOINT, "GhostService/Gone", {})])
    from cartograph.models import Edge
    s.add_edges([Edge("svc:promo", "ep:Ghost", EdgeKind.CONSUMES, {})])
    violations = contract_integrity(s)
    assert any(v["kind"] == "unexposed_consumed_endpoint" for v in violations)


def test_blast_radius_precision_symbol():
    # FlushDB lives in canned/redis.go; an agent that edits that file is on-target
    r = blast_radius_precision(_store(), "FlushDB", {"canned/redis.go"})
    assert r["recall"] == 1.0 and r["precision"] == 1.0


def test_blast_radius_precision_misses_surface():
    r = blast_radius_precision(_store(), "Run", {"unrelated.go"})
    assert r["recall"] < 1.0  # touched nothing in the real impact surface


# --- retrieval eval additions ----------------------------------------------

def test_hard_negative_intrusion_metric():
    # gold {a,c}; b (non-gold) sits above c -> one inversion out of 2*1 pairs
    assert hard_negative_intrusion(["a", "b", "c"], {"a", "c"}, 3) == 0.5
    assert hard_negative_intrusion(["a", "c", "b"], {"a", "c"}, 3) == 0.0


def test_cost_model_dense_costs_more_than_lexical():
    q = "flush redis cleaner implementation"
    lex = estimate_cost_usd(q, RetrievalConfig(dense=False, graph=False, rerank=False, trace=False))
    den = estimate_cost_usd(q, RetrievalConfig(dense=True, graph=False, rerank=False, trace=False))
    assert lex == 0.0 and den > 0.0


def test_ablation_rows_have_intrusion_and_cost():
    rows = run_ablation(_store(), k=5)
    assert all("intrusion" in r and "usd_per_1k" in r for r in rows)


# --- context engineering additions -----------------------------------------

def test_lost_in_the_middle_ordering():
    # best-first [0,1,2,3,4] -> strongest at head+tail, weakest in the middle
    assert _lost_in_the_middle([0, 1, 2, 3, 4]) == [0, 2, 4, 3, 1]


def test_smart_pack_lost_in_middle_keeps_focus_at_head():
    pack, ledger = build_smart_pack(_store(), "tile38 cleaner like FlushDB",
                                    budget_tokens=400, order="lost_in_middle", rot_threshold=300)
    assert pack.units[0].kind == "focus"           # top-ranked stays at the head
    assert ledger.ordering == "lost_in_middle"
    assert ledger.rot_risk > 1.0                    # 400-ish tokens over a 300 threshold


def test_token_growth_instrumentation():
    g = token_growth([100, 250, 600], threshold=500)
    assert g["turns"] == 3 and g["peak"] == 600 and g["over_threshold"] == 1
