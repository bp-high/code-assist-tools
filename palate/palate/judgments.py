"""Jev (System One) judgments for Palate — every question and threshold in one place.

Seams (each a no-op when `jev` is None):
  judge_noise        reflect.py / cli   one Noul per mined convention: "is this noise?"
                                        -> drop before spending a Claude call on it
  SemanticCoverage   optimize.py        does rule text R actually state convention C?
                                        (tags on LLM-authored rules can be wrong)
  rule_adherence     agent_eval.py      did the agent's diff follow each rule? -> the
                                        drop operator learns which rules change behaviour
  rank_sections      deep.py            which sections would reading the code improve
                                        most -> bound deep-authoring cost
"""
from __future__ import annotations

import os
import sys
from typing import Iterable, Optional


def load_jev():
    """Shared Jev client or None (PALATE_JEV=0 forces it off)."""
    if os.environ.get("PALATE_JEV", "1") == "0":
        return None
    try:
        from jev import Jev
    except ImportError:
        sibling = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "jev")
        if os.path.isdir(sibling) and sibling not in sys.path:
            sys.path.insert(0, sibling)
        try:
            from jev import Jev
        except ImportError:
            return None
    return Jev.from_env()


def _q():
    from jev import batched, choice, noul, score
    return batched, choice, noul, score


# --- noise gate ------------------------------------------------------------

NOISE_THRESHOLD = 0.7     # P(noise) at/above this -> drop the convention
NOISE_BATCH = 25


def judge_noise(conventions: Iterable, jev, batch: int = NOISE_BATCH) -> dict:
    """{convention.id: P(noise)}. State carries only the human statement + examples,
    never Palate's internal kind/ids (they leak into judgments the same way they
    leaked into Claude's rewrites)."""
    batched, _, noul, _ = _q()
    out: dict = {}
    for chunk in batched(list(conventions), batch):
        state = {"conventions": [{"id": i, "statement": c.statement, "examples": list(c.examples)[:5]}
                                 for i, c in enumerate(chunk)]}
        qs = {f"noise_{i}": noul(
            f"Is `conventions[{i}]` an accidental artefact rather than a real house-style rule a "
            "coding agent should follow (e.g. a shared name prefix like `Main…`/`New…`, a "
            "per-folder triviality, a generated-code pattern, or a rule that restates the language)?",
            true="Accidental or trivial: no engineer would write it down as a convention.",
            false="A genuine repository convention worth telling an agent.")
            for i in range(len(chunk))}
        try:
            a = jev.ask(state, qs)
        except Exception:
            return out
        for i, c in enumerate(chunk):
            out[c.id] = a.noul(f"noise_{i}")
    return out


def prune_noise(playbook, conventions: Iterable, jev) -> tuple:
    """Drop rules whose convention Jev judges noise. Returns (playbook, dropped_ids)."""
    convs = list(conventions)
    probs = judge_noise(convs, jev)
    noisy = {cid for cid, p in probs.items() if p >= NOISE_THRESHOLD}
    kept = [r for r in playbook.rules if r.id not in noisy]
    return playbook.with_rules(kept), sorted(noisy)


# --- semantic coverage -----------------------------------------------------

COVERS_THRESHOLD = 0.6
COVERS_BATCH = 30


class SemanticCoverage:
    """Callable(rule, conventions) -> set of convention ids the rule's *text* states.
    Cached per (rule text, convention id): the optimizer evaluates the same rules many
    times per round, and a cached judgment costs nothing."""

    def __init__(self, jev, batch: int = COVERS_BATCH):
        self.jev, self.batch = jev, batch
        self.cache: dict = {}

    def __call__(self, rule, conventions: Iterable) -> set:
        batched, _, noul, _ = _q()
        convs = [c for c in conventions if (rule.text, c.id) not in self.cache]
        for chunk in batched(convs, self.batch):
            state = {"rule": rule.text,
                     "conventions": [{"id": i, "statement": c.statement} for i, c in enumerate(chunk)]}
            qs = {f"covers_{i}": noul(
                f"Does following `rule` make an agent comply with `conventions[{i}]`?",
                true="The rule states the same requirement (or a stricter one).",
                false="The rule is about something else, or is too vague to imply it.")
                for i in range(len(chunk))}
            try:
                a = self.jev.ask(state, qs)
            except Exception:
                break
            for i, c in enumerate(chunk):
                self.cache[(rule.text, c.id)] = a.noul(f"covers_{i}") >= COVERS_THRESHOLD
        return {c.id for c in conventions if self.cache.get((rule.text, c.id))}


# --- rule adherence --------------------------------------------------------

ADHERENCE_BATCH = 25
MAX_DIFF_CHARS = 12000     # keep the state small; Jev accuracy drops with irrelevant bulk


def rule_adherence(diff: str, rules: Iterable, jev, batch: int = ADHERENCE_BATCH) -> dict:
    """{rule.id: P(the diff follows the rule)}. Rules the diff doesn't touch should
    read as 'not applicable' ~ low signal either way; the evaluator averages over tasks."""
    batched, choice, _, _ = _q()
    out: dict = {}
    rules = list(rules)
    diff = diff[:MAX_DIFF_CHARS]
    for chunk in batched(rules, batch):
        state = {"diff": diff, "rules": [{"id": i, "text": r.text} for i, r in enumerate(chunk)]}
        qs = {f"rule_{i}": choice(
            f"Judge the code added in `diff` against `rules[{i}]`.",
            {"followed": "The added code complies with the rule where the rule applies.",
             "violated": "The added code does something the rule forbids or omits what it requires.",
             "not_applicable": "The diff never touches what the rule is about."})
            for i in range(len(chunk))}
        try:
            a = jev.ask(state, qs)
        except Exception:
            return out
        for i, r in enumerate(chunk):
            out[r.id] = a.choice(f"rule_{i}", "not_applicable")
    return out


# --- deep-authoring gate ---------------------------------------------------

SECTION_LEVELS = [
    "Complete as is: the facts are all there and reading code would add nothing.",
    "Would benefit a little: a short example or one clarification.",
    "Needs the code: the section is a skeleton and an agent would make mistakes without the real details.",
]
DEEPEN_MIN_SCORE = 1.0     # Score at/above this level index -> worth a Claude Code pass


def rank_sections(sections: Iterable, jev) -> list:
    """[(section, score)] best-first: how much a code-grounded rewrite would improve
    each section. One request, one Score per section."""
    _, _, _, score = _q()
    secs = list(sections)
    state = {"sections": [{"id": i, "title": s.title, "body": s.body[:1500]} for i, s in enumerate(secs)]}
    qs = {f"sec_{i}": score(f"How much would reading the repository's code improve `sections[{i}]` "
                            "for an AI coding agent that relies on it?", SECTION_LEVELS)
          for i in range(len(secs))}
    try:
        a = jev.ask(state, qs)
    except Exception:
        return [(s, DEEPEN_MIN_SCORE) for s in secs]
    ranked = [(s, a.score(f"sec_{i}")) for i, s in enumerate(secs)]
    ranked.sort(key=lambda t: -t[1])
    return ranked
