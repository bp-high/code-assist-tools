"""Core types. Dataclasses + str enums, stdlib only, so the pipeline runs with
zero installs. Production uses pydantic for tool I/O validation at the MCP edge."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class NodeKind(str, Enum):
    REPO = "Repo"
    SERVICE = "Service"
    PACKAGE = "Package"
    FILE = "File"
    SYMBOL = "Symbol"        # function | method | class | struct | interface
    ENDPOINT = "Endpoint"    # RPC | HTTP route
    MESSAGE = "Message"      # proto message | DTO
    DATASTORE = "DataStore"  # db | cache
    TOPIC = "Topic"          # kafka | queue
    CONFIG = "Config"
    EXTERNALDEP = "ExternalDep"


class EdgeKind(str, Enum):
    # structural (intra-service, from SCIP)
    DEFINES = "DEFINES"
    IMPORTS = "IMPORTS"
    CALLS = "CALLS"
    IMPLEMENTS = "IMPLEMENTS"
    TESTED_BY = "TESTED_BY"
    # contract (cross-service, from proto / OpenAPI / Kafka schemas)
    EXPOSES = "EXPOSES"          # service -> endpoint
    CONSUMES = "CONSUMES"        # service -> endpoint (sync call out)
    ACCEPTS = "ACCEPTS"          # endpoint -> message
    RETURNS = "RETURNS"          # endpoint -> message
    PRODUCES = "PRODUCES"        # service -> topic
    SUBSCRIBES = "SUBSCRIBES"    # service -> topic
    READS = "READS"             # service -> datastore
    WRITES = "WRITES"           # service -> datastore
    DEPENDS_ON = "DEPENDS_ON"    # service -> service (static, derived)
    # runtime (trace-fused). carries observed metadata in attrs
    OBSERVED_DEPENDS_ON = "OBSERVED_DEPENDS_ON"  # service -> service, weighted


@dataclass(frozen=True)
class Node:
    id: str
    kind: NodeKind
    name: str
    # path, language, signature, body, line, service, handler, engine, ...
    attrs: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    kind: EdgeKind
    # line, call_count, p95_ms, error_rate, window, derived, ...
    attrs: dict = field(default_factory=dict)


@dataclass
class CodeFacts:
    """Indexer output, backend-agnostic. SCIP, proto, manifests and traces all
    normalise into this before the graph is built."""
    repo: str
    commit: str
    nodes: list[Node] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)


@dataclass
class ContextUnit:
    node_id: str
    title: str
    content: str
    kind: str           # focus | neighbor | fact
    tokens: int


@dataclass
class ContextPack:
    """Token-budgeted, graph-expanded, cited bundle returned by code.context_pack."""
    task: str
    units: list[ContextUnit]
    citations: list[str]
    total_tokens: int
    budget: int
    truncated: bool


@dataclass
class BlastRadius:
    seed: str
    impacted_symbols: list[str]
    impacted_files: list[str]
    impacted_services: list[str]
    impacted_endpoints: list[str]
    observed_hot_paths: list[dict]   # trace-fused edges actually exercised in prod


@dataclass
class RunResult:
    """Parsed output of one off-the-shelf agent invocation (Claude Code / opencode)."""
    ok: bool
    text: str
    cost_usd: float
    duration_ms: int
    num_turns: int
    model_usage: dict
    raw: dict
    error: Optional[str] = None


def est_tokens(s: str) -> int:
    """Cheap token estimate (~4 chars/token). Swap for a real tokenizer in prod."""
    return max(1, len(s) // 4)
