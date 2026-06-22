"""End-to-end smoke test. Runs with zero installs against the in-memory backend.

    python scripts/demo.py

Exercises: index two repos into one cross-repo graph, the graph-backed tools
(who_calls, context_pack, blast_radius, data_flow), the KG-generated grounding
QA, and the claude -p cost/latency parser."""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cartograph.eval_runner import parse_claude_result, print_ablation  # noqa: E402
from cartograph.eval_tasks import generate_grounding_qa  # noqa: E402
from cartograph.graphstore import SERVICE_DEP_KINDS, InMemoryGraphStore  # noqa: E402
from cartograph.indexer import build_graph, load_facts_json  # noqa: E402
from cartograph.retrieval import build_context_pack, compute_blast_radius  # noqa: E402

FIX = os.path.join(ROOT, "fixtures")


def rule(title: str) -> None:
    print("\n" + "=" * 64 + f"\n{title}\n" + "=" * 64)


def main() -> None:
    rule("1. INDEX  (grill + synthetic mesh -> one cross-repo graph)")
    store = InMemoryGraphStore()
    grill = load_facts_json(os.path.join(FIX, "grill.facts.json"))
    boutique = load_facts_json(os.path.join(FIX, "boutique.facts.json"))
    build_graph(store, grill, boutique)
    print(f"  indexed repos: {grill.repo} + {boutique.repo}")
    print(f"  graph: {store.stats()}")

    rule("2. who_calls  (deterministic, zero model calls)  ->  Assert")
    callers = [store.get_node(e.src).name
               for e in store.in_edges("sym:grill/Assertion") if e.kind.value == "CALLS"]
    print(f"  functions that invoke the Assertion step: {callers}")

    rule("3. context_pack  (graph-expanded, token-budgeted)  ->  Tile38 cleaner task")
    pack = build_context_pack(store, seeds=["FlushDB"], budget_tokens=400)
    print(f"  task: mirror FlushDB for Tile38")
    print(f"  tokens: {pack.total_tokens}/{pack.budget}  truncated={pack.truncated}")
    for u in pack.units:
        print(f"    [{u.kind:<8}] {u.title}")
    print(f"  citations: {pack.citations}")

    rule("4. blast_radius  (static + trace-fused)  ->  change payment service")
    br = compute_blast_radius(store, "payment")
    print(f"  impacted services : {br.impacted_services}")
    print(f"  impacted endpoints: {br.impacted_endpoints}")
    print(f"  observed hot paths (from traces):")
    for h in br.observed_hot_paths:
        print(f"    {h['from']} -> {h['to']}  "
              f"calls={h['call_count']} p95={h['p95_ms']}ms err={h['error_rate']}%")

    rule("5. data_flow  ->  frontend to payment")
    path = store.paths("svc:frontend", "svc:payment", SERVICE_DEP_KINDS, max_hops=8)
    print("  path: " + " -> ".join(store.get_node(p).name for p in path))

    rule("6. Track A grounding QA  (auto-generated, verifiable from the graph)")
    for qa in generate_grounding_qa(store, limit=4):
        print(f"  Q: {qa.question}\n  A: {qa.answer}  ({qa.kind})")

    rule("7. claude -p parser  (cost + latency from a sample agent payload)")
    sample = ('{"type":"result","subtype":"success","is_error":false,'
              '"result":"Added Tile38 cleaner and tests pass.",'
              '"total_cost_usd":0.0214,"duration_ms":18342,"num_turns":7,'
              '"session_id":"demo","modelUsage":{"claude-opus-4-8":{"inputTokens":31044,"outputTokens":1390}}}')
    r = parse_claude_result(sample)
    print(f"  ok={r.ok}  cost=${r.cost_usd}  latency={r.duration_ms}ms  turns={r.num_turns}")
    print(f"  model_usage={r.model_usage}")

    rule("8. Ablation table shape  (mocked rows; real run drives claude -p on/off)")
    mock = [
        {"task": "grill-tile38", "condition": "mcp_off", "passed": False,
         "cost_usd": 0.0461, "duration_ms": 41210, "num_turns": 14, "error": None},
        {"task": "grill-tile38", "condition": "mcp_on", "passed": True,
         "cost_usd": 0.0214, "duration_ms": 18342, "num_turns": 7, "error": None},
    ]
    print_ablation(mock)
    print("\n  (illustrative numbers: graph MCP on -> fewer turns, lower cost, passes)")


if __name__ == "__main__":
    main()
