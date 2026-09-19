"""Palate CLI.

    palate mine     --graph graph.json --out CLAUDE.md         # learn the house style
    palate optimize --graph graph.json --out playbook.md        # tune (coverage/token)

`--graph` is any code-graph snapshot JSON (a Cartograph graph.json, or your own).
`--llm` / `--reflect` turn on the Claude Code seam (rule rewriting / GEPA reflection);
they spend Agent-SDK credits, so they are opt-in. `--jev` turns on the System One seam
(noise pruning, semantic coverage, deep-section gating; needs TYPESAFE_API_KEY). The
live agent A/B (`palate.agent_eval.ab_test`) is kept out of the CLI so it is never run
by accident."""
from __future__ import annotations

import argparse
import json
import sys

from .conventions import build_seed_playbook, mine_conventions
from .graph import load_graph
from .optimize import optimize


def _jev(args):
    if not getattr(args, "jev", False):
        return None
    from .judgments import load_jev
    j = load_jev()
    if j is None:
        print("--jev: TYPESAFE_API_KEY not set (or jev package missing); running without it.",
              file=sys.stderr)
    return j


def cmd_mine(args: argparse.Namespace) -> int:
    graph = load_graph(args.graph)
    jev = _jev(args)
    convs = mine_conventions(graph, min_support=args.min_support)
    pb = build_seed_playbook(graph, name=args.name, min_support=args.min_support)
    if args.llm:
        from .reflect import ClaudeSummariser
        print("calling Claude Code to refine rule wording (spends credits)…", file=sys.stderr)
        summ = ClaudeSummariser(model=args.model, jev=jev)
        pb = summ.refine_playbook(pb, convs)
        if summ.dropped:
            print(f"  jev pruned {len(summ.dropped)} noise convention(s) before Claude: {summ.dropped}", file=sys.stderr)
    elif jev is not None:
        from .judgments import prune_noise
        pb, dropped = prune_noise(pb, convs, jev)
        print(f"  jev pruned {len(dropped)} noise convention(s): {dropped}", file=sys.stderr)
    with open(args.out, "w") as fh:
        fh.write(pb.render())
    by_kind: dict = {}
    for c in convs:
        by_kind[c.kind] = by_kind.get(c.kind, 0) + 1
    print(f"mined {len(convs)} conventions ({pb.tokens} tokens) -> {args.out}")
    print("  by kind:", by_kind)
    for c in convs[:8]:
        print(f"  [{c.kind:<9}] w={c.weight:<4} {c.statement[:84]}")
    return 0


def cmd_author(args: argparse.Namespace) -> int:
    graph = load_graph(args.graph)
    if args.deep:
        from .deep import author_deep
        if not args.repo:
            print("--deep needs --repo (the checkout) so Claude Code can read files.", file=sys.stderr)
            return 2
        print("authoring a deep CLAUDE.md via Claude Code (spends credits)…", file=sys.stderr)
        only = args.sections.split(",") if args.sections else None
        doc = author_deep(graph, repo_dir=args.repo, name=args.name, model=args.model, sections=only,
                          jev=_jev(args), max_sections=args.max_sections)
    else:
        from .document import build_document
        doc = build_document(graph, name=args.name)
    with open(args.out, "w") as fh:
        fh.write(doc.render())
    print(f"{'deep ' if args.deep else 'structured '}playbook -> {args.out}  "
          f"({len(doc.sections)} sections, ~{doc.tokens} tokens)")
    return 0


def cmd_optimize(args: argparse.Namespace) -> int:
    graph = load_graph(args.graph)
    reflector = None
    if args.reflect:
        from .reflect import ClaudeReflector
        print("GEPA reflection via Claude Code enabled (spends credits)…", file=sys.stderr)
        reflector = ClaudeReflector(conventions=mine_conventions(graph), model=args.model)
    pb, rep = optimize(graph, name=args.name, rounds=args.rounds, lam=args.lam,
                       reflector=reflector, jev=_jev(args))
    with open(args.out, "w") as fh:
        fh.write(pb.render())
    print(f"optimized playbook -> {args.out}  ({len(pb.rules)} rules, {pb.tokens} tokens)\n")
    hdr = f"{'config':<22}{'coverage':<11}{'tokens':<9}{'score':<8}"
    print(hdr + "\n" + "-" * len(hdr))
    for label, r in [("generic (base only)", rep.generic),
                     ("dump-all (every conv)", rep.dump_all), ("OPTIMIZED", rep.optimized)]:
        print(f"{label:<22}{r.accuracy:<11}{r.tokens:<9}{r.score:<8}")
    save = max(rep.dump_all.tokens - rep.optimized.tokens, 0)
    extra = f", {rep.reflected} LLM edits tried" if reflector else ""
    print(f"\n{rep.conventions} conventions, {rep.tasks} graph-derived tasks{extra}. "
          f"Optimized keeps {rep.optimized.accuracy:.0%} coverage at {save} fewer tokens "
          f"than dumping everything.")
    if args.save_report:
        with open(args.save_report, "w") as fh:
            json.dump({"generic": rep.generic.__dict__, "dump_all": rep.dump_all.__dict__,
                       "optimized": rep.optimized.__dict__, "frontier": rep.frontier}, fh, indent=2)
        print(f"report -> {args.save_report}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="palate",
                                description="Per-codebase agent-config optimizer (standalone; pairs with Cartograph)")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mine", help="mine the codebase's conventions into a CLAUDE.md")
    m.add_argument("--graph", required=True, help="code-graph snapshot JSON")
    m.add_argument("--out", default="CLAUDE.md")
    m.add_argument("--name", default="Repo")
    m.add_argument("--min-support", type=int, default=2)
    m.add_argument("--llm", action="store_true", help="refine rule wording via Claude Code (credits)")
    m.add_argument("--model", default=None)
    m.add_argument("--jev", action="store_true", help="prune noise conventions with Jev (needs TYPESAFE_API_KEY)")
    m.set_defaults(func=cmd_mine)

    a = sub.add_parser("author", help="author a deeper, sectioned CLAUDE.md (project map, extension points, components)")
    a.add_argument("--graph", required=True, help="code-graph snapshot JSON")
    a.add_argument("--out", default="CLAUDE.md")
    a.add_argument("--name", default="Repo")
    a.add_argument("--deep", action="store_true", help="Claude Code reads the repo and deepens each section (credits)")
    a.add_argument("--repo", default=None, help="checkout dir (required with --deep)")
    a.add_argument("--sections", default=None, help="comma-separated section titles to deepen (default: all)")
    a.add_argument("--model", default=None)
    a.add_argument("--jev", action="store_true", help="with --deep: let Jev pick the sections worth a Claude pass")
    a.add_argument("--max-sections", type=int, default=4, help="with --deep --jev: how many sections to deepen")
    a.set_defaults(func=cmd_author)

    o = sub.add_parser("optimize", help="optimize the playbook for coverage-per-token")
    o.add_argument("--graph", required=True, help="code-graph snapshot JSON")
    o.add_argument("--out", default="playbook.md")
    o.add_argument("--name", default="Repo")
    o.add_argument("--rounds", type=int, default=6)
    o.add_argument("--lam", type=float, default=0.15, help="token penalty (higher = smaller playbook)")
    o.add_argument("--reflect", action="store_true", help="GEPA reflection via Claude Code (credits)")
    o.add_argument("--model", default=None)
    o.add_argument("--save-report", default=None)
    o.add_argument("--jev", action="store_true", help="prune noise + judge LLM rules' coverage semantically with Jev")
    o.set_defaults(func=cmd_optimize)
    return p


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
