"""Crucible demo — zero installs, offline (a bundled git-log fixture).

    python -m crucible.demo            # mine the fixture history into RL tasks
    python -m crucible.demo path/to/repo   # mine a real repo (needs git history)

Shows: commit history -> task-worthy commits -> a Task (env spec) -> the SWE-bench-style
record -> the reward shaping. With a real repo it also resets a live RepoEnv."""
from __future__ import annotations

import os
import sys

from .export import to_record
from .gitmine import mine, parse_log
from .reward import shaped_reward
from .tasks import build_tasks, stats

FIX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   "fixtures", "sample.gitlog.txt")


def rule(t: str) -> None:
    print("\n" + "=" * 66 + f"\n{t}\n" + "=" * 66)


def main() -> None:
    repo = sys.argv[1] if len(sys.argv) > 1 else None
    if repo:
        commits = mine(repo, limit=300)
        name = os.path.basename(os.path.abspath(repo))
    else:
        commits = parse_log(open(FIX).read())
        name = "demo-svc"

    rule(f"1. commit history of {name} -> task-worthy commits")
    tasks = build_tasks(commits, repo=name)
    s = stats(commits, tasks)
    print(f"  {s['commits']} commits → {s['tasks']} tasks (yield {s['yield']:.0%}); "
          "task-worthy = changes code AND tests (the tests are the reward).")
    for c in commits:
        code = [p for p in c.paths if not p.endswith(("_test.go", "_test.py")) and "test" not in p.lower()]
        keep = any(t.solution_commit == c.sha for t in tasks)
        print(f"    {'✓' if keep else '·'} {c.sha[:7]} «{c.subject[:48]}»  files={c.paths}")

    if not tasks:
        return
    t = tasks[0]
    rule(f"2. a Task (RL env spec) — {t.id}")
    print(f"  prompt       : {t.prompt}")
    print(f"  base_commit  : {t.base_commit}  (the env starting state)")
    print(f"  gold edits   : {t.code_files}")
    print(f"  reward tests : {t.test_files}")
    print(f"  verifier     : {t.verifier}")

    rule("3. SWE-bench-style record (what `crucible build` writes to JSONL)")
    rec = to_record(t)            # no repo -> spec only; with a repo it adds patch/test_patch
    for k in ("instance_id", "base_commit", "problem_statement", "code_files", "test_files", "verifier"):
        print(f"  {k}: {rec[k]}")

    rule("4. reward shaping (env.step → reward)")
    print(f"  tests pass               -> {shaped_reward(True, t.code_files, t.code_files)}")
    print(f"  right files, tests fail  -> {shaped_reward(False, t.code_files, t.code_files)}")
    print(f"  wrong files              -> {shaped_reward(False, ['unrelated.go'], t.code_files)}")

    rule("5. the env loop (live with a real git repo)")
    print("  obs = env.reset();  obs, reward, done, info = env.step(patch)")
    print("  reset() = worktree at base_commit + the gold tests; step() runs the verifier.")
    print("  run it for real:  crucible env --repo <checkout>   /   crucible run --repo <checkout> --claude")


if __name__ == "__main__":
    main()
