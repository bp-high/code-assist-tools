"""Context engineering: turn ranked graph nodes into a tight, cited, observable
context bundle for the agent.

Improvements over the BFS pack in retrieval.py:
  - ranked, not breadth-first: neighbours ordered by the hybrid retriever, so the
    budget buys the most relevant context first
  - tiered + compressed: full bodies for focus, one-line *cards* for neighbours,
    so a cross-service task costs ~hundreds of tokens, not whole files
  - trace-grounded: hot-path runtime facts attached inline where they exist
  - contract-first: a dedicated packer for cross-service edits (endpoint + messages
    + producers/consumers)
  - observable: a ContextLedger records what was retrieved, its cost, and (after the
    agent answers) what was actually used — the input to a faithfulness metric

Card summaries are deterministic templates here; the production seam is an LLM
summariser writing cached service/API cards. Two System One seams (judgments.py):
`tiering` decides per hit whether the task needs the full body, a card, or nothing;
`mark_used_by_answer` fills the ledger's used-flags so utilization is measured."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

from .graphstore import GraphStore
from .models import ContextPack, ContextUnit, EdgeKind, Node, NodeKind, est_tokens
from .ranking import HybridRetriever


# --- observability ledger --------------------------------------------------

@dataclass
class LedgerEntry:
    node_id: str
    title: str
    tier: str        # focus | card | contract | fact
    tokens: int
    score: float
    position: int = 0   # final placement in the pack (for lost-in-the-middle)
    used: bool = False


@dataclass
class ContextLedger:
    task: str
    entries: list[LedgerEntry] = field(default_factory=list)
    budget: int = 0
    truncated: bool = False
    ordering: str = "rank"      # rank | lost_in_middle
    rot_threshold: int = 0      # 0 = off; else flag packs that risk context rot

    @property
    def total_tokens(self) -> int:
        return sum(e.tokens for e in self.entries)

    @property
    def rot_risk(self) -> float:
        """total_tokens / threshold. >1.0 means the pack is large enough to risk
        the long-context degradation documented by Context Rot / Lost-in-the-Middle."""
        return round(self.total_tokens / self.rot_threshold, 3) if self.rot_threshold else 0.0

    def mark_used(self, node_ids: Iterable[str]) -> None:
        ids = set(node_ids)
        for e in self.entries:
            if e.node_id in ids:
                e.used = True

    def utilization(self) -> float:
        """Fraction of packed tokens the agent actually used. Low = wasted budget."""
        used = sum(e.tokens for e in self.entries if e.used)
        return round(used / self.total_tokens, 4) if self.total_tokens else 0.0

    def cited(self) -> list[str]:
        return [e.node_id for e in self.entries]


def _lost_in_the_middle(items: list) -> list:
    """Reorder a rank-sorted list so the strongest items sit at the head and tail and
    the weakest fall in the middle — the positional dead zone (Lost-in-the-Middle,
    TACL 2024; Context Rot, 2025). Input best-first -> [1st, 3rd, ..., 4th, 2nd]."""
    head, tail = [], []
    for i, it in enumerate(items):
        (head if i % 2 == 0 else tail).append(it)
    return head + tail[::-1]


def token_growth(history: list[int], threshold: int = 0) -> dict:
    """Context-rot instrumentation across a session: how the packed-token count grows
    turn over turn. Rising, un-compacted context is the empirically established
    failure mode for long agent runs."""
    if not history:
        return {"turns": 0, "total": 0, "peak": 0, "mean": 0.0, "over_threshold": 0}
    return {"turns": len(history), "total": sum(history), "peak": max(history),
            "mean": round(sum(history) / len(history), 1),
            "over_threshold": sum(1 for t in history if threshold and t > threshold)}


# --- cards (compression) ---------------------------------------------------

def _neighbors(store: GraphStore, nid: str, kind: EdgeKind, outgoing=True):
    edges = store.out_edges(nid, {kind}) if outgoing else store.in_edges(nid, {kind})
    names = []
    for e in edges:
        n = store.get_node(e.dst if outgoing else e.src)
        if n:
            names.append(n.name)
    return names


def trace_note(store: GraphStore, nid: str) -> str:
    """Inline runtime fact if this node sits on an observed (trace-fused) edge."""
    hot = None
    for e in store.in_edges(nid, {EdgeKind.OBSERVED_DEPENDS_ON}) + store.out_edges(nid, {EdgeKind.OBSERVED_DEPENDS_ON}):
        a = e.attrs or {}
        if hot is None or (a.get("call_count", 0) or 0) > hot.get("call_count", 0):
            hot = a
    if not hot:
        return ""
    return f"hot: {hot.get('call_count')} calls/{hot.get('window','?')} p95={hot.get('p95_ms')}ms err={hot.get('error_rate')}%"


def symbol_card(store: GraphStore, n: Node) -> str:
    """One-line skeleton: signature + key structural edges + trace note. The cheap
    way to include a dependency without its whole body."""
    bits = [n.attrs.get("signature") or n.name]
    calls = _neighbors(store, n.id, EdgeKind.CALLS, outgoing=True)
    impls = _neighbors(store, n.id, EdgeKind.IMPLEMENTS, outgoing=True)
    writes = _neighbors(store, n.id, EdgeKind.WRITES, outgoing=True)
    reads = _neighbors(store, n.id, EdgeKind.READS, outgoing=True)
    if impls:
        bits.append(f"implements {', '.join(impls)}")
    if calls:
        bits.append(f"calls {', '.join(calls[:5])}")
    if writes:
        bits.append(f"writes {', '.join(writes)}")
    if reads:
        bits.append(f"reads {', '.join(reads)}")
    note = trace_note(store, n.id)
    if note:
        bits.append(note)
    return "  // ".join(bits)


def service_card(store: GraphStore, n: Node) -> str:
    exposes = _neighbors(store, n.id, EdgeKind.EXPOSES, outgoing=True)
    consumes = _neighbors(store, n.id, EdgeKind.CONSUMES, outgoing=True)
    writes = _neighbors(store, n.id, EdgeKind.WRITES, outgoing=True)
    reads = _neighbors(store, n.id, EdgeKind.READS, outgoing=True)
    lang = n.attrs.get("language", "")
    bits = [f"service {n.name}" + (f" ({lang})" if lang else "")]
    if exposes:
        bits.append(f"exposes {', '.join(exposes)}")
    if consumes:
        bits.append(f"consumes {', '.join(consumes)}")
    if writes or reads:
        bits.append(f"data {', '.join(sorted(set(writes) | set(reads)))}")
    note = trace_note(store, n.id)
    if note:
        bits.append(note)
    return "  // ".join(bits)


def card(store: GraphStore, n: Node) -> str:
    if n.kind == NodeKind.SERVICE:
        return service_card(store, n)
    if n.kind == NodeKind.SYMBOL:
        return symbol_card(store, n)
    detail = n.attrs.get("signature") or n.attrs.get("engine") or n.kind.value
    return f"{n.name} [{n.kind.value}] {detail}"


# --- ranked, tiered, budgeted pack -----------------------------------------

def build_smart_pack(store: GraphStore, task: str, seeds: Optional[Iterable[str]] = None,
                     budget_tokens: int = 6000, retriever: Optional[HybridRetriever] = None,
                     max_focus: int = 2, order: str = "lost_in_middle",
                     rot_threshold: int = 0, tiering=None) -> tuple[ContextPack, ContextLedger]:
    """Rank with the hybrid retriever, then pack: full bodies for the top focus
    nodes, compressed cards for the rest, greedily to budget. `order` places the
    highest-value units at the head and tail (lost-in-the-middle mitigation).
    `tiering` (judgments.PackTiering) replaces rank-position tiering with a per-hit
    judgment: full_body / card / skip. Returns the pack and an observability ledger."""
    retriever = retriever or HybridRetriever(store)
    hits = retriever.search(task, seeds=seeds, limit=24)
    ledger = ContextLedger(task=task, budget=budget_tokens, ordering=order,
                           rot_threshold=rot_threshold)
    selected: list[tuple[ContextUnit, float]] = []
    total = 0

    tiers: dict = {}
    if tiering is not None:
        cands = [(h.node_id, card(store, store.get_node(h.node_id))) for h in hits if store.get_node(h.node_id)]
        tiers = tiering(task, cands) or {}
    n_focus = 0
    for rank, h in enumerate(hits):
        n = store.get_node(h.node_id)
        if not n:
            continue
        has_body = bool(n.attrs.get("body") or n.attrs.get("signature"))
        if tiers:
            from .judgments import MAX_FULL_BODIES
            tier_choice = tiers.get(h.node_id, "card")
            if tier_choice == "skip":
                continue
            is_focus = tier_choice == "full_body" and has_body and n_focus < MAX_FULL_BODIES
        else:
            is_focus = rank < max_focus and has_body
        if is_focus:
            n_focus += 1
            content = n.attrs.get("body") or n.attrs.get("signature") or n.name
            tier = "focus"
        else:
            content = card(store, n)
            tier = "card"
        title = f"{n.name} [{n.kind.value}]" + (f" - {n.attrs['path']}:{n.attrs.get('line','')}"
                                                 if n.attrs.get("path") else "")
        tokens = est_tokens(content) + est_tokens(title)
        if total + tokens > budget_tokens:
            ledger.truncated = True
            continue
        total += tokens
        selected.append((ContextUnit(n.id, title, content, tier, tokens), h.score))

    # selection is rank-ordered (best first); place high-value at head+tail.
    if order == "lost_in_middle":
        selected = _lost_in_the_middle(selected)
    units = [u for u, _ in selected]
    for pos, (u, score) in enumerate(selected):
        ledger.entries.append(LedgerEntry(u.node_id, u.title, u.kind, u.tokens, score, position=pos))

    pack = ContextPack(task=task, units=units, citations=[u.node_id for u in units],
                       total_tokens=total, budget=budget_tokens, truncated=ledger.truncated)
    return pack, ledger


# --- contract-first pack (cross-service edits) -----------------------------

def build_contract_pack(store: GraphStore, target: str) -> ContextPack:
    """Assemble the contract surface around a service or endpoint: each endpoint
    with the messages it accepts/returns, the service that exposes it, and the
    services that consume it. This is the cross-service context single-repo tools
    structurally cannot build."""
    hits = store.search_symbols(target, 3)
    node = next((h for h in hits if h.kind in (NodeKind.SERVICE, NodeKind.ENDPOINT)), None)
    if node is None:
        return ContextPack(task=target, units=[], citations=[], total_tokens=0, budget=0, truncated=False)

    endpoints = []
    if node.kind == NodeKind.SERVICE:
        endpoints = [store.get_node(e.dst) for e in store.out_edges(node.id, {EdgeKind.EXPOSES})]
    else:
        endpoints = [node]
    endpoints = [e for e in endpoints if e]

    units: list[ContextUnit] = []
    for ep in endpoints:
        accepts = _neighbors(store, ep.id, EdgeKind.ACCEPTS, outgoing=True)
        returns = _neighbors(store, ep.id, EdgeKind.RETURNS, outgoing=True)
        exposers = _neighbors(store, ep.id, EdgeKind.EXPOSES, outgoing=False)
        consumers = _neighbors(store, ep.id, EdgeKind.CONSUMES, outgoing=False)
        lines = [f"endpoint {ep.name}"]
        if exposers:
            lines.append(f"exposed by {', '.join(exposers)}")
        if accepts:
            lines.append(f"accepts {', '.join(accepts)}")
        if returns:
            lines.append(f"returns {', '.join(returns)}")
        if consumers:
            lines.append(f"consumed by {', '.join(consumers)}")
        note = trace_note(store, ep.id) or trace_note(store, node.id)
        if note:
            lines.append(note)
        content = "\n".join(lines)
        units.append(ContextUnit(ep.id, f"{ep.name} [contract]", content, "contract", est_tokens(content)))

    total = sum(u.tokens for u in units)
    return ContextPack(task=f"contract:{target}", units=units, citations=[u.node_id for u in units],
                       total_tokens=total, budget=total, truncated=False)
