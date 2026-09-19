# Cartograph (skeleton)

A service-level code knowledge graph for off-the-shelf coding agents. Not another
code-graph MCP: the service-graph layer on top of proven indexers (SCIP), with
cross-service contract edges and trace-fused runtime edges, exposed over MCP, with
a graph-generated eval harness.

This is a runnable skeleton, not a product. It demonstrates the architecture and
the load-bearing pieces. See `cartograph-prototype-plan.md` for the full design,
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the system walkthrough with
reproduced results, and [`docs/RESEARCH.md`](docs/RESEARCH.md) for the
literature→code mapping (what is supported by 2025–26 work vs the novel claims).

A companion tool, **[Palate](../palate)** (its own standalone project), pairs with
this graph: it mines the codebase's conventions into a `CLAUDE.md` and tunes that
playbook with a GEPA-style coverage-vs-token optimizer. Palate runs on any graph
snapshot (with or without Cartograph); point it at a Cartograph `graph.json` for a
cross-repo, contract- and trace-aware convention source. Cartograph is the map; Palate
is the house style.

## Run the demo (zero installs)

```bash
python scripts/demo.py
```

Uses the in-memory backend and two fixtures, so it runs without Kuzu, the MCP
SDK, or network. It indexes `grill` plus a synthetic mesh into one cross-repo
graph and exercises every tool:

1. index two repos into one graph
2. `who_calls` (deterministic, zero model calls)
3. `context_pack` (graph-expanded, token-budgeted, cited)
4. `blast_radius` (static plus trace-fused hot paths)
5. `data_flow` (service-to-service path)
6. Track A grounding QA (auto-generated, verifiable from the graph)
7. the `claude -p` cost and latency parser
8. the ablation table shape

## The retrieval + context-engineering layer

```bash
python scripts/retrieval_demo.py        # zero installs
cartograph retrieval-eval --graph graph.json   # the offline ablation, on your graph
```

The graph is a ranking prior, not just a lookup. The pipeline is the standard
hybrid stack with a graph channel: **recall** (BM25 + dense embeddings +
personalized PageRank from the query's seeds) → **fuse** (RRF) → **rerank** (linear
model over structural + trace features). On the graph-derived benchmark, recall@5
climbs **lexical 0.63 → +graph 0.74 → +rerank/trace 0.82** — the graph channel is
the biggest single jump, which is the JD's "not prompt quality alone" thesis,
measured.

**On real code** — `scip-go` indexes of two Swiggy Go repos — the same layers beat
lexical-only: `Swiggy/grill` (643 nodes, 1207 CALLS) **recall@5 +27% (0.31 → 0.40)**,
and `Swiggy/ddb-ondemand-protector` (48 nodes) **+59% (0.41 → 0.65)**. Consistent
direction, honest (harder) absolute numbers. See
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) §4b. Reproduce with `scripts/swiggy_demo.sh`.

Everything around it is the "system around the model":

- **Retrieval eval as the proof** (`eval_retrieval.py`). The benchmark, its
  per-layer ablation, and the reranker's training labels are all derived from the
  graph — no human annotation — and run offline without an LLM. The reranker
  **self-trains** on those labels (`cartograph train-reranker`).
