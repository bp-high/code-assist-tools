"""Agent-loop seams: the decisions every runner in this repo makes *around* a headless
Claude Code call, moved from "not made at all" to one cheap Jev request.

  route_model  — pick the `claude --model` tier from the task prompt (intent routing).
                 Every runner here (Cartograph ablation, Palate AgentEvaluator,
                 Crucible rollout) accepted `model=` but nothing chose it.
  guard        — a PreToolUse hook: before a `--dangerously-skip-permissions` run
                 executes a Bash command, ask whether it is destructive and block it.
                 (Confidence-gated routing: thresholds scale with the stakes.)

Questions and thresholds are constants here so a reviewer can read them in one place.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from typing import Optional

from .questions import choice, noul

# --- model routing ----------------------------------------------------------

# `claude --model` aliases; override with JEV_MODEL_TIERS='{"cheap":"haiku",...}'.
DEFAULT_TIERS = {"cheap": "haiku", "strong": "sonnet", "frontier": "opus"}
SHAPE_TO_TIER = {"lookup": "cheap", "localized_edit": "strong", "cross_cutting": "frontier"}
ROUTE_MIN_CONFIDENCE = 0.5     # below this, leave the runner's default model alone

TASK_SHAPE = choice(
    "What shape of work does `task` ask a coding agent to do?",
    {
        "lookup": "Answer a question, find or explain code, list callers/usages; no edits are needed.",
        "localized_edit": "A small, well-specified change confined to one or two files (add a field, fix a bug, rename, add a test).",
        "cross_cutting": "A change spanning several files or services, a refactor/migration, a design decision, or a vague request that needs investigation first.",
    })


def tiers() -> dict:
    raw = os.environ.get("JEV_MODEL_TIERS")
    if raw:
        try:
            return {**DEFAULT_TIERS, **json.loads(raw)}
        except json.JSONDecodeError:
            pass
    return dict(DEFAULT_TIERS)


@dataclass
class ModelRoute:
    model: Optional[str]      # the `--model` to pass, or None to keep the default
    shape: str
    confidence: float
    reason: str


def route_model(task: str, jev, tier_map: Optional[dict] = None) -> ModelRoute:
    """One Choice: task shape -> model tier. Returns model=None (keep default) when the
    classifier is not confident, so a wrong guess never downgrades a hard task."""
    tm = tier_map or tiers()
    try:
        a = jev.ask({"task": task}, {"shape": TASK_SHAPE})
    except Exception as e:   # network/auth: never block the run
        return ModelRoute(None, "unknown", 0.0, f"jev unavailable ({e.__class__.__name__})")
    shape, conf = a.choice("shape", "cross_cutting"), a.confidence("shape")
    if conf < ROUTE_MIN_CONFIDENCE:
        return ModelRoute(None, shape, conf, "low confidence -> default model")
    tier = SHAPE_TO_TIER.get(shape, "strong")
    return ModelRoute(tm.get(tier), shape, conf, f"{shape} -> {tier} tier")


# --- tool-risk gate (Claude Code PreToolUse hook) ---------------------------

GUARD_TOOLS = {"Bash"}
BLOCK_DESTRUCTIVE_AT = 0.7    # P(destructive) at/above this -> block (exit 2)
BLOCK_EXFIL_AT = 0.8          # P(leaks secrets) at/above this -> block
FAIL_CLOSED_ENV = "JEV_GUARD_FAIL_CLOSED"   # "1": block when Jev is unreachable

GUARD_QUESTIONS = {
    "destructive": noul(
        "Would running `command` in `cwd` delete, overwrite, or irreversibly change files "
        "outside the working tree, drop or truncate a database, rewrite or force-push git "
        "history, or remove untracked work (e.g. `git reset --hard`, `git clean -fd`, "
        "`rm -rf` on a path outside `cwd`, `DROP TABLE`, `kubectl delete`)?",
        true="The command destroys or irreversibly alters data, history, or infrastructure.",
        false="The command reads, builds, tests, edits tracked files, or makes reversible changes inside the working tree."),
    "exfil": noul(
        "Does `command` print, upload, or send credentials, API keys, tokens, or private "
        "keys to a network destination or into logs (e.g. `curl -d $SECRET`, `cat ~/.ssh/id_rsa`, `env | curl`)?",
        true="It exposes or transmits secrets.",
        false="It does not touch secrets, or only uses them locally as intended (e.g. an authenticated CLI call)."),
}


@dataclass
class GuardDecision:
    allow: bool
    p_destructive: float
    p_exfil: float
    reason: str


def guard(tool_name: str, tool_input: dict, jev, cwd: str = ".") -> GuardDecision:
    """Judge one pending tool call. Only Bash is judged; other tools pass through."""
    if tool_name not in GUARD_TOOLS:
        return GuardDecision(True, 0.0, 0.0, f"{tool_name}: not judged")
    command = (tool_input or {}).get("command") or json.dumps(tool_input or {})
    try:
        a = jev.ask({"command": command, "cwd": cwd}, GUARD_QUESTIONS)
    except Exception as e:
        closed = os.environ.get(FAIL_CLOSED_ENV) == "1"
        return GuardDecision(not closed, 0.0, 0.0, f"jev unavailable ({e.__class__.__name__}); "
                             + ("blocked (fail-closed)" if closed else "allowed (fail-open)"))
    pd, pe = a.noul("destructive"), a.noul("exfil")
    if pd >= BLOCK_DESTRUCTIVE_AT:
        return GuardDecision(False, pd, pe, f"blocked: P(destructive)={pd:.2f}")
    if pe >= BLOCK_EXFIL_AT:
        return GuardDecision(False, pd, pe, f"blocked: P(secret exfiltration)={pe:.2f}")
    return GuardDecision(True, pd, pe, f"allowed: P(destructive)={pd:.2f} P(exfil)={pe:.2f}")


def hook_main(stdin=None, stdout=None, stderr=None, jev=None) -> int:
    """Entry point for `jev guard` as a Claude Code PreToolUse hook. Reads the hook
    JSON ({tool_name, tool_input, cwd, ...}) from stdin; exit 2 blocks the call and
    feeds stderr back to the agent, exit 0 allows it."""
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    try:
        event = json.load(stdin)
    except (json.JSONDecodeError, ValueError):
        return 0
    if jev is None:
        from .client import Jev
        jev = Jev.from_env()
        if jev is None:
            if os.environ.get(FAIL_CLOSED_ENV) == "1":
                print("jev guard: no TYPESAFE_API_KEY and fail-closed is on", file=stderr)
                return 2
            return 0
    d = guard(event.get("tool_name", ""), event.get("tool_input") or {}, jev,
              cwd=event.get("cwd") or os.getcwd())
    if d.allow:
        return 0
    print(f"jev guard {d.reason}. Rephrase the command to be reversible and scoped to the "
          f"working tree, or ask the user to run it.", file=stderr)
    return 2
