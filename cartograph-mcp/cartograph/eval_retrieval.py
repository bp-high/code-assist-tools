"""Retrieval evaluation — the proof that each ranking layer earns its place.

The trick is the one already baked into Cartograph: the graph is the gold label.
So this benchmark, its ablation, and the reranker's training labels are all derived
from the graph with zero human annotation, and the whole thing runs offline without
touching an LLM or burning agent quota.

  - generate_retrieval_benchmark: graph -> (query, gold node set, seeds) items
  - metrics: recall@k, precision@k, nDCG@k, MRR
  - ablation: lexical -> +dense -> +graph -> +rerank -> +trace, mean metrics each
  - train_reranker: fit RerankWeights to maximize nDCG on a train split (self-supervised)
  - faithfulness: did the answer's cited nodes actually appear in retrieved context
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .graphstore import GraphStore
from .ranking import HybridRetriever, RetrievalConfig, RerankWeights
from .ranking import tokenize  # noqa: F401  (re-exported for callers/tests)

# Edge kinds that make a neighbor "relevant context" for understanding/editing a node.
_RELEVANT = {
    "Symbol": {"CALLS", "IMPLEMENTS", "READS", "WRITES"},
    "Service": {"EXPOSES", "CONSUMES", "DEPENDS_ON", "OBSERVED_DEPENDS_ON", "READS", "WRITES", "PRODUCES", "SUBSCRIBES"},
    "Endpoint": {"ACCEPTS", "RETURNS", "EXPOSES", "CONSUMES"},
    "Message": {"ACCEPTS", "RETURNS"},
    "DataStore": {"READS", "WRITES"},
    "Topic": {"PRODUCES", "SUBSCRIBES"},
}
_SEARCHABLE = {"Symbol", "Endpoint", "Service", "Message", "DataStore", "Topic"}


@dataclass
class RetrievalTask:
    query: str
    gold: set            # node ids that should be retrieved
    seeds: list = field(default_factory=list)
    kind: str = "neighborhood"   # lookup | neighborhood


# --- benchmark generation (graph is the answer key) ------------------------

def generate_retrieval_benchmark(store: GraphStore, max_items: int = 50) -> list[RetrievalTask]:
    """Emit retrieval tasks straight from graph structure. A `neighborhood` task
    asks: from a description of node N, recover N and its structurally relevant
    neighbors. Lexical recall finds name-similar nodes; only the graph channel
    recovers neighbors that share no tokens — so the ablation has signal."""
    snap = store.snapshot()
    nodes = {n["id"]: n for n in snap["nodes"]}
    out_edges: dict[str, list[dict]] = {}
    in_edges: dict[str, list[dict]] = {}
    for e in snap["edges"]:
        out_edges.setdefault(e["src"], []).append(e)
        in_edges.setdefault(e["dst"], []).append(e)

    tasks: list[RetrievalTask] = []
    for nid in sorted(nodes):
        n = nodes[nid]
        if n["kind"] not in _SEARCHABLE:
            continue
        relevant = _RELEVANT.get(n["kind"], set())
        gold = {nid}
        for e in out_edges.get(nid, []):
            if e["kind"] in relevant and nodes.get(e["dst"], {}).get("kind") in _SEARCHABLE:
                gold.add(e["dst"])
        for e in in_edges.get(nid, []):
            if e["kind"] in relevant and nodes.get(e["src"], {}).get("kind") in _SEARCHABLE:
                gold.add(e["src"])
        if len(gold) < 2:
            continue  # nothing to expand to; not discriminative
        query = _describe(n)
        tasks.append(RetrievalTask(query=query, gold=gold, seeds=[], kind="neighborhood"))
        if len(tasks) >= max_items:
            break
    return tasks


def _describe(n: dict) -> str:
    """A search-like query for a node: its name tokens plus a light kind/engine
    hint. Deliberately does NOT mention neighbor names (no gold leakage)."""
    a = n.get("attrs", {}) or {}
    hint = {"DataStore": a.get("engine", "store"), "Topic": a.get("engine", "topic"),
            "Endpoint": "endpoint rpc", "Service": "service",
            "Message": "message", "Symbol": a.get("kind", "")}.get(n["kind"], "")
    return " ".join(tokenize(n["name"]) + tokenize(hint))


# --- metrics ---------------------------------------------------------------

def recall_at_k(ranked: list[str], gold: set, k: int) -> float:
    if not gold:
        return 1.0
    return len(set(ranked[:k]) & gold) / len(gold)


def precision_at_k(ranked: list[str], gold: set, k: int) -> float:
    if k == 0:
        return 0.0
    return len(set(ranked[:k]) & gold) / k


def mrr(ranked: list[str], gold: set) -> float:
    for i, nid in enumerate(ranked):
        if nid in gold:
            return 1.0 / (i + 1)
    return 0.0


def ndcg_at_k(ranked: list[str], gold: set, k: int) -> float:
    dcg = sum((1.0 / math.log2(i + 2)) for i, nid in enumerate(ranked[:k]) if nid in gold)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(gold), k)))
    return dcg / ideal if ideal else 0.0


def hard_negative_intrusion(ranked: list[str], gold: set, k: int) -> float:
    """COREB's failure mode: a plausible-but-wrong result ranked above a true one.
    Fraction of (gold, non-gold) pairs in top-k that are *inverted* (non-gold above
    gold). 0 == every gold outranks every distractor; invisible to recall@k alone."""
    top = ranked[:k]
    gold_pos = [i for i, n in enumerate(top) if n in gold]
    neg_pos = [i for i, n in enumerate(top) if n not in gold]
    if not gold_pos or not neg_pos:
        return 0.0
    inversions = sum(1 for g in gold_pos for n in neg_pos if n < g)
    return inversions / (len(gold_pos) * len(neg_pos))


# --- cost model (performance-per-dollar, SweRank framing) -------------------

# Estimated production prices; the offline default reranker is local (free). Dense
# recall would call an embedding model, an optional listwise stage a reranker model.
EMBED_USD_PER_1K = 0.00002
RERANK_USD_PER_1K = 0.0008


def estimate_cost_usd(query: str, config: RetrievalConfig, candidate_tokens: int = 0) -> float:
    """Per-query model cost the pipeline would incur in production. Lexical and graph
    channels are local (≈0); dense embeds the query; an expensive rerank (off by
    default) would score candidate text. Contrast: agentic localization runs
    ~$0.66/example (SweRank) — retrieve-and-rerank is orders cheaper."""
    qtok = len(tokenize(query))
    usd = 0.0
    if config.dense:
        usd += qtok / 1000.0 * EMBED_USD_PER_1K
    if getattr(config, "expensive_rerank", False):
        usd += candidate_tokens / 1000.0 * RERANK_USD_PER_1K
    return usd


# --- per-layer ablation ----------------------------------------------------

# Cumulative configs: each row adds one capability over the previous.
ABLATION_CONFIGS: list[tuple[str, RetrievalConfig]] = [
    ("lexical",        RetrievalConfig(lexical=True, dense=False, graph=False, rerank=False, trace=False)),
    ("+dense",         RetrievalConfig(lexical=True, dense=True,  graph=False, rerank=False, trace=False)),
    ("+graph(ppr)",    RetrievalConfig(lexical=True, dense=True,  graph=True,  rerank=False, trace=False)),
    ("+rerank",        RetrievalConfig(lexical=True, dense=True,  graph=True,  rerank=True,  trace=False)),
    ("+trace",         RetrievalConfig(lexical=True, dense=True,  graph=True,  rerank=True,  trace=True)),
]


def evaluate(retriever: HybridRetriever, tasks: list[RetrievalTask],
             config: RetrievalConfig, k: int = 5,
             weights: RerankWeights | None = None, judge=None) -> dict:
    agg = {"recall": 0.0, "precision": 0.0, "ndcg": 0.0, "mrr": 0.0,
           "intrusion": 0.0, "usd": 0.0}
    usage0 = _judge_usage(judge)
    for t in tasks:
        ranked = [h.node_id for h in retriever.search(
            t.query, seeds=t.seeds or None, limit=max(k, 10), config=config, weights=weights,
            judge=judge)]
        agg["recall"] += recall_at_k(ranked, t.gold, k)
        agg["precision"] += precision_at_k(ranked, t.gold, k)
        agg["ndcg"] += ndcg_at_k(ranked, t.gold, k)
        agg["mrr"] += mrr(ranked, t.gold)
        agg["intrusion"] += hard_negative_intrusion(ranked, t.gold, k)
        agg["usd"] += estimate_cost_usd(t.query, config)
    n = len(tasks) or 1
    agg["usd"] += _judge_usage(judge) - usage0        # real Jev spend, from its ledger
    out = {m: round(v / n, 4) for m, v in agg.items() if m != "usd"}
    out["usd_per_1k"] = round(agg["usd"] / n * 1000, 4)   # cost per 1k queries
    return out


def _judge_usage(judge) -> float:
    """Dollars the judge's Jev client has spent so far (0 when there is no ledger)."""
    j = getattr(judge, "jev", None)
    u = getattr(j, "usage", None)
    return float(getattr(u, "cost_usd", 0.0) or 0.0)