- **Deterministic-answer routing** (`router.py`). Structural questions ("who calls
  X", "path A→B", "blast radius of X") are answered from the graph with **no model
  call**; open-ended tasks get a model tier + context budget by difficulty.
- **Context engineering** (`context.py`). Ranked, token-budgeted packs with full
  bodies for the focus and compressed **cards** for dependencies; **trace-grounded**
  (hot-path facts inline); a **contract-first** packer for cross-service edits; and
  a **context ledger** (retrieved vs used → faithfulness).
- **Structural pattern search** (`ranking.find_similar`). "Other code shaped like
  this" by graph structure, not text — the JD's "implementation patterns".
- **Trace fusion** (`runtime.py`). `hot_paths` overlays production traffic on static
  edges; `fault_propagation` ranks root causes downstream of a symptom (proximity ×
  observed error rate). The OTel-spans × cross-repo-static-graph intersection is the
  novel claim (see `docs/RESEARCH.md`).
- **Research-grounded eval** (`eval_retrieval.py`, `eval_tasks.py`). Hard-negative
  intrusion (COREB) and performance-per-dollar (SweRank) in the ablation; a
  cross-service `contract_integrity` verifier (DI-Bench/MicroRemed) and
  `blast_radius_precision` (weak-oracle-resistant, per The SWE-Bench Illusion).
- **Context-rot controls** (`context.py`). Lost-in-the-middle ordering
  (Lost-in-the-Middle, TACL 2024) and token-growth instrumentation (Context Rot).

Pure-stdlib and deterministic so it runs offline; the production seams are the
`Embedder` (swap the hashing default for a code-embedding model) and the reranker
weights (learned from the graph).

## What maps to what

| Plan section            | File                                                        |
| ----------------------- | ----------------------------------------------------------- |
| KG spec, build sources  | `cartograph/models.py`, `cartograph/indexer.py`             |
| Graph store + Kuzu DDL  | `cartograph/graphstore.py` (`KUZU_SCHEMA`)                   |
| Hybrid retrieval + rerank | `cartograph/ranking.py` (`HybridRetriever`)               |
| Retrieval eval, ablation, reranker training | `cartograph/eval_retrieval.py`            |
| Routing + adaptive budget | `cartograph/router.py` (`route`)                          |
| Context packs, cards, contracts, ledger | `cartograph/context.py` (`build_smart_pack`) |
| Blast radius            | `cartograph/retrieval.py` (`compute_blast_radius`)          |
| MCP server surface      | `cartograph/server.py` (FastMCP tools)                      |
| Agent eval harness, ablation | `cartograph/eval_runner.py`, `cartograph/eval_tasks.py` |
| Agent configs           | `configs/mcp.json`, `configs/opencode.json`                 |

The MCP surface now also exposes `search` (hybrid), `find_similar`, `smart_context`,
`contract_pack`, and `route`. CLI: `cartograph {build,index,serve,qa,retrieval-eval,train-reranker,ablate}`.

## The three differentiators, in code

1. Build on SCIP, do not reinvent name resolution. `indexer.load_scip_index`
   parses real SCIP (compiler-accurate, cross-repo, proto<->binding aware);
   `parse_scip_symbol` shows the symbol format. tree-sitter is fallback only.
2. Cross-service layer. The contract edges (`EXPOSES` / `CONSUMES` / `ACCEPTS` /
   `RETURNS` / `PRODUCES` / `SUBSCRIBES`) and `Endpoint` / `Message` / `Topic`
   nodes span services, not files. See `fixtures/boutique.facts.json`.
3. Trace fusion. `indexer.ingest_traces` folds OpenTelemetry spans into
   `OBSERVED_DEPENDS_ON` edges weighted by real call_count / p95 / error_rate.
   `blast_radius` surfaces the hot paths.

## The Swiggy scenario (one script)

```bash
scripts/swiggy_demo.sh            # builds the graph + writes .mcp.json
```

If Go + `scip-go` are present it clones `Swiggy/grill`, emits a precise SCIP index,
and indexes it. Otherwise it falls back to the pre-baked grill + mesh fixtures so
the scenario still runs offline. Either way you get a `graph.json` the MCP server
serves and a `.mcp.json` the agent reads, and it prints the exact next commands.

## Run it for real (step by step)

```bash
pip install -e .                       # installs the `cartograph` CLI (+ kuzu, mcp, ...)

# 1. precise index per service (example: grill, Go), in the grill checkout:
scip-go --output index.scip            # sourcegraph/scip-go; the module was renamed,
                                       # so build from source: git clone it && go build ./cmd/scip-go
scripts/gen_scip_pb2.sh                # bindings from cartograph/scip.proto (canonical SCIP schema)

# 2. build the graph (portable graph.json; use graph.kuzu once kuzu is installed)
cartograph index --scip index.scip --repo grill --out graph.json
#   add cross-service contracts + runtime fusion:
#   cartograph index --scip index.scip --repo grill \
#       --contracts proto/*.proto --traces traces.json --out graph.json

# 3. wire into an agent (graph.json sits in the repo the agent edits)
#    Claude Code: copy configs/mcp.json to .mcp.json
#    opencode:    merge configs/opencode.json into opencode.json
cartograph serve --graph graph.json    # or: CARTOGRAPH_GRAPH=graph.json python -m cartograph.server

# 4. sanity-check what the agent will see, then run the ablation
cartograph qa --graph graph.json
cartograph ablate --repo ./grill --mcp-config .mcp.json --verify grill_slt
```

The eval harness drives the real agent headless (`claude -p ... --output-format
json`) and reads cost and latency straight from its output. For a Go service,
Swiggy's own grill SLT framework is the deterministic verifier
(`eval_tasks.grill_slt`).

## Jev (System One) seam

With `TYPESAFE_API_KEY` set (see [`../jev/README.md`](../jev/README.md)) the server turns
Jev on by itself (`CARTOGRAPH_JEV=0` to disable); the CLIs take `--jev`. Questions and
thresholds: [`cartograph/judgments.py`](cartograph/judgments.py).

- **`route`** — the regexes still answer first (exact, free). On a miss, one Jev request
  picks the graph tool (Choice over 11), decides *is this purely structural?* (Noul) and
  the task shape; a second request **selects** the entity from `code_search` candidates
  (with a `none` option — nothing is ever invented). Unsure → the model route, with the
  tier and budget sized from the shape.
- **`search`** — a `judge` rerank feature: one Noul per candidate, 20 per request, "must a
  developer read or change this for `query`?". Weight 0 offline; `cartograph
  retrieval-eval --jev` adds a `+jev` row (recall, nDCG, hard-negative intrusion, and the
  real Jev cost per 1k queries), `train-reranker --jev` learns the weight from graph-gold
  labels.
- **`smart_context`** — per hit, Choice `full_body` / `card` / `skip` replaces rank-position
  tiering; `judgments.mark_used_by_answer` fills the ledger's used-flags after the agent
  answers so `ContextLedger.utilization()` is a measurement, not a placeholder.
- **`ablate --jev`** — the `claude --model` tier is routed per task prompt.

## Tests

```bash
pip install -e ".[dev]" && pytest -q
```

Covers the SCIP walk (with a real-protobuf round-trip when `scip_pb2` is
generated), snapshot persistence, retrieval, contract parsing, and the cost parser.

## Notes

- The zero-install demo uses hand-derived fixtures (grill from its README; the mesh
  is synthetic). The real path is `cartograph index` over `scip-go` output + protos
  + OTel traces; both normalise into the same `CodeFacts`.
- `cartograph build`/`index` persist a portable `graph.json` snapshot, so the MCP
  server serves real data with zero installs. `pip install kuzu` and use a
  `graph.kuzu` to make Kuzu the durable source of truth (a `.json` sidecar is also
  written as a fallback).
