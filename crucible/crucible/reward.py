"""Reward functions for a Crucible task.

Primary signal is execution-based and verifiable (Agent-RLVR): do the commit's tests
pass after the agent's patch? Below that, a shaped localization signal — did the agent
edit the files the gold solution touched — gives partial credit and a dense gradient for
RL. The localization reward can be sharpened with Cartograph's graph-derived blast radius,
and with a Jev client the partial credit also includes a `progress` judgment of the
agent's patch against the gold patch (judgments.progress_score) — a denser gradient
than file overlap, while passing tests still dominates."""
from __future__ import annotations

import subprocess
from typing import Optional


# --- pure signals ----------------------------------------------------------

def file_overlap(predicted: list, gold: list) -> float:
    """Jaccard of edited file sets."""
    p, g = set(predicted), set(gold)
    return len(p & g) / len(p | g) if (p or g) else 1.0


def localization_recall(predicted: list, gold: list) -> float:
    """Fraction of the gold files the agent actually edited."""
    g = set(gold)
    return len(set(predicted) & g) / len(g) if g else 1.0


def shaped_reward(passed: bool, predicted_files: list, gold_files: list,
                  applied: bool = True, progress: Optional[float] = None) -> dict:
    """Aggregate reward in [0,1]: tests passing dominates; otherwise partial credit for
    applying and for localizing to the right files, split with `progress` (0..1, how
    close the patch is to the gold change) when a judge supplied one."""
    loc = localization_recall(predicted_files, gold_files)
    if passed:
        total = 1.0
    elif not applied:
        total = 0.0
    elif progress is None:
        total = 0.1 + 0.4 * loc
    else:
        total = 0.1 + 0.2 * loc + 0.2 * progress
    out = {"reward": round(total, 4), "passed": passed, "applied": applied,
           "localization": round(loc, 4),
           "overlap": round(file_overlap(predicted_files, gold_files), 4)}
    if progress is not None:
        out["progress"] = round(progress, 4)
    return out


# --- execution seams -------------------------------------------------------

def patch_applies(worktree: str, patch: str) -> bool:
    try:
        p = subprocess.run(["git", "apply", "--check", "-"], cwd=worktree,
                           input=patch, capture_output=True, text=True, timeout=60)
        return p.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def run_verifier(worktree: str, command: str, timeout: int = 600) -> bool:
    """Run the task's test command; True == tests pass."""
    try:
        p = subprocess.run(command, cwd=worktree, shell=True,
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


# --- optional Cartograph-graph localization --------------------------------

def graph_localization(graph_path: str, seed: str, touched_files: list) -> Optional[dict]:
    """Score the agent's edits against the graph-derived blast radius of `seed`
    (Cartograph's weak-oracle-resistant verifier). None if Cartograph isn't installed."""
    try:
        from cartograph.eval_tasks import blast_radius_precision
        from cartograph.graphstore import open_graph
    except Exception:
        return None
    return blast_radius_precision(open_graph(graph_path), seed, set(touched_files))
