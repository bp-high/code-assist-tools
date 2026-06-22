"""Live evaluator seam — the real GEPA objective.

The offline CoverageEvaluator optimizes *which* conventions to include (deterministic,
testable). This evaluator measures what actually matters: does a playbook make a real
agent succeed more, at fewer tokens? It writes the playbook to CLAUDE.md, runs
`claude -p` per task, and verifies with a shell command (e.g. `go test ./...`). Same
`evaluate(playbook) -> EvalResult` shape, so `optimize()` can drive it — at the cost of
real Agent-SDK credits, so it is never auto-run."""
from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from .optimize import EvalResult
from .playbook import Playbook


def _run_agent(prompt: str, cwd: str, model: Optional[str], timeout: int) -> dict:
    argv = ["claude", "-p", prompt, "--output-format", "json",
            "--dangerously-skip-permissions"]
    if model:
        argv += ["--model", model]
    try:
        proc = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return json.loads(proc.stdout) if proc.stdout.strip() else {"is_error": True}
    except Exception:
        return {"is_error": True}


def _verify(repo_dir: str, command: str, timeout: int = 600) -> bool:
    try:
        p = subprocess.run(command, cwd=repo_dir, shell=True, capture_output=True,
                           text=True, timeout=timeout)
        return p.returncode == 0
    except Exception:
        return False


@dataclass
class AgentEvaluator:
    """Run each task with the playbook as CLAUDE.md, score by pass-rate and output
    tokens. `verify_cmd` is a shell command that returns 0 on success (e.g. the repo's
    test suite). `tasks` is a list of natural-language task prompts."""
    repo_dir: str
    tasks: list                       # list[str] prompts
    verify_cmd: str = "true"
    model: Optional[str] = None
    timeout: int = 600

    def evaluate(self, playbook: Playbook) -> EvalResult:
        with open(os.path.join(self.repo_dir, "CLAUDE.md"), "w") as fh:
            fh.write(playbook.render())
        passed, out_tokens = 0, 0
        for prompt in self.tasks:
            data = _run_agent(prompt, self.repo_dir, self.model, self.timeout)
            if not data.get("is_error") and _verify(self.repo_dir, self.verify_cmd):
                passed += 1
            for u in (data.get("modelUsage") or {}).values():
                out_tokens += (u or {}).get("outputTokens", 0) if isinstance(u, dict) else 0
        n = len(self.tasks) or 1
        acc = passed / n
        return EvalResult(accuracy=round(acc, 4), tokens=playbook.tokens,
                          score=round(acc - 0.0001 * out_tokens / n, 4))


def ab_test(repo_dir: str, tasks: list, playbook: Playbook, verify_cmd: str = "true",
            model: Optional[str] = None) -> dict:
    """Headline A/B: the same agent with the optimized playbook vs a generic CLAUDE.md.
    Needs the `claude` CLI; spends credits."""
    ev = AgentEvaluator(repo_dir, tasks, verify_cmd=verify_cmd, model=model)
    generic = Playbook(playbook.name, base=playbook.base, rules=[])
    return {"playbook": ev.evaluate(playbook).__dict__,
            "generic": ev.evaluate(generic).__dict__}
