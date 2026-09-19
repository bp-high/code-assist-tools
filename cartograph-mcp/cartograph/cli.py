"""Cartograph CLI: the entrypoint pyproject advertises.

    cartograph build  --facts fixtures/*.json --out graph.json     # offline, no deps
    cartograph index  --scip index.scip --repo grill --out graph.json
    cartograph serve  --graph graph.json                           # run the MCP server
    cartograph qa     --graph graph.json                           # graph-generated QA
    cartograph ablate --graph graph.json --repo ./grill            # claude -p on/off

`build` turns the pre-baked CodeFacts fixtures into a portable graph; `index` runs
the real SCIP path. Both persist a graph the MCP server loads, so wiring an agent
is: build -> point CARTOGRAPH_GRAPH at the file -> serve."""
from __future__ import annotations

import argparse
import json
import os
import sys

from .graphstore import InMemoryGraphStore, open_graph, save_graph
from .indexer import build_graph, ingest_contracts, ingest_traces, load_facts_json, load_scip_index


def _emit(store, out: str) -> None:
    written = save_graph(store, out)
    print(f"graph: {store.stats()}  ->  {written}")


def cmd_build(args: argparse.Namespace) -> int:
    store = InMemoryGraphStore()
    facts = [load_facts_json(p) for p in args.facts]
    build_graph(store, *facts)
    _emit(store, args.out)
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    facts = load_scip_index(args.scip, repo=args.repo, commit=args.commit)
    if args.contracts:
        facts = ingest_contracts(facts, args.contracts, service=args.repo)
    if args.traces:
        with open(args.traces) as fh:
            facts = ingest_traces(facts, json.load(fh))
    store = open_graph(args.out) if args.out.endswith(".kuzu") else InMemoryGraphStore()
    build_graph(store, facts)
    _emit(store, args.out)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    # server.py reads CARTOGRAPH_GRAPH at import, so set it before importing.
    os.environ["CARTOGRAPH_GRAPH"] = args.graph
    from .server import main as serve_main
    serve_main()
    return 0


def cmd_qa(args: argparse.Namespace) -> int:
    from .eval_tasks import generate_grounding_qa
    store = open_graph(args.graph)
    qa = generate_grounding_qa(store, limit=args.limit)
    if args.json:
        print(json.dumps([q.__dict__ for q in qa], indent=2))
    else:
        for q in qa:
            print(f"Q: {q.question}\nA: {q.answer}  ({q.kind})\n")
    return 0


def _jev_judge(args):
    """The System One relevance judge when --jev is given and a key is configured."""
    if not getattr(args, "jev", False):
        return None
    from .judgments import RelevanceJudge, load_jev
    j = load_jev()
    if j is None:
        print("--jev: TYPESAFE_API_KEY not set (or jev package missing); running without it.",
              file=sys.stderr)
        return None
    return RelevanceJudge(j)


def cmd_retrieval_eval(args: argparse.Namespace) -> int:
    from .eval_retrieval import generate_retrieval_benchmark, print_ablation, run_ablation
    store = open_graph(args.graph)
    bench = generate_retrieval_benchmark(store)
    print(f"retrieval benchmark: {len(bench)} tasks (gold derived from graph structure)\n")
    judge = _jev_judge(args)
    rows = run_ablation(store, bench, k=args.k, judge=judge)
    print_ablation(rows, k=args.k)
    if judge is not None:
        print(f"\njev usage: {judge.jev.usage.as_dict()}")
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(rows, fh, indent=2)
        print(f"\nrows -> {args.out}")
    return 0


def cmd_train_reranker(args: argparse.Namespace) -> int:
    from .eval_retrieval import train_reranker
    store = open_graph(args.graph)
    weights, report = train_reranker(store, k=args.k, judge=_jev_judge(args))
    for key in ("train_ndcg_default", "train_ndcg_trained",
                "test_ndcg_default", "test_ndcg_trained"):
        print(f"  {key}: {report[key]}")
    print(f"  weights: { {k: round(v, 3) for k, v in report['weights'].items()} }")
    with open(args.out, "w") as fh:
        json.dump(report["weights"], fh, indent=2)
    print(f"\nlearned weights -> {args.out}  "
          f"(use via CARTOGRAPH_RERANK_WEIGHTS={args.out})")
    return 0


