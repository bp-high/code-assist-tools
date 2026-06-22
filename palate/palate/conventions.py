"""Convention / "taste" miner.

Learns the codebase's *actual* conventions from the code-graph instead of asking a
human to write guidelines. Each convention records the node ids it applies to
(`covers`), which lets the optimizer score how well a playbook covers the conventions
a task's gold solution actually needs.

Quality guards (learned from real repos, e.g. grill's generated protobuf code):
  - generated code (`*.pb.go`, etc.) is not house style -> excluded from all mining;
  - boilerplate stdlib/proto interfaces (`String`, `Reset`, `ProtoMessage`, …) are
    never conventions -> dropped;
  - rule *text* is crisp and imperative — evidence counts live in `weight`/`examples`,
    not in the agent-facing statement;
  - layout/naming are capped to the strongest few so the playbook isn't one rule per
    subfolder; conventions are de-duplicated.

The richer-rule-text seam is `reflect.ClaudeSummariser` (Claude Code rewrites the
statements); the deterministic ones keep mining offline and testable."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

from .playbook import BASE_PREAMBLE, Playbook, Rule
from .tokens import tokenize

# Files whose symbols are generated, not authored — never house style.
_GENERATED_FILE = re.compile(
    r"\.pb\.go$|\.pb\.gw\.go$|\.gen\.go$|_generated\.go$|\.generated\.|/generated/|"
    r"_pb2\.py$|_pb2_grpc\.py$|\.g\.dart$|\.designer\.cs$", re.I)
# Interface names that are stdlib/proto boilerplate, never a repo convention.
_BOILERPLATE_IFACE = {
    "String", "Reset", "ProtoMessage", "ProtoReflect", "Message", "MessageV1",
    "Stringer", "Descriptor", "EnumDescriptor", "GoString", "Marshal", "Unmarshal",
    "Marshaler", "Unmarshaler", "Size", "Error", "Type",
}


@dataclass(frozen=True)
class Convention:
    id: str
    kind: str                 # interface | naming | layout | testing | data
    statement: str            # crisp, imperative, agent-facing (no counts)
    covers: frozenset         # node ids this convention applies to
    weight: int               # evidence count (metadata, not in the statement)
    examples: tuple = ()

    def to_rule(self) -> Rule:
        return Rule(id=self.id, text=self.statement, tags=(self.id,), source="mined")


def _dirname(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in (path or "") else "."


def _leaf(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1] or path


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


_IDENT = re.compile(r"^[A-Za-z_$][\w$]*$")


def _is_generated(node: dict) -> bool:
    path = (node.get("attrs", {}) or {}).get("path", "") or ""
    return bool(_GENERATED_FILE.search(path))


def _is_noise(node: dict) -> bool:
    """Exclude from conventions: generated code, and symbols whose name isn't a real
    identifier (e.g. scip-typescript emits parameter/local artifacts like `(defaultVal`).
    Keeps Palate robust to whatever an indexer emits."""
    name = node.get("name", "") or ""
    return _is_generated(node) or not _IDENT.match(name)


def looks_like_method(iface_name: str, member_names: list) -> bool:
    """A SCIP 'interface' whose implementers all share its own name is really a
    single method (e.g. `Start` implemented by `Start`, `Start`), not a real
    extension point. Drop those — keep interfaces with distinct implementers."""
    if not member_names:
        return False
    same = sum(1 for m in member_names if m == iface_name)
    return same >= max(2, int(0.6 * len(member_names)))


def mine_conventions(graph, min_support: int = 2, max_layout: int = 6,
                     max_naming: int = 5) -> list:
    """Return mined conventions, strongest (most evidence) first. `graph` is anything
    exposing `.snapshot()` (a CodeGraph or a Cartograph store)."""
    snap = graph.snapshot()
    nodes = {n["id"]: n for n in snap["nodes"]}
    edges = snap["edges"]
    # symbols defined in generated files — excluded from every convention
    generated = {nid for nid, n in nodes.items() if _is_noise(n)}

    interface, naming, layout, other = [], [], [], []

    # --- interface adherence -----------------------------------------------
    impls = defaultdict(list)
    for e in edges:
        if e["kind"] == "IMPLEMENTS" and e["src"] not in generated:
            impls[e["dst"]].append(e["src"])
    for iface, members in impls.items():
        iname = nodes.get(iface, {}).get("name", iface)
        members = [m for m in members if m not in generated]
        member_names = [nodes[m]["name"] for m in members if m in nodes]
        if len(members) < min_support or iname in _BOILERPLATE_IFACE \
                or looks_like_method(iname, member_names):
            continue
        ex = tuple(sorted(set(member_names))[:3])
        interface.append(Convention(
            id=f"iface:{iname}", kind="interface",
            statement=f"To add {_article(iname)} {iname}, implement the `{iname}` interface; mirror the closest existing one.",
            covers=frozenset(members + [iface]), weight=len(members), examples=ex))

    # --- naming conventions (frequent CamelCase prefix) --------------------
    symbols = [(nid, n["name"]) for nid, n in nodes.items()
               if n["kind"] == "Symbol" and nid not in generated]
    prefix_nodes = defaultdict(list)
    for nid, name in symbols:
        toks = tokenize(name)
        if toks:
            prefix_nodes[toks[0]].append(nid)
    thresh = max(min_support + 1, int(0.05 * len(symbols)))
    for prefix, nids in prefix_nodes.items():
        if len(nids) >= thresh and len(prefix) > 2:
            naming.append(Convention(
                id=f"naming:{prefix}", kind="naming",
                statement=f"Prefix related {prefix.capitalize()}-family symbols with `{prefix.capitalize()}` consistently.",
                covers=frozenset(nids), weight=len(nids)))

    # --- layout conventions (dirs that concentrate authored symbols) -------
    defines = defaultdict(list)
    for e in edges:
        if e["kind"] == "DEFINES":
            defines[e["src"]].append(e["dst"])
    dir_syms = defaultdict(list)
    for fid, syms in defines.items():
        if _is_generated(nodes.get(fid, {})):
            continue
        path = nodes.get(fid, {}).get("attrs", {}).get("path") or nodes.get(fid, {}).get("name", "")
        d = _dirname(path)
        if d not in (".", ""):
            dir_syms[d].extend(s for s in syms if s not in generated)
    for d, syms in dir_syms.items():
        if len(syms) >= max(3, min_support + 1):
            layout.append(Convention(
                id=f"layout:{d}", kind="layout",
                statement=f"Put new {_leaf(d)} code in `{d}/`, alongside the existing files.",
                covers=frozenset(syms), weight=len(syms)))

    # --- testing conventions ------------------------------------------------
    test_nodes = [nid for nid, n in nodes.items()
                  if n["kind"] == "Symbol" and nid not in generated
                  and (n["name"].startswith("Test")
                       or (n.get("attrs", {}).get("path", "") or "").endswith(("_test.go", "_test.py")))]
    if len(test_nodes) >= min_support:
        other.append(Convention(
            id="testing:convention", kind="testing",
            statement="Put tests in `*_test` files, name test functions `Test*`, and reuse the repo's test harness.",
            covers=frozenset(test_nodes), weight=len(test_nodes)))

    # --- data conventions (service -> datastore) ---------------------------
    writes = defaultdict(set)
    for e in edges:
        if e["kind"] in ("WRITES", "READS"):
            s, d = nodes.get(e["src"]), nodes.get(e["dst"])
            if s and d and s["kind"] == "Service":
                writes[s["name"]].add(d["name"])
    for svc, stores in writes.items():
        if stores:
            covered = frozenset(nid for nid, n in nodes.items() if n["name"] == svc)
            other.append(Convention(
                id=f"data:{svc}", kind="data",
                statement=f"Route `{svc}` storage through {', '.join(sorted(stores))}.",
                covers=covered, weight=len(stores)))

    # cap the noisy categories to their strongest few, keep the rest in full
    interface.sort(key=lambda c: -c.weight)
    naming.sort(key=lambda c: -c.weight)
    layout.sort(key=lambda c: -c.weight)
    convs = interface + naming[:max_naming] + layout[:max_layout] + other

    # de-duplicate by id, then by statement text (keep the highest-weight one)
    seen_id, seen_text, out = {}, set(), []
    for c in sorted(convs, key=lambda c: -c.weight):
        if c.id in seen_id or c.statement in seen_text:
            continue
        seen_id[c.id] = True
        seen_text.add(c.statement)
        out.append(c)
    out.sort(key=lambda c: -c.weight)
    return out


def build_seed_playbook(graph, name: str = "Repo", min_support: int = 2) -> Playbook:
    """A playbook that includes every mined convention — the 'dump everything'
    baseline the optimizer then trims to a high-coverage, low-token version."""
    convs = mine_conventions(graph, min_support=min_support)
    return Playbook(name=name, base=BASE_PREAMBLE, rules=[c.to_rule() for c in convs])
