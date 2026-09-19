"""Eval runner: drive the off-the-shelf agent headless and measure it.

Claude Code emits per-task cost and latency in its JSON output, so the ablation
(graph MCP connected vs disconnected, same agent) is measured directly from the
agent, no custom loop. opencode is driven the same way via `opencode run`.

parse_claude_result is a pure function (tested in the demo). run_claude_code
shells out; the ablation toggles --mcp-config to isolate the system's effect."""
from __future__ import annotations

import json
import subprocess
from typing import Optional

from .models import RunResult


def parse_claude_result(payload) -> RunResult:
    """Parse `claude -p --output-format json` output into a RunResult.

    Shape: {result, total_cost_usd, duration_ms, num_turns, session_id,
            is_error, modelUsage|usage}. total_cost_usd is token-normalised even
            on a subscription, so it works as a comparable cost metric."""
    data = json.loads(payload) if isinstance(payload, str) else payload
    is_err = bool(data.get("is_error"))
    return RunResult(
        ok=not is_err,
        text=data.get("result", ""),
        cost_usd=float(data.get("total_cost_usd") or 0.0),
        duration_ms=int(data.get("duration_ms") or 0),
        num_turns=int(data.get("num_turns") or 0),
        model_usage=data.get("modelUsage") or data.get("usage") or {},
        raw=data,
        error=(data.get("result") if is_err else None),
    )


def run_claude_code(prompt: str, repo_dir: str = ".", mcp_config: Optional[str] = None,
                    allowed_tools: Optional[str] = None, model: Optional[str] = None,
                    timeout: int = 900, skip_permissions: bool = True) -> RunResult:
    """One headless Claude Code run. Pass mcp_config to connect the graph server;
    omit it for the baseline. Uses your subscription unless ANTHROPIC_API_KEY is
    set (note: headless usage draws from the Agent SDK credit on subscriptions)."""
    argv = ["claude", "-p", prompt, "--output-format", "json"]
    if mcp_config:
        argv += ["--mcp-config", mcp_config]
    if allowed_tools:
        argv += ["--allowedTools", allowed_tools]
    if model:
        argv += ["--model", model]
    if skip_permissions:
        argv += ["--dangerously-skip-permissions"]
    try:
        proc = subprocess.run(argv, cwd=repo_dir, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        return RunResult(False, "", 0.0, 0, 0, {}, {},
                         error="claude CLI not found (npm i -g @anthropic-ai/claude-code)")
    except subprocess.TimeoutExpired:
        return RunResult(False, "", 0.0, 0, 0, {}, {}, error=f"timed out after {timeout}s")
    if proc.returncode != 0 and not proc.stdout.strip():
        return RunResult(False, "", 0.0, 0, 0, {}, {}, error=proc.stderr.strip()[:500])
    return parse_claude_result(proc.stdout)


def run_opencode(prompt: str, repo_dir: str = ".", model: Optional[str] = None,
                 timeout: int = 900) -> RunResult:
    """Headless opencode run. Provider-flexible: point opencode at a local or
    cheap pinned model for heavy eval loops so you do not burn subscription quota.
    For structured cost/latency, drive `opencode serve` and read its stats API;
    `opencode run` returns text, captured here as the result."""
    argv = ["opencode", "run", prompt]
    if model:
        argv += ["-m", model]
    try:
        proc = subprocess.run(argv, cwd=repo_dir, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        return RunResult(False, "", 0.0, 0, 0, {}, {}, error="opencode CLI not found")
    except subprocess.TimeoutExpired:
        return RunResult(False, "", 0.0, 0, 0, {}, {}, error=f"timed out after {timeout}s")
    return RunResult(proc.returncode == 0, proc.stdout, 0.0, 0, 0, {}, {"stdout": proc.stdout})


def ablation(tasks, repo_dir: str, mcp_config: str, model: Optional[str] = None,
             verify=None, jev=None) -> list[dict]:
    """Run each task with the graph MCP on and off; hold everything else constant.
    `verify(task, run_result, repo_dir) -> bool` is the deterministic verifier.
    Returns one row per (task, condition) with pass / cost / latency / turns.
    With `jev` and no explicit `model`, the model tier is routed per task
    (jev.agent.route_model) so lookups don't pay for the frontier model."""
    rows = []
    for t in tasks:
        task_model = model
        if model is None and jev is not None:
            from jev.agent import route_model
            task_model = route_model(t.prompt, jev).model
        for label, cfg in (("mcp_off", None), ("mcp_on", mcp_config)):
            r = run_claude_code(t.prompt, repo_dir=repo_dir, mcp_config=cfg,
                                model=task_model,
                                allowed_tools="mcp__cartograph__*,Read,Edit,Bash"
                                if cfg else "Read,Edit,Bash,Grep")
            passed = bool(verify(t, r, repo_dir)) if (verify and r.ok) else r.ok
            rows.append({"task": t.id, "condition": label, "passed": passed,
                         "cost_usd": r.cost_usd, "duration_ms": r.duration_ms,
                         "num_turns": r.num_turns, "error": r.error, "model": task_model})
    return rows


def print_ablation(rows: list[dict]) -> None:
    hdr = f"{'task':<16}{'condition':<10}{'pass':<6}{'cost$':<9}{'ms':<8}{'turns':<6}"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        print(f"{r['task']:<16}{r['condition']:<10}{str(r['passed']):<6}"
              f"{r['cost_usd']:<9.4f}{r['duration_ms']:<8}{r['num_turns']:<6}")
