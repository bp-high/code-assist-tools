"""Roll out an agent on a Crucible task — the live seam that produces RL/eval data.

`rollout` resets the env, lets Claude Code edit the worktree to solve the prompt, reads
back the resulting diff, and `step`s it for a verifiable reward. One rollout = one
trajectory you can score (eval) or keep (RL/SFT). Spends Agent-SDK credits, so it is
never run by accident.

With `jev`: the `--model` tier is routed per task prompt (jev.agent.route_model) when
none is fixed, and the env's shaped reward includes the patch-progress judgment."""
from __future__ import annotations

import subprocess
from typing import Optional

from .env import RepoEnv


def _run_claude(prompt: str, cwd: str, model: Optional[str], timeout: int) -> bool:
    argv = ["claude", "-p", prompt, "--output-format", "json",
            "--dangerously-skip-permissions"]
    if model:
        argv += ["--model", model]
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                              timeout=timeout).returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def rollout(repo_dir: str, task, model: Optional[str] = None, timeout: int = 900,
            jev=None, run_agent=None) -> dict:
    """Have Claude Code attempt one task; return the scored trajectory. `run_agent`
    is injectable for tests (defaults to `claude -p`)."""
    env = RepoEnv(repo_dir, task, jev=jev)
    obs = env.reset()
    run = run_agent or _run_claude
    try:
        prompt = (f"{obs.prompt}\n\nThe failing/expected tests are in: "
                  f"{', '.join(obs.test_files)}. Edit the source so they pass. "
                  "Make the minimal change; do not edit the test files.")
        if model is None and jev is not None:
            from jev.agent import route_model
            model = route_model(obs.prompt, jev).model
        run(prompt, obs.workdir, model, timeout)
        patch, (_obs, reward, _done, info) = env.submit()
        row = {"task": task.id, "reward": reward["reward"], "passed": reward["passed"],
               "localization": reward["localization"], "patch_lines": patch.count("\n"),
               "touched": info["touched"], "gold": info["gold"], "model": model}
        if "progress" in reward:
            row["progress"] = reward["progress"]
        return row
    finally:
        env.close()


def evaluate(repo_dir: str, tasks: list, model: Optional[str] = None, jev=None,
             run_agent=None) -> dict:
    """Pass@1 + mean reward over a task set (the eval use of the env)."""
    rows = [rollout(repo_dir, t, model=model, jev=jev, run_agent=run_agent) for t in tasks]
    n = len(rows) or 1
    return {"n": len(rows), "pass@1": round(sum(r["passed"] for r in rows) / n, 3),
            "mean_reward": round(sum(r["reward"] for r in rows) / n, 3), "rows": rows}