def run_ablation(store: GraphStore, tasks: list[RetrievalTask] | None = None,
                 k: int = 5, weights: RerankWeights | None = None, judge=None) -> list[dict]:
    """Each row adds one layer. With a `judge` (judgments.RelevanceJudge) a final
    `+jev` row shows what the System One relevance feature adds on top."""
    retriever = HybridRetriever(store, weights=weights)
    tasks = tasks or generate_retrieval_benchmark(store)
    rows = []
    for label, cfg in ABLATION_CONFIGS:
        m = evaluate(retriever, tasks, cfg, k=k, weights=weights)
        rows.append({"config": label, "n": len(tasks), **m})
    if judge is not None:
        w = RerankWeights(**(weights or RerankWeights()).as_dict())
        if not w.judge:
            w.judge = JUDGE_WEIGHT_DEFAULT
        m = evaluate(retriever, tasks, RetrievalConfig(), k=k, weights=w, judge=judge)
        rows.append({"config": "+jev", "n": len(tasks), **m})
    return rows


JUDGE_WEIGHT_DEFAULT = 1.5   # starting weight for the judge feature; train_reranker tunes it


def print_ablation(rows: list[dict], k: int = 5) -> None:
    hdr = (f"{'config':<16}{'n':<5}{f'recall@{k}':<11}{f'ndcg@{k}':<10}"
           f"{'intrusion':<11}{'$/1k-q':<9}{'mrr':<7}")
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(f"{r['config']:<16}{r['n']:<5}{r['recall']:<11}{r['ndcg']:<10}"
              f"{r['intrusion']:<11}{r.get('usd_per_1k', 0):<9}{r['mrr']:<7}")


