"""Live evaluator seam — the real GEPA objective.

The offline CoverageEvaluator optimizes *which* conventions to include (deterministic,
testable). This evaluator measures what actually matters: does a playbook make a real
agent succeed more, at fewer tokens? It writes the playbook to CLAUDE.md, runs
`claude -p` per task, and verifies with a shell command (e.g. `go test ./...`). Same
`evaluate(playbook) -> EvalResult` shape, so `optimize()` can drive it — at the cost of
real Agent-SDK credits, so it is never auto-run.

With `jev`: the `--model` tier is routed per task (jev.agent.route_model) when none is
fixed, and after each run the diff is judged against every rule (judgments.rule_adherence)
so `EvalResult.extra["rule_adherence"]` says which rules actually changed behaviour."""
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


def _diff(repo_dir: str) -> str:
    try:
        return subprocess.run(["git", "diff"], cwd=repo_dir, capture_output=True, text=True,
                              timeout=60).stdout
    except Exception:
        return ""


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
    jev: object = None
    run_agent: object = None          # injectable for tests (defaults to `claude -p`)

    def evaluate(self, playbook: Playbook) -> EvalResult:
        with open(os.path.join(self.repo_dir, "CLAUDE.md"), "w") as fh:
            fh.write(playbook.render())
        run = self.run_agent or _run_agent
        passed, out_tokens = 0, 0
        adherence: dict = {r.id: {"followed": 0, "violated": 0, "not_applicable": 0} for r in playbook.rules}
        models: list = []
        for prompt in self.tasks:
            model = self.model
            if model is None and self.jev is not None:
                from jev.agent import route_model
                model = route_model(prompt, self.jev).model
            models.append(model)
            data = run(prompt, self.repo_dir, model, self.timeout)
            if not data.get("is_error") and _verify(self.repo_dir, self.verify_cmd):
                passed += 1
            for u in (data.get("modelUsage") or {}).values():
                out_tokens += (u or {}).get("outputTokens", 0) if isinstance(u, dict) else 0
            if self.jev is not None and playbook.rules:
                from .judgments import rule_adherence
                diff = _diff(self.repo_dir)
                if diff.strip():
                    for rid, verdict in rule_adherence(diff, playbook.rules, self.jev).items():
                        adherence[rid][verdict] = adherence[rid].get(verdict, 0) + 1
        n = len(self.tasks) or 1
        acc = passed / n
        extra = {"models": models}
        if self.jev is not None:
            extra["rule_adherence"] = adherence
            extra["dead_rules"] = sorted(rid for rid, c in adherence.items()
                                         if c["followed"] == 0 and c["violated"] == 0)
        return EvalResult(accuracy=round(acc, 4), tokens=playbook.tokens,
                          score=round(acc - 0.0001 * out_tokens / n, 4), extra=extra)


def ab_test(repo_dir: str, tasks: list, playbook: Playbook, verify_cmd: str = "true",
            model: Optional[str] = None, jev=None) -> dict:
    """Headline A/B: the same agent with the optimized playbook vs a generic CLAUDE.md.
    Needs the `claude` CLI; spends credits."""
    ev = AgentEvaluator(repo_dir, tasks, verify_cmd=verify_cmd, model=model, jev=jev)
    generic = Playbook(playbook.name, base=playbook.base, rules=[])
    return {"playbook": ev.evaluate(playbook).__dict__,
            "generic": ev.evaluate(generic).__dict__}
