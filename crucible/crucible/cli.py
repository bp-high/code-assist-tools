"""Crucible CLI.

    crucible mine  --repo .                       # commits -> task-worthy count
    crucible build --repo . --out tasks.jsonl      # export SWE-bench-style RL/SFT tasks
    crucible env   --repo . --task <id>            # reset one task's env (sanity check)
    crucible run   --repo . [--task <id>] --claude  # roll out Claude Code, score reward (credits)

`mine`/`build`/`env` are deterministic & free. `run` drives Claude Code (spends credits).
`--jev` (needs TYPESAFE_API_KEY) triages commits into cleaner tasks, routes the model tier
per task, and adds a patch-progress term to the shaped reward."""
from __future__ import annotations

import argparse
import sys

from .export import write_jsonl
from .gitmine import mine
from .tasks import build_tasks, stats


def _repo_name(path: str) -> str:
    import os
    return os.path.basename(os.path.abspath(path)) or "repo"


def _jev(args):
    if not getattr(args, "jev", False):
        return None
    from .judgments import load_jev
    j = load_jev()
    if j is None:
        print("--jev: TYPESAFE_API_KEY not set (or jev package missing); running without it.",
              file=sys.stderr)
    return j


def cmd_mine(args) -> int:
    commits = mine(args.repo, limit=args.limit)
    tasks = build_tasks(commits, repo=_repo_name(args.repo), require_tests=not args.no_tests,
                        jev=_jev(args))
    s = stats(commits, tasks)
    print(f"{s['commits']} commits scanned · {s['tasks']} task-worthy "
          f"(yield {s['yield']:.0%}, {s['with_tests']} with tests)")
    for t in tasks[:args.show]:
        tag = f"  [{t.kind} d={t.difficulty}]" if t.kind else ""
        print(f"  {t.id}  «{t.prompt[:60]}»  code={t.code_files} tests={t.test_files}{tag}")
    return 0


def cmd_build(args) -> int:
    commits = mine(args.repo, limit=args.limit)
    tasks = build_tasks(commits, repo=_repo_name(args.repo), require_tests=not args.no_tests,
                        jev=_jev(args))
    n = write_jsonl(tasks, args.out, repo_dir=args.repo)
    print(f"wrote {n} tasks -> {args.out} (SWE-bench-style: problem_statement, patch, test_patch, verifier)")
    return 0


def cmd_env(args) -> int:
    from .env import RepoEnv
    commits = mine(args.repo, limit=args.limit)
    tasks = {t.id: t for t in build_tasks(commits, repo=_repo_name(args.repo))}
    task = tasks.get(args.task) or (next(iter(tasks.values())) if tasks else None)
    if not task:
        print("no task-worthy commits found"); return 1
    env = RepoEnv(args.repo, task)
    obs = env.reset()
    print(f"task {task.id}: «{task.prompt}»")
    print(f"  base_commit {task.base_commit[:10]} -> worktree {obs.workdir}")
    print(f"  tests laid down: {task.test_files}; verifier: {task.verifier}")
    print(f"  gold edit surface: {task.code_files}")
    env.close()
    print("  (env reset+closed OK)")
    return 0


def cmd_run(args) -> int:
    from .runner import evaluate, rollout
    commits = mine(args.repo, limit=args.limit)
    tasks = build_tasks(commits, repo=_repo_name(args.repo))
    if args.task:
        tasks = [t for t in tasks if t.id == args.task]
    if not tasks:
        print("no matching task"); return 1
    if not args.claude:
        print("run needs --claude (drives Claude Code; spends credits).")
        return 2
    print("rolling out Claude Code on the task env(s) (spends credits)…", file=sys.stderr)
    res = evaluate(args.repo, tasks[:args.limit_tasks], model=args.model, jev=_jev(args))
    print(f"pass@1 {res['pass@1']}  mean_reward {res['mean_reward']}  (n={res['n']})")
    for r in res["rows"]:
        extra = f" progress={r['progress']}" if "progress" in r else ""
        print(f"  {r['task']}: reward={r['reward']} passed={r['passed']} loc={r['localization']}"
              f"{extra} model={r.get('model')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="crucible",
                                description="Turn a repo's git history into RL/SFT environments for coding agents")
    p.add_argument("--jev", action="store_true",
                   help="use Jev (System One): triage commits, route model tier, progress reward")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mine", help="commit history -> task-worthy count")
    m.add_argument("--repo", default="."); m.add_argument("--limit", type=int, default=300)
    m.add_argument("--show", type=int, default=10)
    m.add_argument("--no-tests", action="store_true", help="don't require a test change")
    m.set_defaults(func=cmd_mine)

    b = sub.add_parser("build", help="export tasks to SWE-bench-style JSONL")
    b.add_argument("--repo", default="."); b.add_argument("--limit", type=int, default=300)
    b.add_argument("--out", default="tasks.jsonl")
    b.add_argument("--no-tests", action="store_true")
    b.set_defaults(func=cmd_build)

    e = sub.add_parser("env", help="reset one task's RL env as a sanity check")
    e.add_argument("--repo", default="."); e.add_argument("--limit", type=int, default=300)
    e.add_argument("--task", default=None)
    e.set_defaults(func=cmd_env)

    r = sub.add_parser("run", help="roll out Claude Code on the env, score reward (credits)")
    r.add_argument("--repo", default="."); r.add_argument("--limit", type=int, default=300)
    r.add_argument("--task", default=None); r.add_argument("--claude", action="store_true")
    r.add_argument("--model", default=None); r.add_argument("--limit-tasks", type=int, default=5)
    r.set_defaults(func=cmd_run)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
