"""Almanac demo — zero installs, offline (bundled DB + sample project).

    python -m almanac.demo [path/to/repo]

Shows: parsed dependencies (loose flagged) -> version-aware deprecation scan ->
the migration nudge an agent would read -> the deterministic codemods it can apply."""
from __future__ import annotations

import os
import sys

from .fix import apply_codemods
from .manifests import parse_manifests
from .plan import render_nudge, render_report
from .scan import scan

SAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "fixtures", "sample-project")


def rule(t: str) -> None:
    print("\n" + "=" * 66 + f"\n{t}\n" + "=" * 66)


def main() -> None:
    repo = sys.argv[1] if len(sys.argv) > 1 else SAMPLE
    rule(f"1. dependencies in {os.path.basename(repo)} (loose = open upper bound = risk)")
    for d in parse_manifests(repo):
        tag = "PINNED" if d.pinned else ("LOOSE " if d.open_upper else "bounded")
        print(f"  [{tag}] {d.name:<16} {d.raw:<14} ({d.source})")

    findings = scan(repo)
    rule("2. version-aware scan — what breaks, and when")
    print(render_report(findings))

    rule("3. the nudge (CLAUDE.md the agent reads while editing)")
    print(render_nudge(findings))

    rule("4. deterministic codemods (simple renames) — dry run")
    edits = apply_codemods(repo, findings, dry_run=True)
    for e in edits:
        print(f"  {e.file}:{e.line}\n    - {e.before.strip()}\n    + {e.after.strip()}")
    print("\n  (complex migrations — np.float, df.append — go to `almanac fix --claude`)")


if __name__ == "__main__":
    main()
