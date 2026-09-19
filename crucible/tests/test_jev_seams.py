"""Crucible's Jev (System One) seams with FakeJev: commit triage into cleaner tasks,
the patch-progress reward, and model routing in a rollout. No network, no key."""
import os
import shutil
import subprocess

import pytest

from conftest import FIXTURE

from crucible.env import RepoEnv
from crucible.export import to_record
from crucible.gitmine import parse_log
from crucible.judgments import progress_score, triage_tasks
from crucible.reward import shaped_reward
from crucible.runner import rollout
from crucible.tasks import Task, build_tasks
from jev import FakeJev


# --- triage ----------------------------------------------------------------

def test_triage_drops_chores_and_vague_prompts_and_annotates():
    tasks = build_tasks(parse_log(open(FIXTURE).read()), repo="grill")
    assert len(tasks) == 3
    def fn(state, qs):
        out = {}
        for i, c in enumerate(state["commits"]):
            out[f"kind_{i}"] = "chore" if "Bump" in c["subject"] or "bump" in c["subject"] else "feature"
            out[f"prompt_{i}"] = 0.9
            out[f"difficulty_{i}"] = 1.0
        return out
    fake = FakeJev(fn=fn)
    kept = triage_tasks(list(tasks), fake)
    assert all(t.kind == "feature" and t.difficulty == 1.0 and t.prompt_quality == 0.9 for t in kept)
    vague = FakeJev(fn=lambda state, qs: {**{f"kind_{i}": "bugfix" for i, _ in enumerate(state["commits"])},
                                          **{f"prompt_{i}": (0.1 if i == 0 else 0.8) for i, _ in enumerate(state["commits"])}})
    kept2 = build_tasks(parse_log(open(FIXTURE).read()), repo="grill", jev=vague)
    assert len(kept2) == len(tasks) - 1 and kept2[0].kind == "bugfix"


def test_triage_only_drops_on_confident_kind():
    tasks = build_tasks(parse_log(open(FIXTURE).read()), repo="grill")
    unsure = FakeJev(choices={"kind_*": "chore"}, nouls={"prompt_*": 0.9}, confidence=0.4)
    assert len(triage_tasks(list(tasks), unsure)) == len(tasks)


def test_triage_survives_failure_and_export_carries_fields():
    tasks = build_tasks(parse_log(open(FIXTURE).read()), repo="grill")
    class Broken:
        def ask(self, *a, **k): raise RuntimeError("boom")
    assert len(triage_tasks(list(tasks), Broken())) == len(tasks)
    t = tasks[0]
    assert "kind" not in to_record(t)
    t.kind, t.difficulty, t.prompt_quality = "feature", 2.0, 0.8
    rec = to_record(t)
    assert rec["kind"] == "feature" and rec["difficulty"] == 2.0 and t.to_dict()["prompt_quality"] == 0.8


# --- progress reward -------------------------------------------------------

def test_progress_score_normalises_levels():
    assert progress_score("+x", "+y", FakeJev(scores={"progress": 3})) == 1.0
    assert progress_score("+x", "+y", FakeJev(scores={"progress": 1.5})) == 0.5
    class Broken:
        def ask(self, *a, **k): raise RuntimeError("boom")
    assert progress_score("+x", "+y", Broken()) is None


def test_shaped_reward_with_progress_keeps_tests_dominant():
    plain = shaped_reward(False, ["a.go"], ["a.go"])
    prog = shaped_reward(False, ["a.go"], ["a.go"], progress=0.75)
    assert plain["reward"] == 0.5 and prog["reward"] == 0.45 and prog["progress"] == 0.75
    assert shaped_reward(True, ["a.go"], ["a.go"], progress=0.1)["reward"] == 1.0
    assert shaped_reward(False, [], ["a.go"], applied=False, progress=0.9)["reward"] == 0.0


# --- env + rollout with a fake agent ------------------------------------------

def _git(repo, *a):
    subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def toy_repo(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t"); _git(repo, "config", "user.name", "t")
    (repo / "m.py").write_text("def f():\n    return 0\n")
    (repo / "test_m.py").write_text("from m import f\n\n\ndef test_f():\n    assert f() == 42\n")
    _git(repo, "add", "."); _git(repo, "commit", "-qm", "base")
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    (repo / "m.py").write_text("def f():\n    return 42\n")
    _git(repo, "add", "."); _git(repo, "commit", "-qm", "fix f to return 42")
    sol = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    task = Task(id="r-fix", repo="r", base_commit=base, solution_commit=sol,
                prompt="make f return 42", code_files=["m.py"], test_files=["test_m.py"],
                verifier="python -c \"import m; assert m.f()==42\"")
    return str(repo), task


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_env_step_adds_progress_only_when_tests_fail(toy_repo):
    repo, task = toy_repo
    fake = FakeJev(scores={"progress": 2})
    env = RepoEnv(repo, task, test_patch="", jev=fake)
    env.reset()
    try:
        wrong = "--- a/m.py\n+++ b/m.py\n@@ -1,2 +1,2 @@\n def f():\n-    return 0\n+    return 41\n"
        _o, reward, _d, _i = env.step(wrong)
        assert not reward["passed"] and reward["progress"] == pytest.approx(2 / 3, abs=1e-3)
        assert reward["reward"] == pytest.approx(0.1 + 0.2 * 1.0 + 0.2 * 2 / 3, abs=1e-3)
        assert "return 42" in fake.calls[0]["state"]["gold_patch"]      # gold patch fetched from git
    finally:
        env.close()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not available")
def test_rollout_routes_model_with_jev(toy_repo):
    repo, task = toy_repo
    seen = {}
    def fake_agent(prompt, cwd, model, timeout):
        seen["model"] = model
        with open(os.path.join(cwd, "m.py"), "w") as fh:
            fh.write("def f():\n    return 42\n")
        return True
    fake = FakeJev(choices={"shape": "localized_edit"})
    row = rollout(repo, task, jev=fake, run_agent=fake_agent)
    assert seen["model"] == "sonnet" and row["model"] == "sonnet"
    assert row["passed"] and row["reward"] == 1.0 and "progress" not in row
