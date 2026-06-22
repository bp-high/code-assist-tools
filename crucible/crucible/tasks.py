"""Turn Commits into verifiable Tasks.

A commit is *task-worthy* when it changes both source and test files: the source change
is the gold solution, the test change is the reward signal. That's the SWE-bench / SWE-gym
recipe — an agent is given the base state + the tests and must reproduce the source change
so the tests pass.

The split (which files are code vs tests) is what makes the reward checkable, so it lives
here. Patches are fetched lazily from git (gitmine.show_patch) when building the env."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

_TEST = re.compile(r"(^|/)(tests?|testing|__tests__|spec)/|"
                   r"(_test\.|test_|\.test\.|\.spec\.|_spec\.|Test\.java$)", re.I)
_SOURCE_EXT = {".go", ".py", ".ts", ".tsx", ".js", ".jsx", ".java", ".rb", ".rs",
               ".c", ".cc", ".cpp", ".h", ".kt", ".scala", ".php"}
_VERIFIER = {".go": "go test ./...", ".py": "pytest -q", ".ts": "npm test",
             ".tsx": "npm test", ".js": "npm test", ".jsx": "npm test",
             ".java": "mvn -q test", ".rb": "bundle exec rspec", ".rs": "cargo test"}


def is_test_file(path: str) -> bool:
    return bool(_TEST.search(path))


def is_source_file(path: str) -> bool:
    return os.path.splitext(path)[1] in _SOURCE_EXT


def _verifier_for(paths: list) -> str:
    for p in paths:
        cmd = _VERIFIER.get(os.path.splitext(p)[1])
        if cmd:
            return cmd
    return "true"


@dataclass
class Task:
    id: str
    repo: str
    base_commit: str            # env starting state (the commit's parent)
    solution_commit: str
    prompt: str
    code_files: list = field(default_factory=list)    # gold edit surface
    test_files: list = field(default_factory=list)     # the reward
    verifier: str = "true"

    def to_dict(self) -> dict:
        return {"id": self.id, "repo": self.repo, "base_commit": self.base_commit,
                "solution_commit": self.solution_commit, "prompt": self.prompt,
                "code_files": self.code_files, "test_files": self.test_files,
                "verifier": self.verifier}


def commit_to_task(commit, repo: str = "repo", require_tests: bool = True,
                   max_files: int = 10):
    """A Task if the commit is task-worthy, else None. Commits touching more than
    `max_files` source files are dropped — they're sweeping refactors/renames, not the
    focused, learnable fixes you want as training tasks."""
    if not commit.base:
        return None
    code = [p for p in commit.paths if is_source_file(p) and not is_test_file(p)]
    tests = [p for p in commit.paths if is_test_file(p)]
    if not code or (require_tests and not tests) or len(code) > max_files:
        return None
    return Task(
        id=f"{repo}-{commit.sha[:7]}", repo=repo, base_commit=commit.base,
        solution_commit=commit.sha, prompt=commit.subject.strip(),
        code_files=code, test_files=tests, verifier=_verifier_for(code + tests))


def build_tasks(commits: list, repo: str = "repo", require_tests: bool = True,
                max_files: int = 10) -> list:
    """Map a commit list to the tasks worth training/evaluating on."""
    out = []
    for c in commits:
        t = commit_to_task(c, repo=repo, require_tests=require_tests, max_files=max_files)
        if t:
            out.append(t)
    return out


def stats(commits: list, tasks: list) -> dict:
    return {"commits": len(commits), "tasks": len(tasks),
            "yield": round(len(tasks) / len(commits), 3) if commits else 0.0,
            "with_tests": sum(1 for t in tasks if t.test_files)}
