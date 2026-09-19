"""Jev (System One) judgments for Cartograph — every question and threshold in one
reviewable place, per the TypeSafe skill's guidance.

Seams (each takes `jev=None` and is a no-op without it):
  route_with_jev        router.py   regex miss -> Choice over graph tools + Noul
                                    "structural?" + Choice task shape; entities are
                                    *selected* from graph candidates (never generated)
  RelevanceJudge        ranking.py  one Noul per candidate, fanned out in one request;
                                    an extra rerank feature the graph-gold trainer can weight
  PackTiering           context.py  per hit: full body / card / skip -> the budget buys
                                    what the task needs, not rank position
  mark_used_by_answer   context.py  after the agent answers: which packed units did it
                                    rely on -> ContextLedger.utilization() is real

`load_jev()` finds the shared client (repo-root `jev/` package) and returns None when
the package or TYPESAFE_API_KEY is absent, so the deterministic path stays default."""
from __future__ import annotations

import os
import sys
from typing import Iterable, Optional


def load_jev():
    """Shared Jev client or None. Honors CARTOGRAPH_JEV=0 to force it off."""
    if os.environ.get("CARTOGRAPH_JEV", "1") == "0":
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


# --- routing ---------------------------------------------------------------

# Graph tools the router may pick. Rubrics are what the model reads; keep them literal.
TOOL_CRITERIA = {
    "who_calls": "Which functions or services call a given symbol (reverse call graph).",
    "callees": "What a given function calls (forward call graph).",
    "blast_radius": "What is impacted or breaks if a named symbol or service changes.",
    "data_flow": "The request path or route between two named services.",
    "endpoints_of_service": "Which endpoints or APIs a named service exposes.",
    "contract_pack": "The request/response messages, producers and consumers of an endpoint or service.",
    "hot_paths": "Which dependencies are hot in production (traffic, latency, errors).",
    "fault_propagation": "Likely root causes for a failing service or symptom.",
    "find_similar": "Code shaped like a named symbol; other implementations of the same pattern.",
    "search": "Find the code relevant to a description when no exact symbol is named.",
    "none": "Open-ended work: implement, refactor, debug, or explain a design. Needs a model that reads code.",
}
ROUTE_MIN_CONFIDENCE = 0.5        # Choice confidence below this -> fall back to the model route
STRUCTURAL_THRESHOLD = 0.6        # Noul P(structural) at/above this -> answer from the graph
ENTITY_MIN_CONFIDENCE = 0.4       # entity selection confidence; below -> can't fill args
NEEDS_TWO_ENTITIES = {"data_flow"}
NEEDS_NO_ENTITY = {"hot_paths", "search", "none"}

SHAPE_CRITERIA = {
    "lookup": "Answer a question or find code; no edits are needed.",
    "localized_edit": "A small, well-specified change confined to one or two files.",
    "cross_cutting": "A multi-file or multi-service change, refactor, migration, design question, or vague request.",
}
SHAPE_TO_MODEL = {"lookup": ("cheap", 2500), "localized_edit": ("strong", 8000),
                  "cross_cutting": ("strong", 12000)}


def route_questions() -> dict:
    _, choice, noul, _ = _q()
    return {
        "tool": choice("Which Cartograph tool answers `query` directly?", TOOL_CRITERIA),
        "structural": noul(
            "Can `query` be answered exactly from a static code graph (callers, callees, "
            "paths between services, exposed endpoints, impact of a change) without editing "
            "code or explaining a design?",
            true="It is a structural lookup the graph answers exactly.",
            false="It needs code to be read, written, or explained."),
        "shape": choice("What shape of work does `query` ask for?", SHAPE_CRITERIA),
    }


def entity_questions(candidates: list, two: bool) -> dict:
    """Select the symbol(s) `query` refers to from graph candidates. `none` is offered
    so an omitted or unmentioned entity is reported, not guessed."""
    _, choice, _, _ = _q()
    opts = {c: None for c in candidates}
    opts["none"] = "None of the candidates is the one `query` names."
    if two:
        return {"a": choice("Which candidate is the SOURCE (from / starting) service or symbol named in `query`?", opts),
                "b": choice("Which candidate is the DESTINATION (to / ending) service or symbol named in `query`?", opts)}
    return {"a": choice("Which candidate is the symbol or service that `query` is about?", opts)}


