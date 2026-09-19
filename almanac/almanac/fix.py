"""Apply migrations — the "compose correction → corrected pair" step.

Two paths:
  - apply_codemods: deterministic regex rewrites for simple renames (the rule carries a
    `replacement`, e.g. feval= -> custom_metric=, .iteritems() -> .items()). Safe, free,
    reviewable as a diff.
  - apply_with_claude: hand the migration plan to Claude Code for the changes a regex
    can't safely make (np.float -> right dtype, df.append -> pd.concat). Opt-in, credits.

With a Jev client (`jev=`), every codemod edit is judged before it is written
(judgments.judge_codemods): edits below SAFE_THRESHOLD are returned with `safe=False`
and left for Claude, so a regex never rewrites the wrong receiver.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional

from .knowledge import KnowledgeBase
from .plan import render_nudge


@dataclass
class Edit:
    file: str
    line: int
    before: str
    after: str
    safe: bool = True          # False: Jev judged the rewrite unsafe; not written
    p_safe: float = -1.0       # P(safe) when judged; -1 = not judged


def apply_codemods(repo_dir: str, findings: list, kb: Optional[KnowledgeBase] = None,
                   dry_run: bool = True, jev=None) -> list:
    """Rewrite the simple-rename findings (those whose rule has a `replacement`).
    Returns the edits (unsafe ones flagged, never written); writes the safe ones
    unless dry_run."""
    kb = kb or KnowledgeBase.load()
    rule_by_id = {r.id: r for r in kb.rules}
    # group target lines per file for rules that have a replacement
    by_file: dict = {}
    for f in findings:
        rule = rule_by_id.get(f.rule_id)
        if rule and rule.replacement is not None:
            by_file.setdefault(f.file, []).append((f.line, rule))

    edits: list = []
    for rel, items in by_file.items():
        path = os.path.join(repo_dir, rel)
        try:
            with open(path) as fh:
                lines = fh.readlines()
        except OSError:
            continue
        targets = {ln: rule for ln, rule in items}
        proposed: list = []
        for i, line in enumerate(lines, 1):
            rule = targets.get(i)
            if not rule:
                continue
            new = re.sub(rule.pattern, rule.replacement, line)
            if new != line:
                proposed.append((Edit(rel, i, line.rstrip(), new.rstrip()), new))
        if jev is not None and proposed:
            from .judgments import SAFE_THRESHOLD, judge_codemods
            probs = judge_codemods([e for e, _ in proposed], jev)
            for idx, (e, _) in enumerate(proposed):
                if idx in probs:
                    e.p_safe = round(probs[idx], 3)
                    e.safe = probs[idx] >= SAFE_THRESHOLD
        changed = False
        for e, new in proposed:
            edits.append(e)
            if e.safe:
                lines[e.line - 1] = new
                changed = True
        if changed and not dry_run:
            with open(path, "w") as fh:
                fh.writelines(lines)
    return edits


def compose_fix_request(findings: list) -> str:
    """The prompt for Claude Code to apply the migrations a codemod can't."""
    return (
        "Migrate this repository's deprecated dependency usage. Apply these changes "
        "exactly, preserving all other behaviour; make the minimal edit per site:\n\n"
        + render_nudge(findings)
        + "\nAfter editing, run the test suite if one exists and report what you changed.")


def apply_with_claude(repo_dir: str, findings: list, model: Optional[str] = None) -> Optional[str]:
    """Drive Claude Code to apply the full migration (spends credits)."""
    from ._llm import run_claude
    return run_claude(compose_fix_request(findings), cwd=repo_dir, model=model,
                      allowed_tools="Read,Edit,Grep,Glob,Bash", timeout=600,
                      system="You are migrating deprecated dependency APIs. Minimal, correct edits only.")
