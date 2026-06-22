"""Eval tasks and verifiers.

Track A (grounding) is auto-generated from the graph: the graph is ground truth
for structural facts, so questions get verifiable answers for free. Track B (task)
uses deterministic verifiers, including Swiggy's own grill SLT framework as the
reward signal on Go services."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

from .graphstore import GraphStore
from .models import EdgeKind, NodeKind


@dataclass
class TaskSpec:
    id: str
    prompt: str
    repo: str
    expected_files: set = field(default_factory=set)   # graph-derived blast radius
    verifier: str = "tests"


@dataclass
class QAItem:
    question: str
    answer: list[str]
    kind: str       # callers | datastores | accepts | ...


# Example Track B tasks on the first indexed repo (grill).
GRILL_TASKS = [
    TaskSpec(
        id="grill-tile38-cleaner",
        prompt=("Add a Cleaner implementation that flushes a Tile38 instance, "
                "mirroring the existing Redis FlushDB cleaner, and wire it into "
                "the supported-features table."),
        repo="grill",
        expected_files={"canned/tile38.go", "types.go"},
        verifier="grill_slt",
    ),
    TaskSpec(
        id="grill-sqs-assert",
        prompt="Add an AssertMessageCount assertion for SQS, matching the Kafka one.",
        repo="grill",
        expected_files={"canned/sqs.go"},
        verifier="go_test",
    ),
]


# --- deterministic verifiers ----------------------------------------------

def go_test(repo_dir: str, timeout: int = 600) -> bool:
    """Primary signal for a Go repo: the package tests pass."""
    try:
        p = subprocess.run(["go", "test", "./..."], cwd=repo_dir,
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode == 0
    except FileNotFoundError:
        return False


def patch_applies(repo_dir: str, diff_text: str) -> bool:
    try:
        p = subprocess.run(["git", "apply", "--check", "-"], cwd=repo_dir,
                           input=diff_text, capture_output=True, text=True)
        return p.returncode == 0
    except FileNotFoundError:
        return False


def blast_radius_match(touched: set, expected: set) -> float:
    """Jaccard overlap of files the agent touched vs the graph-derived expected
    set. Catches changes that miss part of the impact surface."""
    if not expected:
        return 1.0
    inter = len(touched & expected)
    union = len(touched | expected)
    return inter / union if union else 0.0


def blast_radius_precision(store: GraphStore, seed: str, touched_files: set) -> dict:
    """First-class blast-radius verifier (the eval the plan flags as build-first):
    score the files an agent changed against the graph-derived impact surface. A
    weak-oracle-resistant signal — a patch can pass tests yet miss part of the blast
    radius, which pass-rate alone (per The SWE-Bench Illusion) cannot catch."""
    from .retrieval import compute_blast_radius
    br = compute_blast_radius(store, seed)
    # symbol changes surface impacted files; service changes surface impacted
    # services/endpoints — fall back to that surface so the verifier works for both.
    expected = set(br.impacted_files) or set(br.impacted_services) | set(br.impacted_endpoints)
    if not expected:
        return {"precision": 1.0, "recall": 1.0, "f1": 1.0, "expected": [], "missed": []}
    hit = touched_files & expected
    precision = len(hit) / len(touched_files) if touched_files else 0.0
    recall = len(hit) / len(expected)
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {"precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3),
            "expected": sorted(expected), "missed": sorted(expected - touched_files)}


def contract_integrity(store: GraphStore) -> list[dict]:
    """Deterministic cross-service verifier (DI-Bench / MicroRemed): after a patch,
    confirm the contract graph still closes. Flags consumers pointing at an endpoint
    nothing exposes (a removed/renamed RPC) and endpoints whose request/response
    messages went missing. Empty list == contracts intact."""
    violations: list[dict] = []
    for ep in store.nodes_by_kind(NodeKind.ENDPOINT):
        exposers = store.in_edges(ep.id, {EdgeKind.EXPOSES})
        consumers = store.in_edges(ep.id, {EdgeKind.CONSUMES})
        if consumers and not exposers:
            violations.append({"kind": "unexposed_consumed_endpoint", "endpoint": ep.name,
                               "consumers": [store.get_node(c.src).name for c in consumers
                                             if store.get_node(c.src)]})
        for e in store.out_edges(ep.id, {EdgeKind.ACCEPTS, EdgeKind.RETURNS}):
            if store.get_node(e.dst) is None:
                violations.append({"kind": "missing_message", "endpoint": ep.name,
                                   "message": e.dst, "edge": e.kind.value})
    # consumers wired to an endpoint id that no longer exists at all
    for svc in store.nodes_by_kind(NodeKind.SERVICE):
        for e in store.out_edges(svc.id, {EdgeKind.CONSUMES}):
            if store.get_node(e.dst) is None:
                violations.append({"kind": "dangling_consume", "service": svc.name,
                                   "endpoint": e.dst})
    return violations


def grill_slt(repo_dir: str, timeout: int = 600) -> bool:
    """Swiggy-native verifier: run grill Service Level Tests (stub downstreams,
    assert on storage and queues). Here this delegates to `go test` over the SLT
    package; in a real service it invokes the grill-based suite for that service."""
    return go_test(repo_dir, timeout)


# --- Track A: graph-generated grounding QA --------------------------------

def generate_grounding_qa(store: GraphStore, limit: int = 10) -> list[QAItem]:
    """Walk the graph to emit verifiable questions. No labels needed: the graph
    is the answer key."""
    qa: list[QAItem] = []

    for n in store.nodes_by_kind(NodeKind.SYMBOL):
        callers = [store.get_node(e.src).name
                   for e in store.in_edges(n.id, {EdgeKind.CALLS})
                   if store.get_node(e.src)]
        if callers:
            qa.append(QAItem(f"Which functions call {n.name}?", sorted(callers), "callers"))
        if len(qa) >= limit:
            return qa

    for svc in store.nodes_by_kind(NodeKind.SERVICE):
        stores = [store.get_node(e.dst).name
                  for e in store.out_edges(svc.id, {EdgeKind.WRITES})
                  if store.get_node(e.dst)]
        if stores:
            qa.append(QAItem(f"Which datastores does {svc.name} write to?",
                             sorted(stores), "datastores"))
        if len(qa) >= limit:
            return qa

    for ep in store.nodes_by_kind(NodeKind.ENDPOINT):
        msgs = [store.get_node(e.dst).name
                for e in store.out_edges(ep.id, {EdgeKind.ACCEPTS})
                if store.get_node(e.dst)]
        if msgs:
            qa.append(QAItem(f"What message does {ep.name} accept?", sorted(msgs), "accepts"))
        if len(qa) >= limit:
            return qa

    return qa
