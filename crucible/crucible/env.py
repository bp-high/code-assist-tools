"""RepoEnv — a gymnasium-like RL environment for one Crucible task.

    obs = env.reset()                 # checkout the base commit + apply the gold tests
    obs, reward, done, info = env.step(patch)   # apply the agent's patch, run the tests

`reset` materialises the task as a git worktree at the parent commit and lays down the
commit's *test* changes as a local commit (so the reward tests exist but the solution
doesn't, and `git diff` afterwards shows only the agent's work). `step` applies the
agent's patch, runs the verifier, and returns a shaped reward; `submit` is `step` for an
agent that edited the worktree in place (it captures the diff, reverts the tree, then
steps). One step per task by default (a coding fix is a single submission), but the API
is the standard loop so it drops into TRL / Repo2RL-style training."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Optional

from . import gitmine
from .reward import patch_applies, run_verifier, shaped_reward

_DIFF_PATH = re.compile(r"^\+\+\+ b/(.+)$", re.M)


def patch_files(patch: str) -> list:
    return [p for p in _DIFF_PATH.findall(patch or "") if p != "/dev/null"]


@dataclass
class Observation:
    task_id: str
    prompt: str
    base_commit: str
    workdir: str                       # the checked-out worktree the agent edits
    test_files: list = field(default_factory=list)


class RepoEnv:
    """One task -> one episode. Needs the source repo (with git history)."""

    def __init__(self, repo_dir: str, task, test_patch: Optional[str] = None,
                 verifier: Optional[str] = None, jev=None, gold_patch: Optional[str] = None):
        self.repo_dir = os.path.abspath(repo_dir)
        self.task = task
        self.verifier = verifier or task.verifier
        self._test_patch = test_patch
        self._gold_patch = gold_patch        # for the Jev progress reward; fetched lazily
        self.jev = jev
        self._wt: Optional[str] = None

    # --- gym-like API ------------------------------------------------------

    def reset(self) -> Observation:
        self.close()
        self._wt = tempfile.mkdtemp(prefix=f"crucible-{self.task.id}-")
        self._git("worktree", "add", "--detach", self._wt, self.task.base_commit)
        tp = self._test_patch
        if tp is None:
            tp = gitmine.show_patch(self.repo_dir, self.task.solution_commit, self.task.test_files)
        if tp.strip():
            self._apply(tp)            # lay down the reward tests at the base state
            self._wt_git("add", "-A")
            self._wt_git("-c", "user.email=crucible@local", "-c", "user.name=crucible",
                         "commit", "-qm", "crucible: task tests", "--allow-empty")
        return Observation(self.task.id, self.task.prompt, self.task.base_commit,
                           self._wt, self.task.test_files)

    def submit(self):
        """For an agent that edited the worktree directly (Claude Code in `runner`):
        capture its changes as a patch (new files included), revert the tree to the
        post-reset state, and `step` the patch — so the reward path is the same one a
        patch-emitting policy takes. Returns (patch, step-result)."""
        if not self._wt:
            raise RuntimeError("call reset() first")
        self._wt_git("add", "-A")
        patch = self._wt_git("diff", "--cached", "--no-color").stdout
        self._wt_git("reset", "-q", "--hard")
        self._wt_git("clean", "-qfd")
        return patch, self.step(patch)

    def step(self, patch: str):
        if not self._wt:
            raise RuntimeError("call reset() first")
        applied = patch_applies(self._wt, patch) and self._apply(patch)
        passed = run_verifier(self._wt, self.verifier) if applied else False
        touched = patch_files(patch)
        progress = None
        if self.jev is not None and applied and not passed:
            from .judgments import progress_score
            if self._gold_patch is None:
                self._gold_patch = gitmine.show_patch(self.repo_dir, self.task.solution_commit,
                                                      self.task.code_files)
            progress = progress_score(patch, self._gold_patch, self.jev)
        reward = shaped_reward(passed, touched, self.task.code_files, applied, progress=progress)
        info = {"touched": touched, "gold": self.task.code_files, "verifier": self.verifier}
        return Observation(self.task.id, self.task.prompt, self.task.base_commit,
                           self._wt, self.task.test_files), reward, True, info

    def close(self) -> None:
        if self._wt and os.path.isdir(self._wt):
            self._git("worktree", "remove", "--force", self._wt, check=False)
            shutil.rmtree(self._wt, ignore_errors=True)
        self._wt = None

    def __enter__(self):
        self.reset()
        return self

    def __exit__(self, *exc):
        self.close()

    # --- helpers -----------------------------------------------------------

    def _git(self, *args, check: bool = True) -> subprocess.CompletedProcess:
        p = subprocess.run(["git", *args], cwd=self.repo_dir, capture_output=True, text=True)
        if check and p.returncode:
            raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.strip()[:200]}")
        return p

    def _wt_git(self, *args) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=self._wt, capture_output=True, text=True)

    def _apply(self, patch: str) -> bool:
        p = subprocess.run(["git", "apply", "--3way", "-"], cwd=self._wt,
                           input=patch, capture_output=True, text=True)
        return p.returncode == 0
