"""Version-aware code scan: find deprecated/removed API usage and classify the risk
against the project's declared dependency versions.

The classification is the point — a `np.float` usage is:
  - `removed`            if the pinned version already removed it (broken now),
  - `breaks_on_upgrade`  if the (loose) constraint lets a resolver reach the removal
                         version — the silent-future-break case,
  - `deprecated`         if used but the version is pinned safely below removal.

Regex-based (stdlib). Low-confidence patterns (e.g. `.append(`) are flagged; pairing
with Cartograph's graph (which knows the receiver type) would make them precise. With
a Jev client (`jev=`), each low-confidence hit is judged from the line and its context
(judgments.confirm_findings): confirmed ones are promoted to medium confidence with
their real severity, clear non-matches are dropped, the rest stay low."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from .knowledge import KnowledgeBase, ge, lt
from .manifests import Dependency, parse_manifests

_LANG_EXT = {".py": "py", ".js": "js", ".jsx": "jsx", ".mjs": "js",
             ".ts": "ts", ".tsx": "tsx", ".go": "go"}
_SKIP_DIRS = {".git", "node_modules", ".work", "dist", "build", "vendor", "__pycache__", ".venv"}


@dataclass
class Finding:
    rule_id: str
    package: str
    symbol: str
    file: str
    line: int
    code: str
    status: str          # removed | breaks_on_upgrade | deprecated
    severity: str        # high | medium | low
    why: str
    fix_hint: str
    confidence: str
    url: str = ""
    context: str = ""          # ±2 surrounding lines (what a receiver-type judgment needs)
    raw_severity: str = ""     # severity before the low-confidence downgrade
    jev_p: float = -1.0        # P(real usage) when Jev confirmed/rejected it; -1 = not judged


def _lang_of(path: str) -> Optional[str]:
    return _LANG_EXT.get(os.path.splitext(path)[1])


def _classify(rule, dep: Optional[Dependency]) -> tuple:
    """-> (status, severity, why). Encodes the version reasoning."""
    removed = rule.removed_in
    constraint = f"{dep.name} {dep.raw}" if dep else f"{rule.package} (not in manifest)"
    if removed:
        if dep and dep.pinned and ge(dep.lower, removed):
            return ("removed", "high",
                    f"removed in {rule.package} {removed}; you pin {constraint} — broken now.")
        if dep is None or dep.allows(removed):
            loose = " (loose constraint — open upper bound)" if (dep is None or dep.open_upper) else ""
            return ("breaks_on_upgrade", "high",
                    f"removed in {rule.package} {removed}; {constraint} can resolve to it{loose} — "
                    "an upgrade will break this.")
        return ("deprecated", "medium",
                f"deprecated since {rule.package} {rule.deprecated_in or '?'}, removed in {removed}; "
                f"{constraint} is pinned below removal — migrate before bumping.")
    if rule.kind == "private_api":
        return ("unstable", "medium",
                f"private/internal {rule.package} API — not covered by the deprecation policy, "
                f"moves between releases; {constraint} works today but breaks on upgrade.")
    # deprecated, no removal version yet
    since = f" since {rule.package} {rule.deprecated_in}" if rule.deprecated_in else ""
    return ("deprecated", "medium", f"deprecated{since}; {constraint}.")


def scan(repo_dir: str, kb: Optional[KnowledgeBase] = None,
         deps: Optional[list] = None, jev=None) -> list:
    kb = kb or KnowledgeBase.load()
    deps = parse_manifests(repo_dir) if deps is None else deps

    def dep_for(rule) -> Optional[Dependency]:
        for d in deps:
            if d.name.lower() in rule.names():
                return d
        return None

    by_lang: dict = {}
    for r in kb.rules:
        for lang in r.languages:
            by_lang.setdefault(lang, []).append(r)

    findings: list = []
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for fn in files:
            lang = _lang_of(fn)
            if not lang or lang not in by_lang:
                continue
            path = os.path.join(root, fn)
            rel = os.path.relpath(path, repo_dir)
            try:
                with open(path, errors="ignore") as fh:
                    lines = fh.readlines()
            except OSError:
                continue
            for i, line in enumerate(lines, 1):
                for rule in by_lang[lang]:
                    if rule.regex.search(line):
                        dep = dep_for(rule)
                        status, severity, why = _classify(rule, dep)
                        raw = severity
                        if rule.confidence == "low" and severity == "high":
                            severity = "medium"      # don't over-alarm on fuzzy patterns
                        ctx = "".join(lines[max(0, i - 3):i + 2]).rstrip()[:600]
                        findings.append(Finding(
                            rule.id, rule.package, rule.symbol, rel, i, line.rstrip()[:160],
                            status, severity, why, rule.fix_hint, rule.confidence, rule.url,
                            context=ctx, raw_severity=raw))
    if jev is not None:
        findings = confirm_low_confidence(findings, jev)
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: (order.get(f.severity, 3), f.file, f.line))
    return findings


def confirm_low_confidence(findings: list, jev) -> list:
    """Judge every low-confidence finding with Jev. Promote (confidence -> medium,
    severity restored) at/above CONFIRM_THRESHOLD, drop below REJECT_THRESHOLD, keep
    the rest as low-confidence for a human."""
    from .judgments import CONFIRM_THRESHOLD, REJECT_THRESHOLD, confirm_findings
    low = [f for f in findings if f.confidence == "low"]
    if not low:
        return findings
    probs = confirm_findings(low, jev)
    keep, dropped = [], set()
    for idx, f in enumerate(low):
        p = probs.get(idx)
        if p is None:
            continue
        f.jev_p = round(p, 3)
        if p >= CONFIRM_THRESHOLD:
            f.confidence = "medium"
            f.severity = f.raw_severity or f.severity
            f.why += f" (receiver confirmed by Jev, p={p:.2f})"
        elif p < REJECT_THRESHOLD:
            dropped.add(id(f))
    return [f for f in findings if id(f) not in dropped]
