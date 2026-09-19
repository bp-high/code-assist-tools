"""Grow the deprecation DB from library changelogs — the gitingest-style step.

`fetch` pulls a CHANGELOG/release-notes file (network, opt-in). `extract_candidates`
scans it deterministically for deprecation/removal language and pulls the affected
symbols out. `ingest` writes new rules into the DB; with `llm=True` it asks Claude Code
to structure the messy changelog lines into clean rules (pattern + replacement).

With a Jev client the two stages split by what each model is good at: Jev *classifies*
every regex hit (API change? removal / deprecation / rename?) and drops the noise;
Claude only *writes* patterns and replacements for the survivors."""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Optional

# changelog lines that signal a breaking change, and the version they belong to.
_SIGNAL = re.compile(r"\b(deprecat|removed?|renamed?|no longer|breaking|replaced? by|"
                     r"use\s+\S+\s+instead)\b", re.I)
_VERSION = re.compile(r"\b(\d+\.\d+(?:\.\d+)?)\b")
_SYMBOL = re.compile(r"`([A-Za-z_][\w.]*(?:\(\))?)`|\b([A-Za-z_]\w+\.[A-Za-z_]\w+)\b")


def fetch(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "almanac"})
    return urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "ignore")


def extract_candidates(text: str, package: str, jev=None) -> list:
    """Heuristic, deterministic: one candidate per changelog line that mentions a
    deprecation/removal and a symbol. Rough — refine with `llm=True`, `jev`, or by hand."""
    candidates: list = []
    current_version = None
    for line in text.splitlines():
        vmatch = re.match(r"#+\s*v?(\d+\.\d+(?:\.\d+)?)", line) or \
            re.match(r"v?(\d+\.\d+(?:\.\d+)?)\b", line.strip())
        if vmatch:
            current_version = vmatch.group(1)
        if not _SIGNAL.search(line):
            continue
        syms = [a or b for a, b in _SYMBOL.findall(line)]
        if not syms:
            continue
        removed = "remov" in line.lower()
        candidates.append({
            "package": package,
            "kind": "removal" if removed else "deprecation",
            "symbol": syms[0],
            "pattern": r"\b" + re.escape(syms[0].rstrip("()")) + r"\b",
            "replacement": None,
            "deprecated_in": None if removed else current_version,
            "removed_in": current_version if removed else None,
            "message": line.strip()[:200],
            "confidence": "low",
            "_raw": line.strip(),
        })
    if jev is not None and candidates:
        from .judgments import classify_changelog
        candidates = classify_changelog(candidates, jev)
    return candidates


def structure_with_claude(candidates: list, package: str, model: Optional[str] = None) -> list:
    """Ask Claude Code to clean candidates into precise rules (regex + replacement)."""
    from ._llm import run_claude
    prompt = (
        f"Turn these raw {package} changelog lines into precise deprecation rules for a "
        "code scanner. For each real API removal/deprecation, output a JSON object with "
        "keys: symbol, pattern (a Python regex that matches the OLD usage in code), "
        "replacement (the new code, or null), kind (removal|deprecation|param_rename), "
        "deprecated_in, removed_in, fix_hint, confidence (high|medium|low). Skip lines "
        "that aren't API changes. Reply ONLY a JSON array.\n\n"
        + "\n".join(c["_raw"] for c in candidates[:40]))
    out = run_claude(prompt, model=model)
    m = re.search(r"\[.*\]", out or "", re.DOTALL)
    if not m:
        return candidates
    try:
        rules = json.loads(m.group(0))
        for r in rules:
            r["package"] = package
        return rules
    except json.JSONDecodeError:
        return candidates


def ingest(package: str, source: str, db_path: str, llm: bool = False,
           model: Optional[str] = None, jev=None) -> int:
    """Extract rules from a changelog (URL or local file) and append to the DB.
    Returns the number of rules added."""
    text = fetch(source) if source.startswith("http") else open(source, errors="ignore").read()
    candidates = extract_candidates(text, package, jev=jev)
    if llm:
        candidates = structure_with_claude(candidates, package, model=model)
    with open(db_path) as fh:
        db = json.load(fh)
    existing = {r["id"] for r in db["rules"]}
    added = 0
    for i, c in enumerate(candidates):
        c.pop("_raw", None); c.pop("jev_confidence", None)
        c.setdefault("id", f"{package}.{re.sub(r'[^a-z0-9]+', '-', c['symbol'].lower())}-{i}")
        c.setdefault("aliases", [package])
        c.setdefault("languages", ["py"])
        c.setdefault("fix_hint", "")
        c.setdefault("url", source)
        if c["id"] not in existing:
            db["rules"].append(c); existing.add(c["id"]); added += 1
    with open(db_path, "w") as fh:
        json.dump(db, fh, indent=2)
    return added
