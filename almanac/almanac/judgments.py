"""Jev (System One) judgments for Almanac — every question and threshold in one place.

Seams (each a no-op when `jev` is None):
  confirm_findings   scan.py       the fuzzy regex hits (`.append(`, `.iteritems(`) that
                                   need a receiver type: one Noul per finding over the line
                                   + 2 lines of context -> promoted, left low, or dropped
  classify_changelog changelog.py  each regex-matched changelog line: is it an API change,
                                   and of which kind -> Claude only structures survivors
  judge_codemods     fix.py        would this exact regex rewrite preserve behaviour on
                                   this line -> unsafe edits are held back for Claude
"""
from __future__ import annotations

import os
import sys
from typing import Iterable


def load_jev():
    """Shared Jev client or None (ALMANAC_JEV=0 forces it off)."""
    if os.environ.get("ALMANAC_JEV", "1") == "0":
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


# --- confirm low-confidence findings ---------------------------------------

CONFIRM_THRESHOLD = 0.7    # P(real deprecated usage) at/above -> promote to medium confidence
REJECT_THRESHOLD = 0.2     # below -> drop the finding (a list.append, not a DataFrame.append)
CONFIRM_BATCH = 25


def confirm_findings(findings: Iterable, jev, batch: int = CONFIRM_BATCH) -> dict:
    """{index: P(the line really uses package.symbol)} for the given findings, in order."""
    batched, _, noul, _ = _q()
    findings = list(findings)
    out: dict = {}
    for chunk in batched(list(enumerate(findings)), batch):
        state = {"findings": [{
            "id": i, "code": f.code, "context": f.context, "file": f.file,
            "package": f.package, "symbol": f.symbol, "deprecation": f.why} for i, (_, f) in enumerate(chunk)]}
        qs = {f"real_{i}": noul(
            f"In `findings[{i}]`, does `code` call the deprecated API `symbol` from the "
            f"`package` library (judge the receiver from `context`, imports and variable names), "
            "rather than an unrelated method that merely shares the name on a different object "
            "(e.g. a Python list, dict, or a class defined in this repo)?",
            true="The receiver is (or is derived from) the named library, so the deprecation applies.",
            false="The receiver is a builtin or a local type; the deprecation does not apply.")
            for i in range(len(chunk))}
        try:
            a = jev.ask(state, qs)
        except Exception:
            return out
        for i, (idx, _) in enumerate(chunk):
            out[idx] = a.noul(f"real_{i}")
    return out


# --- changelog line classification -----------------------------------------

CHANGE_KINDS = {
    "removal": "A public API (function, class, method, parameter, module) was removed and no longer works.",
    "deprecation": "A public API still works but is deprecated and scheduled for removal.",
    "param_rename": "A parameter or option was renamed; the old name is deprecated or removed.",
    "not_api_change": "A bug fix, performance note, docs change, internal refactor, or anything not about a public API's availability.",
}
CHANGELOG_MIN_CONFIDENCE = 0.6
CHANGELOG_BATCH = 30


def classify_changelog(candidates: Iterable[dict], jev, batch: int = CHANGELOG_BATCH) -> list:
    """Keep candidates Jev says are API changes; set `kind` and `confidence` from the
    Choice + its confidence. Returns the filtered list (order preserved)."""
    batched, choice, _, _ = _q()
    cands = list(candidates)
    kept: list = []
    for chunk in batched(cands, batch):
        state = {"lines": [{"id": i, "text": c.get("_raw") or c.get("message", ""), "symbol": c.get("symbol")}
                           for i, c in enumerate(chunk)]}
        qs = {f"kind_{i}": choice(f"What does changelog line `lines[{i}]` announce about the public API `symbol`?",
                                  CHANGE_KINDS) for i in range(len(chunk))}
        try:
            a = jev.ask(state, qs)
        except Exception:
            kept.extend(chunk)
            continue
        for i, c in enumerate(chunk):
            kind, conf = a.choice(f"kind_{i}", "not_api_change"), a.confidence(f"kind_{i}")
            if kind == "not_api_change" and conf >= CHANGELOG_MIN_CONFIDENCE:
                continue
            c = dict(c)
            if kind != "not_api_change":
                c["kind"] = kind
            c["confidence"] = "medium" if conf >= CHANGELOG_MIN_CONFIDENCE else "low"
            c["jev_confidence"] = round(conf, 3)
            kept.append(c)
    return kept


# --- codemod safety gate ---------------------------------------------------

SAFE_THRESHOLD = 0.6
CODEMOD_BATCH = 30


def judge_codemods(edits: Iterable, jev, batch: int = CODEMOD_BATCH) -> dict:
    """{index: P(safe)} for each proposed Edit (before/after line pair)."""
    batched, _, noul, _ = _q()
    edits = list(edits)
    out: dict = {}
    for chunk in batched(list(enumerate(edits)), batch):
        state = {"edits": [{"id": i, "file": e.file, "before": e.before, "after": e.after}
                           for i, (_, e) in enumerate(chunk)]}
        qs = {f"safe_{i}": noul(
            f"Does replacing `edits[{i}].before` with `edits[{i}].after` correctly migrate the "
            "deprecated call and preserve the line's behaviour (same receiver, arguments and "
            "return value), with nothing else on the line broken?",
            true="A correct, behaviour-preserving migration of this line.",
            false="It changes semantics, hits the wrong receiver, or leaves the line invalid.")
            for i in range(len(chunk))}
        try:
            a = jev.ask(state, qs)
        except Exception:
            return out
        for i, (idx, _) in enumerate(chunk):
            out[idx] = a.noul(f"safe_{i}")
    return out
