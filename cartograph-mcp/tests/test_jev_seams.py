"""Jev (System One) seams in Cartograph, exercised with the deterministic FakeJev:
routing on regex misses, entity selection, the judge rerank feature, pack tiering,
ledger usage marking, and the +jev ablation row. No network, no key."""
import os

from conftest import FIXTURES

from cartograph.context import ContextLedger, LedgerEntry, build_smart_pack
from cartograph.eval_retrieval import run_ablation, train_reranker
from cartograph.graphstore import InMemoryGraphStore
from cartograph.indexer import build_graph, load_facts_json
from cartograph.judgments import PackTiering, RelevanceJudge, mark_used_by_answer
from cartograph.ranking import HybridRetriever, RerankWeights
from cartograph.router import route
from jev import FakeJev


def _store():
    s = InMemoryGraphStore()
    build_graph(s, load_facts_json(os.path.join(FIXTURES, "grill.facts.json")),
                load_facts_json(os.path.join(FIXTURES, "boutique.facts.json")))
    return s


# --- routing ---------------------------------------------------------------

def test_regex_route_wins_without_calling_jev():
    fake = FakeJev()
    r = route("who calls FlushDB", jev=fake, candidates=["FlushDB"])
    assert r.tool == "who_calls" and r.args == {"a": "FlushDB"} and not fake.calls


def test_jev_routes_regex_miss_and_selects_entity():
    fake = FakeJev(choices={"tool": "blast_radius", "shape": "lookup", "a": "FlushDB"},
                   nouls={"structural": 0.9})
    r = route("everything downstream that would notice a change to the redis cleaner",
              jev=fake, candidates=["FlushDB", "Cleaner", "Redis"])
    assert r.strategy == "graph" and r.tool == "blast_radius" and r.args == {"a": "FlushDB"}
    assert r.deterministic and r.budget_tokens == 0 and r.confidence == 0.9
    assert len(fake.calls) == 2                       # classify, then select the entity
    assert fake.calls[1]["state"]["candidates"] == ["FlushDB", "Cleaner", "Redis"]


def test_jev_route_two_entities_for_data_flow():
    fake = FakeJev(choices={"tool": "data_flow", "shape": "lookup", "a": "frontend", "b": "payment"},
                   nouls={"structural": 0.95})
    r = route("how would a request travel between the storefront and billing?",
              jev=fake, candidates=["frontend", "payment", "checkout"])
    assert r.tool == "data_flow" and r.args == {"a": "frontend", "b": "payment"}


def test_jev_route_refuses_to_guess_entity():
    fake = FakeJev(choices={"tool": "who_calls", "shape": "lookup", "a": "none"}, nouls={"structural": 0.9})
    r = route("which code ends up triggering it", jev=fake, candidates=["FlushDB"])
    assert r.strategy == "model"                       # 'none' -> fell back, no fabricated args


def test_jev_route_model_tier_from_shape():
    fake = FakeJev(choices={"tool": "none", "shape": "localized_edit"}, nouls={"structural": 0.05})
    r = route("bump the retry count in the sqs poller", jev=fake)
    assert r.strategy == "model" and r.model == "strong" and r.budget_tokens == 8000


def test_jev_route_low_confidence_falls_back_to_rules():
    fake = FakeJev(choices={"tool": "who_calls", "shape": "lookup"}, nouls={"structural": 0.9}, confidence=0.3)
    r = route("hmm redis", jev=fake, candidates=["Redis"])
    assert r.strategy == "model" and "jev" not in r.reason


def test_jev_route_survives_api_failure():
    class Broken:
        def ask(self, *a, **k): raise RuntimeError("503")
    assert route("something vague", jev=Broken()).strategy == "model"


# --- rerank judge ----------------------------------------------------------

