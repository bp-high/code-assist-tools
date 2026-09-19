"""Crucible: git-log parsing, task building, reward shaping, export, and a real
RepoEnv episode on a throwaway git repo."""
import os
import shutil
import subprocess

import pytest

from conftest import FIXTURE

from crucible.env import RepoEnv, patch_files
from crucible.export import to_record
from crucible.gitmine import parse_log
from crucible.reward import file_overlap, localization_recall, shaped_reward
from crucible.tasks import build_tasks, commit_to_task, is_test_file


# --- parsing ---------------------------------------------------------------

def test_parse_log():
    commits = parse_log(open(FIXTURE).read())
    assert len(commits) == 5
    c0 = commits[0]
    assert c0.sha == "a1b1c1d" and c0.base == "f0f0f0f"
    assert "AssertMessageCount" in c0.subject
    assert {f.path for f in c0.files} == {"canned/sqs.go", "canned/sqs_test.go"}


# --- task building ---------------------------------------------------------

def test_is_test_file():
    assert is_test_file("canned/sqs_test.go") and is_test_file("src/foo.spec.ts")
    assert not is_test_file("canned/sqs.go")


def test_build_tasks_filters_to_code_plus_tests():
    tasks = build_tasks(parse_log(open(FIXTURE).read()), repo="grill")
    ids = {t.solution_commit for t in tasks}
    assert "a1b1c1d" in ids and "b2c2d2e" in ids and "e5f5a5b" in ids   # code + tests
    assert "c3d3e3f" not in ids   # docs-only
    assert "d4e4f4a" not in ids   # code only, no test -> not verifiable


def test_task_fields():
    t = build_tasks(parse_log(open(FIXTURE).read()), repo="grill")[0]
    assert t.id == "grill-a1b1c1d" and t.base_commit == "f0f0f0f"
    assert t.code_files == ["canned/sqs.go"] and t.test_files == ["canned/sqs_test.go"]
    assert t.verifier == "go test ./..."


# --- reward ----------------------------------------------------------------

def test_reward_shaping():
    assert shaped_reward(True, ["a.go"], ["a.go"])["reward"] == 1.0
    miss = shaped_reward(False, ["a.go"], ["a.go", "b.go"])
    assert 0 < miss["reward"] < 1.0 and miss["localization"] == 0.5
    assert shaped_reward(False, [], ["a.go"], applied=False)["reward"] == 0.0


def test_localization_and_overlap():
    assert localization_recall(["a", "b"], ["a", "b", "c"]) == pytest.approx(2 / 3)
    assert file_overlap(["a", "b"], ["b", "c"]) == pytest.approx(1 / 3)


def test_export_record_schema():
    t = build_tasks(parse_log(open(FIXTURE).read()), repo="grill")[0]
    rec = to_record(t)
    assert rec["instance_id"] == "grill-a1b1c1d"
    assert {"base_commit", "problem_statement", "code_files", "test_files", "verifier"} <= rec.keys()


def test_patch_files_parse():
    patch = "diff --git a/x.go b/x.go\n--- a/x.go\n+++ b/x.go\n@@ -1 +1 @@\n-a\n+b\n"
    assert patch_files(patch) == ["x.go"]


# --- a real RepoEnv episode (needs git) ------------------------------------

@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_repoenv_episode(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*a):
        subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t"); git("config", "user.name", "t")
    # base: a module + a test that currently fails (function returns wrong value)
    (repo / "m.py").write_text("def f():\n    return 0\n")
    (repo / "test_m.py").write_text("from m import f\n\n\ndef test_f():\n    assert f() == 42\n")
    git("add", "."); git("commit", "-qm", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    # solution commit: fix the source so the test passes
    (repo / "m.py").write_text("def f():\n    return 42\n")
    git("add", "."); git("commit", "-qm", "fix f to return 42")
    sol = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()

    from crucible.tasks import Task
    task = Task(id="r-fix", repo="r", base_commit=base, solution_commit=sol,
                prompt="make f return 42", code_files=["m.py"], test_files=["test_m.py"],
                verifier="python -m pytest -q test_m.py" if shutil.which("pytest") else
                "python -c \"import m; assert m.f()==42\"")

    env = RepoEnv(str(repo), task, test_patch="")   # tests already exist at base
    obs = env.reset()
    try:
        assert os.path.isdir(obs.workdir)
        gold = "--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 0\n+    return 42\n"
        _obs, reward, done, info = env.step(gold)
        assert done and reward["passed"] and reward["reward"] == 1.0
        assert info["touched"] == ["m.py"]
    finally:
        env.close()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_repoenv_submit_from_edited_worktree(tmp_path):
    """The runner's path: the agent edits the worktree in place; `submit` captures the
    diff (new files too), reverts, and steps it — the tests laid down at reset must not
    leak into the agent's patch."""
    repo = tmp_path / "r"
    repo.mkdir()

    def git(*a):
        subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@t"); git("config", "user.name", "t")
    (repo / "m.py").write_text("def f():\n    return 0\n")
    git("add", "."); git("commit", "-qm", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (repo / "m.py").write_text("def f():\n    return 42\n")
    (repo / "test_m.py").write_text("from m import f\n\n\ndef test_f():\n    assert f() == 42\n")
    git("add", "."); git("commit", "-qm", "fix f to return 42")
    sol = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()

    from crucible.tasks import Task
    task = Task(id="r-fix", repo="r", base_commit=base, solution_commit=sol,
                prompt="make f return 42", code_files=["m.py"], test_files=["test_m.py"],
                verifier="python -c \"import m; assert m.f()==42\"")
    env = RepoEnv(str(repo), task)          # test_patch fetched from git and committed at reset
    obs = env.reset()
    try:
        assert os.path.exists(os.path.join(obs.workdir, "test_m.py"))
        with open(os.path.join(obs.workdir, "m.py"), "w") as fh:
            fh.write("def f():\n    return 42\n")
        with open(os.path.join(obs.workdir, "helper.py"), "w") as fh:
            fh.write("X = 1\n")
        patch, (_o, reward, done, info) = env.submit()
        assert reward["passed"] and reward["reward"] == 1.0
        assert set(info["touched"]) == {"m.py", "helper.py"} and "test_m.py" not in patch
    finally:
        env.close()
