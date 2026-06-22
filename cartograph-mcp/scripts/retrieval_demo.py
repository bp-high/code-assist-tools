"""Retrieval + context-engineering demo. Zero installs, in-memory backend.

    python scripts/retrieval_demo.py

Shows the system layers the JD says matter more than the prompt:
  - hybrid retrieval (lexical + dense + graph) vs lexical-only
  - the per-layer retrieval ablation, scored offline against graph-derived gold
  - reranker self-trained on graph labels (no human annotation)
  - deterministic-answer routing (skip the model) + adaptive budgeting
  - ranked, tiered, trace-grounded context packs + a contract-first pack
  - structural pattern search and a faithfulness check"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cartograph.context import build_contract_pack, build_smart_pack  # noqa: E402
from cartograph.eval_retrieval import (faithfulness, generate_retrieval_benchmark,  # noqa: E402
                                       print_ablation, run_ablation, train_reranker)
from cartograph.eval_tasks import contract_integrity  # noqa: E402
from cartograph.graphstore import InMemoryGraphStore  # noqa: E402
from cartograph.indexer import build_graph, load_facts_json  # noqa: E402
from cartograph.ranking import HybridRetriever, RetrievalConfig  # noqa: E402
from cartograph.router import route  # noqa: E402
from cartograph.runtime import fault_propagation, hot_paths  # noqa: E402

FIX = os.path.join(ROOT, "fixtures")
LEXICAL_ONLY = RetrievalConfig(dense=False, graph=False, rerank=False, trace=False)


def rule(t: str) -> None:
    print("\n" + "=" * 66 + f"\n{t}\n" + "=" * 66)


def main() -> None:
    store = InMemoryGraphStore()
    build_graph(store, load_facts_json(os.path.join(FIX, "grill.facts.json")),
                load_facts_json(os.path.join(FIX, "boutique.facts.json")))
    r = HybridRetriever(store)

    rule("1. hybrid retrieval vs lexical-only  ->  'flush redis cleaner'")
    print("  lexical-only (name match):")
    for h in r.search("flush redis cleaner", limit=4, config=LEXICAL_ONLY):
        print(f"    {h.name:<14} {h.kind}")
    print("  hybrid (lexical + dense + graph, reranked):")
    for h in r.search("flush redis cleaner", limit=4):
        print(f"    {h.name:<14} {h.kind:<10} {h.score:<7} [{h.why}]")
    print("  ^ hybrid recovers Cleaner (the interface) + Run (the caller); "
          "lexical can't (no shared tokens).")

    rule("2. per-layer retrieval ablation  (offline; graph is the gold label)")
    bench = generate_retrieval_benchmark(store)
    print(f"  {len(bench)} tasks auto-generated from graph structure\n")
    print_ablation(run_ablation(store, bench, k=5), k=5)
    print("  ^ each layer earns its place; the graph channel is the biggest jump.")

    rule("3. reranker self-trained on graph labels  (no human annotation)")
    _, rep = train_reranker(store, bench, k=5)
    print(f"  train nDCG: {rep['train_ndcg_default']} -> {rep['train_ndcg_trained']}   "
          f"test nDCG: {rep['test_ndcg_default']} -> {rep['test_ndcg_trained']}")

    rule("4. routing: skip the model when the graph answers exactly")
    for q in ["who calls FlushDB", "path from frontend to payment",
              "implement a Tile38 cleaner mirroring FlushDB"]:
        d = route(q)
        tag = f"GRAPH/{d.tool} (no model)" if d.deterministic else f"MODEL/{d.model} budget={d.budget_tokens}"
        print(f"  {q!r:<46} -> {tag}")

    rule("5. context pack: ranked + tiered + trace-grounded  (budget 350)")
    pack, ledger = build_smart_pack(store, "add a Tile38 cleaner like the redis FlushDB",
                                    budget_tokens=350, retriever=r)
    print(f"  {pack.total_tokens}/{pack.budget} tokens, truncated={pack.truncated}, "
          f"{len(pack.units)} units")
    for u in pack.units[:6]:
        print(f"    [{u.kind:<6}] {u.title}")
    print("  ^ 1 focus body + dependency *cards* (one-line skeletons), so the budget "
          "buys breadth: ranked neighbours, not whole files.")

    rule("6. contract-first pack  ->  checkout  (cross-service surface)")
    for u in build_contract_pack(store, "checkout").units:
        print(f"    {u.title}")
        for line in u.content.splitlines():
            print(f"        {line}")

    rule("7. structural pattern search  ->  'find code shaped like FlushDB'")
    fid = next(n for n in r.nodes if r.nodes[n]["name"] == "FlushDB")
    for h in r.find_similar(fid, limit=4):
        print(f"    {h.name:<14} {h.kind:<10} sim={h.score}")

    rule("8. faithfulness  (did the answer cite only what it was shown?)")
    retrieved = pack.citations
    print(f"  grounded answer (cites FlushDB, Cleaner): "
          f"{faithfulness(retrieved, retrieved[:2])}")
    print(f"  hallucinated answer (cites an un-retrieved node): "
          f"{faithfulness(retrieved, retrieved[:1] + ['sym:grill/Imaginary'])}")

    rule("9. trace fusion: runtime_edges overlay + fault propagation  (the novelty)")
    print("  hot paths (static deps annotated with production traffic):")
    for h in hot_paths(store, limit=3):
        print(f"    {h.src} -> {h.dst}  calls={h.call_count} p95={h.p95_ms}ms err={h.error_rate}%")
    print("  fault_propagation('frontend')  (rank root causes by proximity x error):")
    for c in fault_propagation(store, "frontend", limit=4):
        print(f"    {c.name:<10} {c.kind:<9} score={c.score}  via {' -> '.join(c.path)}")

    rule("10. contract integrity verifier  (cross-service, deterministic)")
    print(f"  intact graph -> violations: {contract_integrity(store)}")
    print("  (after a patch that drops an exposed RPC, this flags the orphaned consumers)")


if __name__ == "__main__":
    main()
