"""Parse dependency manifests into (name, version-window) and flag *loose* constraints.

A constraint with an open upper bound (`numpy>=1.20`, `xgboost`, `react: "*"`) lets a
resolver pull a future major — that's where a removed API silently breaks. Almanac
keys its nudge off exactly that: loose constraint + a known removal in reach = risk.

Supports requirements.txt, pyproject.toml (light), package.json, go.mod. Pure-stdlib."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class Dependency:
    name: str
    raw: str                      # the constraint as written
    source: str                   # manifest file (relative)
    lower: Optional[str] = None   # min allowed version
    upper: Optional[str] = None   # exclusive upper bound; None = open
    pinned: bool = False

    @property
    def open_upper(self) -> bool:
        """Allows an arbitrarily newer major — the risky, 'loose' case."""
        return self.upper is None and not self.pinned

    def allows(self, version: Optional[str]) -> bool:
        """Could this constraint resolve to `version` (e.g. a removal version)?"""
        from .knowledge import ge, lt
        if not version:
            return False
        if self.lower and lt(version, self.lower):
            return False
        if self.upper and not lt(version, self.upper):
            return False
        return True


# --- pip / PEP 508 specifiers ----------------------------------------------

def _bump(v: str, idx: int) -> str:
    parts = [int(x) for x in re.findall(r"\d+", v)] or [0]
    while len(parts) <= idx:
        parts.append(0)
    parts[idx] += 1
    return ".".join(str(p) for p in parts[: idx + 1])


def _parse_pip_spec(spec: str) -> tuple:
    """Return (lower, upper, pinned) from a PEP 508-ish specifier string."""
    spec = spec.strip()
    if not spec:
        return None, None, False
    lower = upper = None
    pinned = False
    for clause in spec.split(","):
        m = re.match(r"\s*(==|>=|<=|~=|!=|>|<|\^)?\s*([0-9][\w.\*]*)", clause.strip())
        if not m:
            continue
        op, ver = m.group(1) or "==", m.group(2).rstrip(".*")
        if op == "==":
            lower, upper, pinned = ver, ver, True
        elif op in (">=", ">"):
            lower = ver
        elif op in ("<=", "<"):
            upper = ver if op == "<" else _bump(ver, len(re.findall(r"\d+", ver)) - 1)
        elif op == "~=":          # compatible release: ~=1.4 -> <2.0 ; ~=1.4.2 -> <1.5
            lower = ver
            comps = len(re.findall(r"\d+", ver))
            upper = _bump(ver, max(comps - 2, 0))
    return lower, upper, pinned


# --- npm semver ranges -----------------------------------------------------

def _parse_npm_range(r: str) -> tuple:
    r = r.strip()
    if r in ("", "*", "latest", "x") or r.startswith(("http", "git", "file", "workspace")):
        return None, None, False
    m = re.match(r"([\^~>=<]*)\s*v?([0-9][\w.\-]*)", r)
    if not m:
        return None, None, False
    op, ver = m.group(1), m.group(2)
    if op == "^":
        return ver, _bump(ver, 0), False              # <next major
    if op == "~":
        return ver, _bump(ver, 1), False              # <next minor
    if op in (">=", ">"):
        return ver, None, False
    if op in ("<=", "<"):
        return None, ver, False
    return ver, ver, True                              # exact pin


# --- manifest readers ------------------------------------------------------

def _from_requirements(text: str, source: str) -> list:
    deps = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http")):
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]*\])?\s*(.*)$", line)
        if not m:
            continue
        name, spec = m.group(1), m.group(2)
        lo, up, pin = _parse_pip_spec(spec)
        deps.append(Dependency(name, spec or "(unpinned)", source, lo, up, pin))
    return deps


def _from_pyproject(text: str, source: str) -> list:
    # light: pull quoted "<name><spec>" entries from dependencies arrays
    deps = []
    for block in re.findall(r"dependencies\s*=\s*\[(.*?)\]", text, re.DOTALL):
        for s in re.findall(r"[\"']([^\"']+)[\"']", block):
            m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]*\])?\s*(.*)$", s)
            if m:
                lo, up, pin = _parse_pip_spec(m.group(2))
                deps.append(Dependency(m.group(1), m.group(2) or "(unpinned)", source, lo, up, pin))
    return deps


def _from_package_json(text: str, source: str) -> list:
    deps = []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return deps
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        for name, rng in (data.get(key) or {}).items():
            lo, up, pin = _parse_npm_range(str(rng))
            deps.append(Dependency(name, str(rng), source, lo, up, pin))
    return deps


def _from_gomod(text: str, source: str) -> list:
    deps = []
    for m in re.finditer(r"^\s*([\w.\-/]+)\s+v([0-9][\w.\-]*)", text, re.MULTILINE):
        if m.group(1) in ("module", "go", "require", "toolchain"):
            continue
        ver = m.group(2)
        deps.append(Dependency(m.group(1), "v" + ver, source, ver, ver, True))   # Go pins (MVS)
    return deps


_READERS = {
    "requirements.txt": _from_requirements,
    "pyproject.toml": _from_pyproject,
    "package.json": _from_package_json,
    "go.mod": _from_gomod,
}


def parse_manifests(repo_dir: str) -> list:
    """Find and parse all known manifests under repo_dir (shallow + one level)."""
    found: list = []
    for root, _dirs, files in os.walk(repo_dir):
        depth = root[len(repo_dir):].count(os.sep)
        if depth > 2 or "/.git" in root or "/node_modules" in root or "/.work" in root:
            continue
        for fn in files:
            reader = _READERS.get(fn)
            if reader:
                rel = os.path.relpath(os.path.join(root, fn), repo_dir)
                with open(os.path.join(root, fn), errors="ignore") as fh:
                    found.extend(reader(fh.read(), rel))
    # de-dupe by (name, source)
    seen, out = set(), []
    for d in found:
        k = (d.name.lower(), d.source)
        if k not in seen:
            seen.add(k); out.append(d)
    return out
