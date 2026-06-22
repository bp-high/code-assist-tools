"""The deprecation knowledge base: rules extracted from library changelogs.

A Rule says "library X deprecated/removed API Y between versions A and B; here's how
to detect it (pattern) and fix it (replacement/fix_hint)." The seed DB
(data/deprecations.json) is small and curated; `changelog.ingest` grows it from real
changelogs. Version handling is a tiny semver-ish comparator (no third-party deps)."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Optional

_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "data", "deprecations.json")


# --- versions --------------------------------------------------------------

def parse_version(v: Optional[str]) -> tuple:
    """'1.24.0' -> (1, 24, 0). Best-effort; non-numeric components -> 0."""
    if not v:
        return ()
    out = []
    for part in re.split(r"[.\-+]", str(v).strip().lstrip("vV")):
        m = re.match(r"\d+", part)
        out.append(int(m.group()) if m else 0)
    return tuple(out)


def _pad(a: tuple, b: tuple) -> tuple:
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def ge(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    x, y = _pad(parse_version(a), parse_version(b))
    return x >= y


def lt(a: Optional[str], b: Optional[str]) -> bool:
    if not a or not b:
        return False
    x, y = _pad(parse_version(a), parse_version(b))
    return x < y


# --- rules -----------------------------------------------------------------

@dataclass(frozen=True)
class Rule:
    id: str
    package: str
    kind: str                       # removal | deprecation | param_rename | move | signature
    symbol: str
    pattern: str
    message: str
    fix_hint: str = ""
    replacement: Optional[str] = None
    deprecated_in: Optional[str] = None
    removed_in: Optional[str] = None
    languages: tuple = ()
    aliases: tuple = ()
    confidence: str = "medium"      # high | medium | low
    url: str = ""

    @property
    def regex(self) -> "re.Pattern":
        return re.compile(self.pattern)

    def names(self) -> set:
        return {self.package.lower(), *(a.lower() for a in self.aliases)}


def load_db(path: Optional[str] = None) -> list:
    with open(path or _DATA) as fh:
        raw = json.load(fh)
    rules = []
    for r in raw.get("rules", []):
        rules.append(Rule(
            id=r["id"], package=r["package"], kind=r["kind"], symbol=r["symbol"],
            pattern=r["pattern"], message=r["message"], fix_hint=r.get("fix_hint", ""),
            replacement=r.get("replacement"), deprecated_in=r.get("deprecated_in"),
            removed_in=r.get("removed_in"), languages=tuple(r.get("languages", [])),
            aliases=tuple(r.get("aliases", [])), confidence=r.get("confidence", "medium"),
            url=r.get("url", "")))
    return rules


@dataclass
class KnowledgeBase:
    rules: list = field(default_factory=list)

    @classmethod
    def load(cls, path: Optional[str] = None) -> "KnowledgeBase":
        return cls(load_db(path))

    def for_package(self, name: str) -> list:
        n = name.lower()
        return [r for r in self.rules if n in r.names()]

    def packages(self) -> set:
        return {r.package.lower() for r in self.rules}
