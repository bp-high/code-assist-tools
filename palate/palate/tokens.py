"""Tiny stdlib text utilities, vendored so Palate has no hard dependency on
Cartograph. Identical behaviour to Cartograph's so numbers line up when they share
a graph."""
from __future__ import annotations

import re

_WORD = re.compile(r"[A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def est_tokens(s: str) -> int:
    """Cheap ~4-chars/token estimate. Swap for a real tokenizer in production."""
    return max(1, len(s) // 4)


def tokenize(text: str) -> list[str]:
    """Identifier-aware tokenizer: `FlushDB` -> [flush, db]; `canned/redis.go` ->
    [canned, redis, go]."""
    out: list[str] = []
    for word in _WORD.findall(text or ""):
        pieces = _CAMEL.findall(word) or [word]
        out.extend(p.lower() for p in pieces if p)
    return out
