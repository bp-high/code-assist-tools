"""Apply migrations — the "compose correction → corrected pair" step.

Two paths:
  - apply_codemods: deterministic regex rewrites for simple renames (the rule carries a
    `replacement`, e.g. feval= -> custom_metric=, .iteritems() -> .items()). Safe, free,
    reviewable as a diff.
  - apply_with_claude: hand the migration plan to Claude Code for the changes a regex
    can't safely make (np.float -> right dtype, df.append -> pd.concat). Opt-in, credits.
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


def apply_codemods(repo_dir: str, findings: list, kb: Optional[KnowledgeBase] = None,
                   dry_run: bool = True) -> list:
    """Rewrite the simple-rename findings (those whose rule has a `replacement`).
    Returns the edits; writes them unless dry_run."""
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
        changed = False
        for i, line in enumerate(lines, 1):
            rule = targets.get(i)
            if not rule:
                continue
            new = re.sub(rule.pattern, rule.replacement, line)
            if new != line:
                edits.append(Edit(rel, i, line.rstrip(), new.rstrip()))
                lines[i - 1] = new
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
