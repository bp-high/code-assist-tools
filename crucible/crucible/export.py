"""Export mined tasks to disk.

`to_records` builds SWE-bench-style instances (with the gold patch + test patch pulled
from git when a repo is given), and `write_jsonl` dumps them — the format TRL / Repo2RL
trainers and eval harnesses consume. Without a repo it still emits the task spec
(prompt, base commit, file split) for inspection."""
from __future__ import annotations

import json
from typing import Optional

from . import gitmine


def to_record(task, repo_dir: Optional[str] = None) -> dict:
    rec = {
        "instance_id": task.id,
        "repo": task.repo,
        "base_commit": task.base_commit,
        "problem_statement": task.prompt,
        "code_files": task.code_files,
        "test_files": task.test_files,
        "verifier": task.verifier,
    }
    if task.kind:
        rec.update(kind=task.kind, prompt_quality=task.prompt_quality, difficulty=task.difficulty)
    if repo_dir:
        rec["patch"] = gitmine.show_patch(repo_dir, task.solution_commit, task.code_files)
        rec["test_patch"] = gitmine.show_patch(repo_dir, task.solution_commit, task.test_files)
    return rec


def to_records(tasks: list, repo_dir: Optional[str] = None) -> list:
    return [to_record(t, repo_dir) for t in tasks]


def write_jsonl(tasks: list, path: str, repo_dir: Optional[str] = None) -> int:
    with open(path, "w") as fh:
        for t in tasks:
            fh.write(json.dumps(to_record(t, repo_dir)) + "\n")
    return len(tasks)