def test_judge_feature_is_off_by_default_and_reorders_when_weighted():
    store = _store()
    base = [h.node_id for h in HybridRetriever(store).search("flush redis cleaner", limit=5)]
    target = base[-1]
    judge = RelevanceJudge(FakeJev(fn=lambda state, qs: {
        f"rel_{i}": (0.99 if c["code"].startswith(store.get_node(target).name) else 0.01)
        for i, c in enumerate(state["candidates"])}))
    # weight 0 -> identical ranking even with a judge attached
    same = [h.node_id for h in HybridRetriever(store, judge=judge).search("flush redis cleaner", limit=5)]
    assert same == base
    strong = RerankWeights(judge=10.0)
    hits = HybridRetriever(store, weights=strong, judge=judge).search("flush redis cleaner", limit=5)
    assert hits[0].node_id == target and hits[0].components["judge"] == 0.99
    assert "judge" in hits[0].why


def test_judge_batches_and_tolerates_failure():
    calls = []
    def fn(state, qs):
        calls.append(len(state["candidates"]))
        return {}
    judge = RelevanceJudge(FakeJev(fn=fn), batch=3)
    probs = judge("q", [(f"n{i}", f"text {i}") for i in range(7)])
    assert calls == [3, 3, 1] and set(probs) == {f"n{i}" for i in range(7)}

    class Broken:
        def ask(self, *a, **k): raise RuntimeError("boom")
    assert RelevanceJudge(Broken())("q", [("a", "x")]) == {}


def test_ablation_adds_jev_row_and_reports_cost():
    store = _store()
    judge = RelevanceJudge(FakeJev(default_noul=0.5))
    rows = run_ablation(store, k=5, judge=judge)
    assert rows[-1]["config"] == "+jev" and rows[-1]["usd_per_1k"] > 0
    assert [r["config"] for r in rows[:-1]] == ["lexical", "+dense", "+graph(ppr)", "+rerank", "+trace"]


def test_train_reranker_learns_judge_weight_from_cache():
    store = _store()
    fake = FakeJev(default_noul=0.5)
    _, report = train_reranker(store, k=5, judge=RelevanceJudge(fake))
    assert "judge" in report["weights"]
    n_calls = len(fake.calls)
    assert n_calls > 0
    _, report2 = train_reranker(store, k=5, judge=RelevanceJudge(fake))
    assert report2["test_ndcg_trained"] >= 0        # ran again; cache is per-run, calls are bounded
    assert len(fake.calls) <= 2 * n_calls


# --- context packing -------------------------------------------------------

def test_pack_tiering_drops_skips_and_promotes_full_bodies():
    store = _store()
    retriever = HybridRetriever(store)
    hits = retriever.search("flush redis cleaner", limit=24)
    skipped = hits[1].node_id                          # candidates arrive in hit order
    def fn(state, qs):
        return {f"tier_{i}": ("skip" if i == 1 else "full_body" if i < 4 else "card")
                for i, _ in enumerate(state["candidates"])}
    pack, ledger = build_smart_pack(store, "flush redis cleaner", budget_tokens=4000,
                                    retriever=retriever, tiering=PackTiering(FakeJev(fn=fn)), order="rank")
    assert skipped not in pack.citations
    assert sum(1 for u in pack.units if u.kind == "focus") >= 2
    assert ledger.total_tokens <= 4000


def test_mark_used_by_answer_fills_ledger():
    ledger = ContextLedger(task="t", entries=[
        LedgerEntry("n1", "FlushDB [Symbol]", "focus", 40, 1.0),
        LedgerEntry("n2", "Tile38 [DataStore]", "card", 10, 0.5),
        LedgerEntry("n3", "Set [Symbol]", "card", 10, 0.2)])
    fake = FakeJev(nouls={"used_0": 0.95, "used_1": 0.8, "used_2": 0.1})
    probs = mark_used_by_answer(ledger, "Mirror FlushDB and add a Tile38 cleaner.", fake)
    assert probs == {"n1": 0.95, "n2": 0.8, "n3": 0.1}
    assert ledger.utilization() == round(50 / 60, 4)