# --- reranker self-training (labels from the graph) ------------------------

def train_reranker(store: GraphStore, tasks: list[RetrievalTask] | None = None,
                   k: int = 5, passes: int = 2, judge=None) -> tuple[RerankWeights, dict]:
    """Coordinate-ascent fit of RerankWeights to maximize mean nDCG@k on a train
    split, evaluated on a held-out test split. No labels needed: the benchmark's
    gold comes from the graph. Deterministic (no randomness). With a `judge`, the
    System One relevance feature is learned like any other (its probabilities are
    cached per query so training does not re-spend)."""
    retriever = HybridRetriever(store)
    tasks = tasks or generate_retrieval_benchmark(store)
    train = [t for i, t in enumerate(tasks) if i % 2 == 0]
    test = [t for i, t in enumerate(tasks) if i % 2 == 1]
    cfg = RetrievalConfig(rerank=True, trace=True)
    judge = _CachedJudge(judge) if judge is not None else None

    weights = RerankWeights()
    fields = [f for f in weights.as_dict() if f != "judge" or judge is not None]
    multipliers = [0.0, 0.5, 1.5, 2.5]

    def score(w: RerankWeights, split) -> float:
        return evaluate(retriever, split, cfg, k=k, weights=w, judge=judge)["ndcg"]

    best = score(weights, train)
    for _ in range(passes):
        for f in fields:
            base = getattr(weights, f)
            for mult in multipliers:
                cand = RerankWeights(**weights.as_dict())
                setattr(cand, f, round(base * mult, 4) if base else mult)
                s = score(cand, train)
                if s > best:
                    best, weights = s, cand
    report = {
        "train_ndcg_default": score(RerankWeights(), train),
        "train_ndcg_trained": score(weights, train),
        "test_ndcg_default": score(RerankWeights(), test),
        "test_ndcg_trained": score(weights, test),
        "weights": weights.as_dict(),
    }
    return weights, report


class _CachedJudge:
    """Memoise judge calls per (query, candidate set) so coordinate ascent re-scores
    for free. Exposes `.jev` so cost accounting still sees the real ledger."""

    def __init__(self, judge):
        self.judge, self.cache = judge, {}
        self.jev = getattr(judge, "jev", None)

    def __call__(self, query, candidates):
        cands = list(candidates)
        key = (query, tuple(nid for nid, _ in cands))
        if key not in self.cache:
            self.cache[key] = self.judge(query, cands) or {}
        return self.cache[key]


# --- faithfulness ----------------------------------------------------------

def faithfulness(retrieved_ids: list[str], cited_ids: list[str]) -> float:
    """Upper bound on how grounded an answer can be: the fraction of the nodes the
    answer relies on that were actually present in the retrieved context. Low values
    flag hallucination risk (the agent cited something it was never shown)."""
    if not cited_ids:
        return 1.0
    present = sum(1 for c in cited_ids if c in set(retrieved_ids))
    return round(present / len(cited_ids), 4)
