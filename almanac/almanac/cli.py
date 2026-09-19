"""Almanac CLI.

    almanac scan   --repo .                    # version-aware deprecation report
    almanac nudge  --repo . --out CLAUDE.md     # migration guidance the agent reads
    almanac fix    --repo . [--apply] [--claude]  # codemod simple renames, or drive Claude Code
    almanac ingest --package numpy --source CHANGELOG.md [--llm]   # grow the DB from a changelog

`scan`/`nudge`/`fix --apply` (codemods) are deterministic & free. `--claude` and
`ingest --llm` use Claude Code (spend credits). `--jev` (needs TYPESAFE_API_KEY) adds
System One judgments: receiver confirmation for fuzzy scan hits, changelog-line
classification before Claude, and a safety gate on codemods."""
from __future__ import annotations

import argparse
import sys

from .knowledge import KnowledgeBase
from .manifests import parse_manifests
from .plan import render_nudge, render_report, summarize
from .scan import scan


def _load(args) -> KnowledgeBase:
    return KnowledgeBase.load(getattr(args, "db", None) or None)


def _jev(args):
    if not getattr(args, "jev", False):
        return None
    from .judgments import load_jev
    j = load_jev()
    if j is None:
        print("--jev: TYPESAFE_API_KEY not set (or jev package missing); running without it.",
              file=sys.stderr)
    return j


def cmd_scan(args) -> int:
    jev = _jev(args)
    findings = scan(args.repo, kb=_load(args), jev=jev)
    print(render_report(findings, show_low=args.low))
    if jev is not None:
        judged = [f for f in findings if f.jev_p >= 0]
        promoted = sum(1 for f in judged if f.confidence != "low")
        print(f"\njev: {len(judged)} fuzzy match(es) judged, {promoted} confirmed; "
              f"usage {jev.usage.as_dict()}")
    return 1 if any(f.severity == "high" and f.confidence != "low" for f in findings) else 0


def cmd_deps(args) -> int:
    for d in parse_manifests(args.repo):
        tag = "PINNED" if d.pinned else ("LOOSE" if d.open_upper else "bounded")
        print(f"  {d.name:<20} {d.raw:<16} [{tag}]  ({d.source})")
    return 0


def cmd_nudge(args) -> int:
    import os
    deps = parse_manifests(args.repo)
    findings = scan(args.repo, kb=_load(args), deps=deps, jev=_jev(args))
    text = render_nudge(findings, deps=deps, repo_name=os.path.basename(os.path.abspath(args.repo)))
    with open(args.out, "w") as fh:
        fh.write(text)
    actionable = [f for f in findings if f.confidence != "low"]
    high = sum(1 for f in actionable if f.severity == "high")
    print(f"wrote {args.out}: {len(actionable)} actionable finding(s) ({high} must-fix), "
          f"{len(findings) - len(actionable)} low-confidence hidden")
    return 0


def cmd_fix(args) -> int:
    kb = _load(args)
    jev = _jev(args)
    findings = scan(args.repo, kb=kb, jev=jev)
    if args.claude:
        from .fix import apply_with_claude
        print("driving Claude Code to apply the migration (spends credits)…", file=sys.stderr)
        out = apply_with_claude(args.repo, findings, model=args.model)
        print(out or "claude run failed")
        return 0
    from .fix import apply_codemods
    edits = apply_codemods(args.repo, findings, kb=kb, dry_run=not args.apply, jev=jev)
    if not edits:
        print("no simple-rename codemods to apply (the rest need --claude or manual migration).")
        return 0
    safe = [e for e in edits if e.safe]
    held = [e for e in edits if not e.safe]
    print(f"{'applied' if args.apply else 'would apply'} {len(safe)} codemod(s):")
    for e in safe:
        tag = f"  [jev p_safe={e.p_safe}]" if e.p_safe >= 0 else ""
        print(f"  {e.file}:{e.line}{tag}\n    - {e.before.strip()}\n    + {e.after.strip()}")
    if held:
        print(f"\nheld back {len(held)} edit(s) Jev judged unsafe (use --claude or migrate by hand):")
        for e in held:
            print(f"  {e.file}:{e.line}  [p_safe={e.p_safe}]  {e.before.strip()}")
    if not args.apply:
        print("\nre-run with --apply to write these changes.")
    return 0


def cmd_ingest(args) -> int:
    from .changelog import ingest
    from .knowledge import _DATA
    added = ingest(args.package, args.source, args.db or _DATA, llm=args.llm, model=args.model,
                   jev=_jev(args))
    print(f"ingested {added} new rule(s) for {args.package} from {args.source}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="almanac",
                                description="Dependency deprecation & breaking-change tracker for coding agents")
    p.add_argument("--db", default=None, help="deprecation DB JSON (default: bundled)")
    p.add_argument("--jev", action="store_true",
                   help="use Jev (System One) to confirm fuzzy hits, classify changelog lines, gate codemods")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="version-aware deprecation/breaking-change report")
    s.add_argument("--repo", default=".")
    s.add_argument("--low", action="store_true", help="also show low-confidence (fuzzy-pattern) matches")
    s.set_defaults(func=cmd_scan)

    d = sub.add_parser("deps", help="list parsed dependencies and which are loose")
    d.add_argument("--repo", default=".")
    d.set_defaults(func=cmd_deps)

    n = sub.add_parser("nudge", help="write a CLAUDE.md of migration guidance for the agent")
    n.add_argument("--repo", default=".")
    n.add_argument("--out", default="CLAUDE.almanac.md")
    n.set_defaults(func=cmd_nudge)

    f = sub.add_parser("fix", help="apply simple-rename codemods, or drive Claude Code")
    f.add_argument("--repo", default=".")
    f.add_argument("--apply", action="store_true", help="write codemods (default: dry-run)")
    f.add_argument("--claude", action="store_true", help="drive Claude Code to migrate (credits)")
    f.add_argument("--model", default=None)
    f.set_defaults(func=cmd_fix)

    i = sub.add_parser("ingest", help="grow the DB from a library changelog")
    i.add_argument("--package", required=True)
    i.add_argument("--source", required=True, help="changelog URL or local file")
    i.add_argument("--llm", action="store_true", help="structure with Claude Code (credits)")
    i.add_argument("--model", default=None)
    i.set_defaults(func=cmd_ingest)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
