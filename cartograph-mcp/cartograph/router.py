"""Query routing and adaptive budgeting — the cost/correctness control layer.

Two ideas the JD calls out ("not prompt quality alone", "cost and latency controls"):

  1. Deterministic-answer routing. If a structural question can be answered exactly
     from the graph (who calls X, path from A to B, blast radius of X), answer it
     there and skip the model entirely. Cheaper and not hallucinatable.
  2. Adaptive budgeting. For the questions that do need a model, pick the model tier
     and token budget from the task's difficulty instead of one-size-fits-all.

The intent matcher is rule-based and deterministic first (exact, free). When the regexes
miss and a Jev client is given, a System One classifier takes over: one request asks
which tool fits, whether the question is purely structural, and what shape of work it
is; a second *selects* the entity from graph candidates (Jev never generates names).
Confidence-gated: an unsure classification falls back to the model route. Questions and
thresholds live in `judgments.py`."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# (tool, capture-pattern). First match wins; patterns capture the entity/entities.
_INTENTS: list[tuple[str, re.Pattern]] = [
    ("data_flow", re.compile(r"\b(?:path|data\s*flow|flow|route|trace)\b.*?\bfrom\s+(?P<a>[\w./-]+)\s+to\s+(?P<b>[\w./-]+)", re.I)),
    ("data_flow", re.compile(r"\bhow\s+does\s+(?P<a>[\w./-]+)\s+(?:reach|call|talk to|get to)\s+(?P<b>[\w./-]+)", re.I)),
    ("blast_radius", re.compile(r"\b(?:blast\s*radius|impact|what\s+breaks?|what.*affected)\b.*?\b(?:of|if.*chang\w*|chang\w*)\s+(?P<a>[\w./-]+)", re.I)),
    ("who_calls", re.compile(r"\b(?:who|what)\s+(?:calls?|invokes?|uses?)\s+(?P<a>[\w./-]+)", re.I)),
    ("who_calls", re.compile(r"\bcallers?\s+of\s+(?P<a>[\w./-]+)", re.I)),
    ("callees", re.compile(r"\b(?:what\s+does|callees?\s+of)\s+(?P<a>[\w./-]+)\s+call\b", re.I)),
    ("endpoints_of_service", re.compile(r"\b(?:endpoints?\s+of|what\s+does)\s+(?P<a>[\w./-]+)\s*(?:expose|endpoints?)?", re.I)),
    ("endpoints_of_service", re.compile(r"\bwhat\s+(?:apis?|endpoints?)\s+does\s+(?P<a>[\w./-]+)\b", re.I)),
]

# Difficulty cues -> model tier. Editing/implementation is harder than lookup.
_HEAVY = re.compile(r"\b(implement|refactor|migrate|add|fix|design|rewrite|why|debug|across)\b", re.I)


@dataclass
class Route:
    strategy: str               # "graph" (deterministic) | "model"
    tool: Optional[str] = None  # graph tool to call when strategy == graph
    args: dict = field(default_factory=dict)
    deterministic: bool = False
    model: Optional[str] = None     # suggested tier when strategy == model
    budget_tokens: int = 0
    reason: str = ""
    confidence: float = 1.0         # 1.0 for regex/deterministic; Jev's confidence otherwise


def route(query: str, jev=None, candidates: Optional[list] = None) -> Route:
    """Classify a request. A deterministic match means: answer from the graph, no
    model call. Otherwise recommend a model tier + context budget by difficulty.
    With `jev`, regex misses are classified by Jev; `candidates` (symbol/service names
    from the graph) lets it fill the tool's entity arguments by selection."""
    r = _regex_route(query)
    if r is not None:
        return r
    if jev is not None:
        jr = route_with_jev(query, jev, candidates or [])
        if jr is not None:
            return jr
    return _model_route(query)


def _regex_route(query: str) -> Optional[Route]:
    for tool, pat in _INTENTS:
        m = pat.search(query)
        if not m:
            continue
        args = {k: v for k, v in m.groupdict().items() if v}
        # 'what does X' only routes deterministically when it clearly means endpoints
        if tool == "endpoints_of_service" and not re.search(r"\b(expose|endpoint|api)", query, re.I):
            break
        return Route(strategy="graph", tool=tool, args=args, deterministic=True,
                     budget_tokens=0, reason=f"structural query -> {tool}, no model needed")
    return None


def route_with_jev(query: str, jev, candidates: list) -> Optional[Route]:
    """System One routing for queries the regexes don't parse. Returns None when Jev
    is unavailable or not confident enough to act, so the caller falls back."""
    from . import judgments as J
    try:
        a = jev.ask({"query": query}, J.route_questions())
    except Exception:
        return None
    tool, conf = a.choice("tool", "none"), a.confidence("tool")
    structural = a.noul("structural")
    shape, shape_conf = a.choice("shape", "cross_cutting"), a.confidence("shape")
    if conf >= J.ROUTE_MIN_CONFIDENCE and structural >= J.STRUCTURAL_THRESHOLD and tool != "none":
        args: dict = {}
        if tool not in J.NEEDS_NO_ENTITY:
            if not candidates:
                return None                       # nothing to select from; let the model handle it
            two = tool in J.NEEDS_TWO_ENTITIES
            try:
                e = jev.ask({"query": query, "candidates": list(candidates)},
                            J.entity_questions(list(candidates), two))
            except Exception:
                return None
            for key in (("a", "b") if two else ("a",)):
                pick = e.choice(key)
                if pick in (None, "none") or e.confidence(key) < J.ENTITY_MIN_CONFIDENCE:
                    return None                   # unresolved entity -> don't guess
                args[key] = pick
        return Route(strategy="graph", tool=tool, args=args, deterministic=True, budget_tokens=0,
                     reason=f"jev: structural p={structural:.2f} -> {tool} (conf {conf:.2f}), no model needed",
                     confidence=round(min(conf, structural), 3))
    if shape_conf >= J.ROUTE_MIN_CONFIDENCE:
        tier, budget = J.SHAPE_TO_MODEL.get(shape, ("strong", 8000))
        return Route(strategy="model", model=tier, budget_tokens=budget,
                     reason=f"jev: {shape} (conf {shape_conf:.2f}) -> {tier} model, budget {budget}",
                     confidence=round(shape_conf, 3))
    return None


def _model_route(query: str) -> Route:
    heavy = bool(_HEAVY.search(query))
    long = len(query) > 160
    if heavy or long:
        return Route(strategy="model", model="strong", budget_tokens=8000,
                     reason="open-ended/edit task -> strong model, large context budget")
    return Route(strategy="model", model="cheap", budget_tokens=2500,
                 reason="narrow task -> cheap model, small context budget")


def recommend_budget(query: str, pack_tokens: int, hard_cap: int = 12000, jev=None) -> int:
    """Tighten the context budget to what the task needs: don't pay for an 8k pack
    on a one-line lookup. Returns the budget to request for this task."""
    r = route(query, jev=jev)
    if r.deterministic:
        return 0
    return min(hard_cap, max(r.budget_tokens, min(pack_tokens, r.budget_tokens * 2)))
