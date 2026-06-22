"""Palate demo — zero installs, standalone.

    python -m palate.demo

Mines the sample codebase's conventions, renders a CLAUDE.md, then runs the GEPA-style
optimizer to find the minimal high-coverage playbook, scored against graph-derived
tasks. Pass a real graph to see it on real code:

    python -m palate.demo path/to/graph.json"""
from __future__ import annotations

import os
import sys

from .conventions import mine_conventions
from .graph import CodeGraph
from .optimize import optimize

SAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "fixtures", "sample.graph.json")


def rule(t: str) -> None:
    print("\n" + "=" * 66 + f"\n{t}\n" + "=" * 66)


def run(graph, label: str) -> None:
    rule(f"{label}: mined conventions (the 'taste')")
    convs = mine_conventions(graph)
    by: dict = {}
    for c in convs:
        by[c.kind] = by.get(c.kind, 0) + 1
    print(f"  {len(convs)} conventions {by}")
    for c in convs[:6]:
        print(f"    [{c.kind:<9}] w={c.weight:<4} {c.statement[:78]}")

    rule(f"{label}: GEPA-style optimize (coverage vs tokens)")
    pb, rep = optimize(graph)
    print(f"  {'config':<22}{'coverage':<11}{'tokens':<9}score")
    print(f"  {'-'*48}")
    for lbl, r in [("generic (base only)", rep.generic),
                   ("dump-all (every conv)", rep.dump_all), ("OPTIMIZED", rep.optimized)]:
        print(f"  {lbl:<22}{r.accuracy:<11}{r.tokens:<9}{r.score}")
    saved = rep.dump_all.tokens - rep.optimized.tokens
    print(f"\n  -> keeps {rep.optimized.accuracy:.0%} coverage at {saved} fewer tokens than "
          f"dumping everything ({rep.tasks} tasks, {rep.conventions} conventions).")
    print(f"  coverage/token frontier: {rep.frontier[:6]}")


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else SAMPLE
    graph = CodeGraph.load(path)
    run(graph, os.path.basename(path))
    rule("rendered CLAUDE.md (optimized)")
    pb, _ = optimize(graph)
    print(pb.render())
    print("LLM seam (opt-in, spends credits):")
    print("  palate mine --graph G --llm           # Claude Code refines rule wording")
    print("  palate optimize --graph G --reflect    # Claude Code = GEPA reflection engine")


if __name__ == "__main__":
    main()
