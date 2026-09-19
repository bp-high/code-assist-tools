# Crucible — turn a repo's git history into RL/SFT environments

Every code-changing commit in a repo is already a labelled task: its parent is the
starting state, its message is the prompt, its diff is the gold solution, and the tests
it changed are a **verifiable reward**. Crucible mines those commits into tasks, exposes
a gymnasium-like environment (`reset()` / `step(patch)`), and exports SWE-bench-style
JSONL — so you can train or evaluate a coding agent on *your own* repos and commits.
Inspired by HuggingFace's Repo2RLEnv.

It's the fourth of code-assist-tools: **Cartograph** (map), **Palate** (house style),
**Almanac** (version safety), **Crucible** (training data from history). Standalone and
pure-stdlib (git via subprocess); running the tests and agent rollouts are the seams.

## Run it

```bash
python -m crucible.demo                          # zero installs (a bundled git-log fixture)
crucible mine  --repo <full-clone>                # commits -> task-worthy count
crucible build --repo <full-clone> --out tasks.jsonl   # SWE-bench-style tasks (+ real patches)
crucible env   --repo <full-clone> --task <id>    # reset one task's env (git worktree)
crucible run   --repo <full-clone> --claude        # roll out Claude Code, score the reward (credits)
```

(Needs a **full** clone — the history is the dataset. `git clone <url>`, not `--depth 1`.)

## How it works

1. **Mine** (`gitmine.py`) — `git log --numstat` → `Commit` records (sha, parent, subject,
   per-file add/delete). Pure parser, unit-tested.
2. **Build tasks** (`tasks.py`) — keep commits that change **both source and tests** (the
   test change is the reward) and aren't sweeping refactors. The source files are the gold
   edit surface; the tests are the verifier.
3. **The env** (`env.py`) — `RepoEnv.reset()` makes a git **worktree** at the parent commit
   and lays down the commit's tests; `step(patch)` applies the agent's patch, runs the
   verifier, returns a **shaped reward**.
4. **Reward** (`reward.py`) — tests pass → `1.0` (Agent-RLVR-style verifiable reward);
   else partial credit for applying + **localizing** to the right files (a dense RL signal,
   sharpenable with Cartograph's graph-derived blast radius).
5. **Export / roll out** (`export.py`, `runner.py`) — JSONL for TRL/Repo2RL trainers; a
   Claude Code rollout that returns a scored trajectory (pass@1, mean reward).

## On a real Swiggy repo — `grill`

```
crucible mine  --repo grill        # 115 commits scanned · 34 task-worthy (yield 30%)
crucible build --repo grill        # 34 SWE-bench-style tasks with real patch + test_patch
crucible env   --repo grill        # task grill-ad37e7a «nil proto check»
                                    #   base ce04733 -> worktree …; tests: action_test.go; verifier: go test ./...
```

Real, focused tasks straight from grill's history — *"nil proto check"* (`action.go` +
`action_test.go`), *"AddTemplate to ES"* (`assertions.go` + `es_test.go`) — each a
ready-to-train episode whose reward is the project's own tests.

## The env loop (drops into TRL / Repo2RL)

```python
from crucible.gitmine import mine
from crucible.tasks import build_tasks
from crucible.env import RepoEnv

task = build_tasks(mine("grill"), repo="grill")[0]
env = RepoEnv("grill", task)
obs = env.reset()                       # worktree at base_commit + the gold tests
obs, reward, done, info = env.step(agent_patch)   # run the verifier → reward in [0,1]
env.close()
```

## Jev (System One) seam

`crucible --jev mine|build|run` (needs `TYPESAFE_API_KEY`; see
[`../jev/README.md`](../jev/README.md)). Questions and thresholds:
[`crucible/judgments.py`](crucible/judgments.py).

- **Task triage** — a commit that changes code + tests is only *structurally* a task; Jev
  judges each one: kind (chores and reverts dropped when confident), *is the subject a
  usable prompt?* ("wip", "fix" dropped), and a difficulty level. Kept tasks carry
  `kind` / `prompt_quality` / `difficulty` into `tasks.jsonl` for curricula and
  stratified evals.
- **Progress reward** — when the tests fail, the shaped reward adds a Score of the agent's
  patch against the gold patch (unrelated / right place / partially correct /
  equivalent): `0.1 + 0.2·localization + 0.2·progress`. Passing tests still returns 1.0.
- **Model routing** — `run --claude --jev` picks the `claude --model` tier per task prompt;
  each row records the model and progress used.
- Rollouts also gained `RepoEnv.submit()`: the agent's worktree edits are captured as a
  patch (new files included), the tree is reverted, and the same `step()` path scores it.

## Honest scope

- Task quality is heuristic: "changes code + tests, ≤10 files." Good commits make good
  tasks; noisy histories yield noisy tasks (the `max_files` cap and the test requirement
  filter the worst). A semantic filter (issue-linked, bug-fix) is the next refinement.
- The reward's test run needs the repo's toolchain (`go test`, `pytest`, …); without it
  you still get the localization reward and the JSONL.
- `run` (agent rollout) and the reward's test execution are live seams — credits / a build
  environment — so they're never run by accident; the mining/build/export path is free.