# --- reranking -------------------------------------------------------------

RELEVANCE_BATCH = 20              # candidates per request (small state = better accuracy)
JUDGE_POOL = 20                   # how many top-scored candidates get judged


def relevance_questions(n: int) -> dict:
    _, _, noul, _ = _q()
    return {f"rel_{i}": noul(
        f"Is `candidates[{i}]` code a developer must read or change to do `query`?",
        true="It implements, calls, is called by, or defines the contract for what `query` needs.",
        false="It only shares a name or topic; the developer would not need it.")
        for i in range(n)}


class RelevanceJudge:
    """Callable(query, [(node_id, text)]) -> {node_id: P(relevant)}; the `judge`
    rerank feature. One request per batch, one Noul per candidate."""

    def __init__(self, jev, batch: int = RELEVANCE_BATCH):
        self.jev, self.batch = jev, batch

    def __call__(self, query: str, candidates: Iterable) -> dict:
        batched = _q()[0]
        out: dict = {}
        for chunk in batched(list(candidates), self.batch):
            state = {"query": query, "candidates": [{"id": i, "code": text} for i, (_, text) in enumerate(chunk)]}
            try:
                a = self.jev.ask(state, relevance_questions(len(chunk)))
            except Exception:
                return out            # partial is fine; missing ids score 0
            for i, (nid, _) in enumerate(chunk):
                out[nid] = a.noul(f"rel_{i}")
        return out


# --- context packing -------------------------------------------------------

TIER_CRITERIA = {
    "full_body": "The agent must read this code in full to do `task` (it will edit it or mirror it).",
    "card": "A one-line signature and its edges are enough (a dependency or neighbour to be aware of).",
    "skip": "Not needed for `task`; it only shares a name or topic.",
}
TIER_BATCH = 20
MAX_FULL_BODIES = 4               # cap so a generous judge can't blow the budget on bodies


class PackTiering:
    """Callable(task, [(node_id, card_text)]) -> {node_id: 'full_body'|'card'|'skip'}."""

    def __init__(self, jev, batch: int = TIER_BATCH):
        self.jev, self.batch = jev, batch

    def __call__(self, task: str, candidates: Iterable) -> dict:
        batched, choice, _, _ = _q()
        out: dict = {}
        for chunk in batched(list(candidates), self.batch):
            state = {"task": task, "candidates": [{"id": i, "card": text} for i, (_, text) in enumerate(chunk)]}
            qs = {f"tier_{i}": choice(f"How much of `candidates[{i}]` does the agent need for `task`?", TIER_CRITERIA)
                  for i in range(len(chunk))}
            try:
                a = self.jev.ask(state, qs)
            except Exception:
                return out
            for i, (nid, _) in enumerate(chunk):
                out[nid] = a.choice(f"tier_{i}", "card")
        return out


USED_THRESHOLD = 0.5


def mark_used_by_answer(ledger, answer: str, jev, batch: int = 20) -> dict:
    """After the agent answers, ask per packed unit whether the answer relied on it and
    mark those used. Returns {node_id: P(used)}; feeds `ledger.utilization()`."""
    batched, _, noul, _ = _q()
    probs: dict = {}
    for chunk in batched(list(ledger.entries), batch):
        state = {"answer": answer, "units": [{"id": i, "title": e.title} for i, e in enumerate(chunk)]}
        qs = {f"used_{i}": noul(f"Does `answer` rely on or mention the code in `units[{i}]`?",
                                true="The answer uses, cites, or edits it.",
                                false="The answer does not depend on it.")
              for i in range(len(chunk))}
        try:
            a = jev.ask(state, qs)
        except Exception:
            break
        for i, e in enumerate(chunk):
            probs[e.node_id] = a.noul(f"used_{i}")
    ledger.mark_used(nid for nid, p in probs.items() if p >= USED_THRESHOLD)
    return probs
