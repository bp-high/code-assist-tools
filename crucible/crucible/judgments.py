"""Jev (System One) judgments for Crucible — every question and threshold in one place.

Seams (each a no-op when `jev` is None):
  triage_tasks     tasks.py    per task-worthy commit: kind (feature/bugfix/refactor/
                               chore/revert), is the subject a usable prompt, difficulty
                               -> drops junk tasks, annotates the rest for curricula
  progress_score   reward.py   when tests fail: how close is the agent's patch to the
                               gold patch -> a denser shaped reward than file overlap
  route_model      runner.py   (from jev.agent) pick the `--model` tier per task prompt
"""
from __future__ import annotations

import os
import sys
from typing import Iterable, Optional


def load_jev():
    """Shared Jev client or None (CRUCIBLE_JEV=0 forces it off)."""
    if os.environ.get("CRUCIBLE_JEV", "1") == "0":
        return None
    try:
        from jev import Jev
    except ImportError:
        sibling = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "jev")
        if os.path.isdir(sibling) and sibling not in sys.path:
            sys.path.insert(0, sibling)
        try:
            from jev import Jev
        except ImportError:
            return None
    return Jev.from_env()


def _q():
    from jev import batched, choice, noul, score
    return batched, choice, noul, score


# --- task triage -----------------------------------------------------------

KIND_CRITERIA = {
    "feature": "Adds new behaviour, an API, a command, or an integration.",
    "bugfix": "Corrects incorrect behaviour; the tests pin the fix.",
    "refactor": "Restructures code without changing behaviour (rename, extract, move).",
    "chore": "Version bump, dependency update, formatting, CI/config, generated files, typo.",
    "revert": "Undoes an earlier commit.",
    "other": "None of the above, or unclear.",
}
DROP_KINDS = {"chore", "revert"}
DROP_KIND_MIN_CONFIDENCE = 0.6   # only drop on a confident classification
PROMPT_OK_THRESHOLD = 0.4        # P(subject is a usable task prompt) below this -> drop
DIFFICULTY_LEVELS = [
    "Trivial: a one-line or mechanical change.",
    "Small: a localized change inside one function or file.",
    "Moderate: several functions or files must change together.",
    "Large: cross-cutting, needs design decisions or touches many subsystems.",
]
TRIAGE_BATCH = 20


def triage_tasks(tasks: Iterable, jev, batch: int = TRIAGE_BATCH) -> list:
    """Judge each task's commit subject + file split. Returns the kept tasks with
    `kind`, `prompt_quality` and `difficulty` filled in."""
    batched, choice, noul, score = _q()
    kept: list = []
    for chunk in batched(list(tasks), batch):
        state = {"commits": [{"id": i, "subject": t.prompt, "code_files": t.code_files,
                              "test_files": t.test_files} for i, t in enumerate(chunk)]}
        qs = {}
        for i in range(len(chunk)):
            qs[f"kind_{i}"] = choice(f"What kind of change is `commits[{i}]`?", KIND_CRITERIA)
            qs[f"prompt_{i}"] = noul(
                f"Could an engineer who reads only `commits[{i}].subject` (plus the test files) "
                "understand what to implement well enough to attempt it?",
                true="The subject names the behaviour or fix concretely.",
                false="The subject is vague, internal shorthand, or content-free (e.g. 'wip', 'fix', 'update').")
            qs[f"difficulty_{i}"] = score(f"How hard is `commits[{i}]` to implement from its subject and file list?",
                                          DIFFICULTY_LEVELS)
        try:
            a = jev.ask(state, qs)
        except Exception:
            kept.extend(chunk)
            continue
        for i, t in enumerate(chunk):
            kind, kconf = a.choice(f"kind_{i}", "other"), a.confidence(f"kind_{i}")
            p_ok = a.noul(f"prompt_{i}")
            if kind in DROP_KINDS and kconf >= DROP_KIND_MIN_CONFIDENCE:
                continue
            if p_ok < PROMPT_OK_THRESHOLD:
                continue
            t.kind, t.prompt_quality = kind, round(p_ok, 3)
            t.difficulty = round(a.score(f"difficulty_{i}"), 3)
            kept.append(t)
    return kept


# --- progress reward -------------------------------------------------------

PROGRESS_LEVELS = [
    "Unrelated: the patch does not attempt what the gold patch does.",
    "Right place: it edits the right functions or files but the logic is wrong or missing.",
    "Partially correct: part of the gold change is present and correct; something is missing or wrong.",
    "Equivalent: it achieves what the gold patch achieves, possibly written differently.",
]
MAX_PATCH_CHARS = 10000


def progress_score(patch: str, gold_patch: str, jev) -> Optional[float]:
    """0..1: how far the agent's patch is toward the gold patch (Score / top level).
    None on failure so the caller keeps the file-overlap reward."""
    _, _, _, score = _q()
    state = {"agent_patch": (patch or "")[:MAX_PATCH_CHARS], "gold_patch": (gold_patch or "")[:MAX_PATCH_CHARS]}
    try:
        a = jev.ask(state, {"progress": score(
            "Compare `agent_patch` with `gold_patch` (the change the project's tests expect). "
            "How much of the gold change does the agent's patch achieve?", PROGRESS_LEVELS)})
    except Exception:
        return None
    return round(a.score("progress") / (len(PROGRESS_LEVELS) - 1), 4)
