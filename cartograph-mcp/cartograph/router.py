"""Query routing and adaptive budgeting — the cost/correctness control layer.

Two ideas the JD calls out ("not prompt quality alone", "cost and latency controls"):

  1. Deterministic-answer routing. If a structural question can be answered exactly
     from the graph (who calls X, path from A to B, blast radius of X), answer it
     there and skip the model entirely. Cheaper and not hallucinatable.
  2. Adaptive budgeting. For the questions that do need a model, pick the model tier
     and token budget from the task's difficulty instead of one-size-fits-all.

The intent matcher is rule-based and deterministic here; the seam for production is
to back it with a small classifier (and the routes double as few-shot tool labels)."""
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


def route(query: str) -> Route:
    """Classify a request. A deterministic match means: answer from the graph, no
    model call. Otherwise recommend a model tier + context budget by difficulty."""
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
    return _model_route(query)


def _model_route(query: str) -> Route:
    heavy = bool(_HEAVY.search(query))
    long = len(query) > 160
    if heavy or long:
        return Route(strategy="model", model="strong", budget_tokens=8000,
                     reason="open-ended/edit task -> strong model, large context budget")
    return Route(strategy="model", model="cheap", budget_tokens=2500,
                 reason="narrow task -> cheap model, small context budget")


def recommend_budget(query: str, pack_tokens: int, hard_cap: int = 12000) -> int:
    """Tighten the context budget to what the task needs: don't pay for an 8k pack
    on a one-line lookup. Returns the budget to request for this task."""
    r = route(query)
    if r.deterministic:
        return 0
    return min(hard_cap, max(r.budget_tokens, min(pack_tokens, r.budget_tokens * 2)))
