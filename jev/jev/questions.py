"""Question builders — plain dicts in the shape `POST /v1/systemone` expects.

Kept as dicts (not SDK classes) so the tools stay stdlib-only and a question can be
JSON-dumped, cached, or diffed. Question *ids* are for code; the model never sees
them, so the full meaning goes in `instructions`."""
from __future__ import annotations

from typing import Iterable, Optional, Union

Text = Union[str, dict, list]


def noul(instructions: Text, true: Optional[str] = None, false: Optional[str] = None) -> dict:
    """A yes/no judgment; the answer is P(yes) in [0, 1]. `true`/`false` describe what
    each pole means (align them with the instruction — no double negatives)."""
    q: dict = {"type": "noul", "instructions": instructions}
    if true is not None or false is not None:
        q["criteria"] = {k: v for k, v in (("true", true), ("false", false)) if v is not None}
    return q


def choice(instructions: Text, criteria: Union[dict, Iterable[str]]) -> dict:
    """Pick one option from a defined set. `criteria` is {option: rubric-or-None} or a
    list of option names. Add an `other`/`none` option when the list may not cover
    every input — the model cannot choose an option you did not offer."""
    if not isinstance(criteria, dict):
        criteria = {str(o): None for o in criteria}
    return {"type": "choice", "instructions": instructions, "criteria": dict(criteria)}


def score(instructions: Text, levels: Iterable[str]) -> dict:
    """Rate along ordered, self-describing levels (≥2). The answer is a probability-
    weighted position (0 = first level). Use it for thresholds, not arithmetic."""
    levels = list(levels)
    if len(levels) < 2:
        raise ValueError("score needs at least two levels")
    return {"type": "score", "instructions": instructions, "criteria": levels}