def cmd_contract_check(args: argparse.Namespace) -> int:
    from .eval_tasks import contract_integrity
    store = open_graph(args.graph)
    violations = contract_integrity(store)
    if not violations:
        print("contract integrity: OK (graph closes; no dangling consumers or messages)")
        return 0
    print(f"contract integrity: {len(violations)} violation(s)")
    for v in violations:
        print(f"  {v}")
    return 1


def cmd_ablate(args: argparse.Namespace) -> int:
    from .eval_runner import ablation, print_ablation
    from .eval_tasks import GRILL_TASKS, go_test, grill_slt
    verify = {"go_test": lambda t, r, d: go_test(d),
              "grill_slt": lambda t, r, d: grill_slt(d)}.get(args.verify)
    jev = None
    if args.jev:
        from .judgments import load_jev
        jev = load_jev()
    rows = ablation(GRILL_TASKS, repo_dir=args.repo, mcp_config=args.mcp_config,
                    model=args.model, verify=verify, jev=jev)
    print_ablation(rows)
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(rows, fh, indent=2)
        print(f"\nrows -> {args.out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cartograph",
                                description="Service-level code knowledge graph for coding agents")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="build a graph from CodeFacts JSON fixtures (offline)")
    b.add_argument("--facts", nargs="+", required=True, help="one or more *.facts.json")
    b.add_argument("--out", default="graph.json", help="output graph (.json or .kuzu)")
    b.set_defaults(func=cmd_build)

    i = sub.add_parser("index", help="index a real SCIP file (+ optional proto/traces)")
    i.add_argument("--scip", required=True, help="path to index.scip (scip-go/scip-* output)")
    i.add_argument("--repo", required=True, help="repo label, e.g. grill")
    i.add_argument("--commit", default="HEAD")
    i.add_argument("--contracts", nargs="*", help="proto files for cross-service contracts")
    i.add_argument("--traces", help="OTel spans JSON for trace-fused edges")
    i.add_argument("--out", default="graph.json", help="output graph (.json or .kuzu)")
    i.set_defaults(func=cmd_index)

    s = sub.add_parser("serve", help="run the MCP server over a built graph")
    s.add_argument("--graph", default="graph.json")
    s.set_defaults(func=cmd_serve)

    q = sub.add_parser("qa", help="print graph-generated grounding QA")
    q.add_argument("--graph", default="graph.json")
    q.add_argument("--limit", type=int, default=10)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_qa)

    re_ = sub.add_parser("retrieval-eval", help="offline per-layer retrieval ablation (graph=gold)")
    re_.add_argument("--graph", default="graph.json")
    re_.add_argument("--k", type=int, default=5)
    re_.add_argument("--out", default=None, help="write rows to JSON")
    re_.add_argument("--jev", action="store_true", help="add a +jev row (System One relevance judge; needs TYPESAFE_API_KEY)")
    re_.set_defaults(func=cmd_retrieval_eval)

    tr = sub.add_parser("train-reranker", help="fit rerank weights on graph-derived labels")
    tr.add_argument("--graph", default="graph.json")
    tr.add_argument("--k", type=int, default=5)
    tr.add_argument("--out", default="rerank_weights.json")
    tr.add_argument("--jev", action="store_true", help="also learn the judge feature's weight (needs TYPESAFE_API_KEY)")
    tr.set_defaults(func=cmd_train_reranker)

    cc = sub.add_parser("contract-check", help="verify cross-service contract integrity")
    cc.add_argument("--graph", default="graph.json")
    cc.set_defaults(func=cmd_contract_check)

    a = sub.add_parser("ablate", help="run the graph-MCP-on/off ablation via claude -p")
    a.add_argument("--repo", required=True, help="checkout dir the agent edits")
    a.add_argument("--mcp-config", default=".mcp.json")
    a.add_argument("--model", default=None)
    a.add_argument("--verify", choices=["go_test", "grill_slt"], default=None)
    a.add_argument("--out", default=None, help="write rows to JSON")
    a.add_argument("--jev", action="store_true", help="route the model tier per task with Jev")
    a.set_defaults(func=cmd_ablate)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
