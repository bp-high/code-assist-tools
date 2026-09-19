"""Claude Code as the LLM — summariser + GEPA reflection engine.

This is the live seam that addresses Palate's two heuristic limits:

  1. ClaudeSummariser — the deterministic miner produces terse, sometimes noisy rule
     text. Claude Code rewrites a convention's *evidence* into one crisp, imperative
     house-style rule (and can drop noise like a spurious `Main…` naming rule).

  2. ClaudeReflector — GEPA's core is *reflection*: read eval feedback in natural
     language, then propose targeted textual mutations. Here Claude Code reads the
     current playbook plus its weak spots (conventions the failing tasks needed but the
     playbook didn't cover) and returns rule edits, which the optimizer scores and
     Pareto-selects like any other candidate. So Claude Code is the mutation operator,
     grounded in GEPA, while the Pareto loop and the eval signal stay deterministic.

Both shell out to `claude -p ... --output-format json` (like Cartograph's eval runner)
and never run unless you ask for them — they spend Agent-SDK credits. Offline, the
optimizer falls back to deterministic operators, so tests stay green and free.

With a Jev client (`jev=`), the summariser first asks one cheap System One question
per convention — "is this noise?" — and only spends a Claude call on the keepers
(judgments.judge_noise). Claude used to make that call with a `SKIP` branch."""
from __future__ import annotations

import json
import re
import subprocess
from typing import Optional

from .playbook import Playbook, Rule

_SYSTEM = ("You are a senior engineer codifying a repository's house style for an AI "
           "coding agent. Be terse and imperative. Output only what is asked.")


def run_claude(prompt: str, *, model: Optional[str] = None, timeout: int = 120,
               cwd: str = ".", system: str = _SYSTEM,
               allowed_tools: Optional[str] = None) -> Optional[str]:
    """One headless Claude Code call. Returns the result text, or None on failure.
    Pass allowed_tools (e.g. "Read,Grep,Glob") to let it read the repo in print mode.
    Uses your subscription unless ANTHROPIC_API_KEY is set."""
    argv = ["claude", "-p", prompt, "--output-format", "json",
            "--append-system-prompt", system]
    if allowed_tools:
        argv += ["--allowedTools", allowed_tools]
    if model:
        argv += ["--model", model]
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0 and not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout).get("result", "").strip()
    except (json.JSONDecodeError, AttributeError):
        return proc.stdout.strip() or None


def _extract_json_array(text: str) -> list:
    """Lenient parse: pull the first [...] array out of an LLM response."""
    if not text:
        return []
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


class ClaudeSummariser:
    """Rewrites a mined convention's evidence into a crisp rule via Claude Code."""

    def __init__(self, model: Optional[str] = None, cwd: str = ".", jev=None):
        self.model, self.cwd, self.jev = model, cwd, jev
        self.dropped: list = []          # convention ids the Jev noise gate removed

    def rewrite(self, convention) -> Optional[Rule]:
        # Note: never expose Palate's internal `kind`/ids to the model — it leaks into
        # output (e.g. "layout-kind code"). Give only the human statement + examples.
        ex = f" Examples: {', '.join(convention.examples)}." if convention.examples else ""
        prompt = (
            f"A repository convention was detected:\n  {convention.statement}{ex}\n"
            f"Rewrite it as ONE imperative house-style rule for a coding agent, <= 16 "
            f"words, no statistics or counts. If it reads like noise (e.g. an accidental "
            f"name prefix or a per-folder triviality), reply exactly SKIP. "
            f"Output only the rule or SKIP.")
        out = run_claude(prompt, model=self.model, cwd=self.cwd)
        if not out or out.strip().upper().startswith("SKIP"):
            return None
        return Rule(id=convention.id, text=out.strip().lstrip("- ").strip(),
                    tags=(convention.id,), source="llm")

    def refine_playbook(self, playbook: Playbook, conventions) -> Playbook:
        conventions = list(conventions)
        if self.jev is not None:
            from .judgments import prune_noise
            playbook, self.dropped = prune_noise(playbook, conventions, self.jev)
        by_id = {c.id: c for c in conventions}
        rules = []
        for r in playbook.rules:
            conv = by_id.get(r.id)
            new = self.rewrite(conv) if conv else None
            rules.append(new or r)
        return playbook.with_rules(rules)


class ClaudeReflector:
    """GEPA reflective-mutation operator, powered by Claude Code. Conforms to the
    optimizer's `Reflector` protocol: reflect(playbook, weak) -> list[Rule]."""

    def __init__(self, conventions=None, model: Optional[str] = None, cwd: str = ".",
                 max_edits: int = 3):
        self.by_id = {c.id: c for c in (conventions or [])}
        self.model, self.cwd, self.max_edits = model, cwd, max_edits

    def reflect(self, playbook: Playbook, weak: list) -> list:
        current = "\n".join(f"- ({r.id}) {r.text}" for r in playbook.rules) or "(none)"
        weak_ev = "\n".join(f"- {wid}: {self.by_id[wid].statement}"
                            for wid in weak if wid in self.by_id) or "(none missing)"
        prompt = (
            "Here is an AI coding agent's house-style playbook for a repository:\n"
            f"{current}\n\n"
            "Static analysis says these conventions are needed but under-covered:\n"
            f"{weak_ev}\n\n"
            f"Propose up to {self.max_edits} edits that raise coverage and/or sharpen "
            "wording without bloating tokens. Reply ONLY with a JSON array of "
            '{"id": "...", "text": "...", "tags": ["..."]} objects. Reuse an existing '
            "id to rewrite that rule; use a new id to add one.")
        out = run_claude(prompt, model=self.model, cwd=self.cwd)
        rules = []
        for item in _extract_json_array(out)[: self.max_edits]:
            rid, text = item.get("id"), item.get("text")
            if rid and text:
                tags = tuple(item.get("tags") or [rid])
                rules.append(Rule(id=str(rid), text=str(text).strip(), tags=tags, source="llm"))
        return rules
