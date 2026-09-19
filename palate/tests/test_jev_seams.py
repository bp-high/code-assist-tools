"""Palate's Jev (System One) seams with FakeJev: noise pruning before Claude, semantic
coverage for LLM-authored rules, rule adherence + model routing in the live evaluator,
and deep-section gating. No network, no key."""
import os
import subprocess

from conftest import SAMPLE

from jev import FakeJev
from palate.agent_eval import AgentEvaluator
from palate.conventions import build_seed_playbook, mine_conventions
from palate.deep import author_deep
from palate.document import Section
from palate.graph import CodeGraph
from palate.judgments import (SemanticCoverage, judge_noise, prune_noise, rank_sections,
                              rule_adherence)
from palate.optimize import CoverageEvaluator, optimize
from palate.playbook import Playbook, Rule
from palate.reflect import ClaudeSummariser


def _graph():
    return CodeGraph.load(SAMPLE)


# --- noise gate ------------------------------------------------------------

def test_judge_noise_never_leaks_internal_ids():
    convs = mine_conventions(_graph())
    fake = FakeJev(default_noul=0.1)
    probs = judge_noise(convs, fake)
    assert set(probs) == {c.id for c in convs}
    sent = str(fake.calls[0]["state"])
    assert "iface:" not in sent and "kind" not in fake.calls[0]["state"]["conventions"][0]


def test_prune_noise_drops_only_noisy_rules():
    g = _graph()
    convs = mine_conventions(g)
    pb = build_seed_playbook(g)
    victim = convs[0].id
    fake = FakeJev(fn=lambda state, qs: {
        f"noise_{i}": (0.95 if c["statement"] == convs[0].statement else 0.05)
        for i, c in enumerate(state["conventions"])})
    pruned, dropped = prune_noise(pb, convs, fake)
    assert dropped == [victim]
    assert len(pruned.rules) == len(pb.rules) - 1 and all(r.id != victim for r in pruned.rules)


def test_summariser_skips_claude_for_noise(monkeypatch):
    g = _graph()
    convs = mine_conventions(g)
    pb = build_seed_playbook(g)
    calls = []
    monkeypatch.setattr("palate.reflect.run_claude", lambda prompt, **kw: calls.append(prompt) or "Use X.")
    fake = FakeJev(fn=lambda state, qs: {f"noise_{i}": (0.9 if i == 0 else 0.0)
                                         for i, _ in enumerate(state["conventions"])})
    summ = ClaudeSummariser(jev=fake)
    out = summ.refine_playbook(pb, convs)
    assert summ.dropped == [convs[0].id]
    assert len(calls) == len(pb.rules) - 1              # one Claude call saved per noisy rule
    assert all(r.text == "Use X." for r in out.rules)


# --- semantic coverage -----------------------------------------------------

def test_semantic_coverage_judges_llm_rules_and_caches():
    g = _graph()
    convs = mine_conventions(g)
    ev_tags = CoverageEvaluator(g, convs)
    fake = FakeJev(default_noul=0.0)               # Jev says: this text covers nothing
    ev_judged = CoverageEvaluator(g, convs, judge=SemanticCoverage(fake))
    mined = Playbook("r", "", [convs[0].to_rule()])
    assert ev_judged.covered(mined) == ev_tags.covered(mined)     # mined rules trust tags
    bogus = Playbook("r", "", [Rule("x", "Always be nice.", tags=(convs[0].id,), source="llm")])
    assert ev_tags.covered(bogus) == {convs[0].id}                 # tag-based: claims coverage
    assert ev_judged.covered(bogus) == set()                       # judged: does not
    n = len(fake.calls)
    ev_judged.covered(bogus)
    assert len(fake.calls) == n                                    # cached, no re-spend
    assert ev_judged.evaluate(bogus).accuracy < ev_tags.evaluate(bogus).accuracy


def test_optimize_with_jev_prunes_noise_before_seeding():
    g = _graph()
    convs = mine_conventions(g)
    fake = FakeJev(fn=lambda state, qs: {k: (0.9 if k == "noise_0" else 0.0) for k in qs})
    pb, rep = optimize(g, rounds=2, jev=fake)
    assert rep.conventions == len(convs) - 1
    assert all(r.id != convs[0].id for r in pb.rules)


# --- rule adherence + routing in the live evaluator ---------------------------

def test_rule_adherence_choice_per_rule():
    rules = [Rule("a", "Return errors, never panic."), Rule("b", "Name tests Test<Thing>.")]
    fake = FakeJev(choices={"rule_0": "violated", "rule_1": "not_applicable"})
    out = rule_adherence("+ panic(err)", rules, fake)
    assert out == {"a": "violated", "b": "not_applicable"}
    assert fake.calls[0]["state"]["rules"][0]["text"] == rules[0].text


def test_agent_evaluator_routes_model_and_reports_dead_rules(tmp_path):
    repo = str(tmp_path)
    subprocess.run(["git", "init", "-q", repo], check=True)
    with open(os.path.join(repo, "a.go"), "w") as fh:
        fh.write("package a\n")
    subprocess.run(["git", "-C", repo, "add", "."], check=True)
    subprocess.run(["git", "-C", repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)

    seen = []
    def fake_agent(prompt, cwd, model, timeout):
        seen.append(model)
        with open(os.path.join(cwd, "a.go"), "a") as fh:
            fh.write("func New() {}\n")
        return {"is_error": False, "modelUsage": {"m": {"outputTokens": 10}}}

    fake = FakeJev(choices={"shape": "lookup", "rule_0": "followed", "rule_1": "not_applicable"})
    pb = Playbook("r", "base", [Rule("r0", "Constructors are named New<Type>."), Rule("r1", "Log with zap.")])
    ev = AgentEvaluator(repo, tasks=["add a constructor"], jev=fake, run_agent=fake_agent)
    res = ev.evaluate(pb)
    assert seen == ["haiku"] and res.accuracy == 1.0
    assert res.extra["rule_adherence"]["r0"]["followed"] == 1
    assert res.extra["dead_rules"] == ["r1"]
    assert os.path.exists(os.path.join(repo, "CLAUDE.md"))


# --- deep-section gating ---------------------------------------------------

def test_rank_sections_orders_by_score():
    secs = [Section("A", "a"), Section("B", "b"), Section("C", "c")]
    fake = FakeJev(scores={"sec_0": 0.2, "sec_1": 2.0, "sec_2": 1.1})
    assert [s.title for s, _ in rank_sections(secs, fake)] == ["B", "C", "A"]


def test_author_deep_only_enriches_jev_picked_sections():
    g = _graph()
    enriched = []
    def enrich(section, repo_dir, model):
        enriched.append(section.title)
        return section
    fake = FakeJev(fn=lambda state, qs: {f"sec_{i}": (2.0 if i < 2 else 0.0)
                                         for i, _ in enumerate(state["sections"])})
    doc = author_deep(g, repo_dir=".", jev=fake, max_sections=3, enrich=enrich)
    assert len(enriched) == 2 and len(doc.sections) >= 2
