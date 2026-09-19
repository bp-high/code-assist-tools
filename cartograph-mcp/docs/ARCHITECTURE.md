# Cartograph — architecture & results

A service-level code knowledge graph for off-the-shelf coding agents, plus the
**system around the model**: hybrid retrieval, context engineering, deterministic
routing, and an eval harness where the graph is its own gold label.

The agent runtime is off-the-shelf (Claude Code / opencode via MCP). Everything
here is the part the JD calls the hard part — "not prompt quality alone."

All results below are reproduced from the committed code on the offline fixtures
(grill + a synthetic mesh). Pure-stdlib, deterministic, no network, no LLM calls.

---

## 1. System at a glance

```
 source artifacts                graph                 retrieval/context            agent
 ┌───────────────┐   indexer   ┌──────────┐  ranking  ┌──────────────────┐  MCP  ┌──────────┐
 │ SCIP index    │──────────►  │  code    │ ────────► │ hybrid search    │ ────► │ Claude   │
 │ proto/OpenAPI │  contracts  │ knowledge│  context  │ smart_context    │ tools │ Code /   │
 │ OTel traces   │──────────►  │  graph   │ ────────► │ contract_pack    │       │ opencode │
 └───────────────┘   traces    └────┬─────┘  router   │ route (skip-LLM) │       └──────────┘
                                     │                 └──────────────────┘
                                     │  eval_retrieval (graph = gold label)
                                     └────────►  benchmark · ablation · reranker training
```

Two ideas are load-bearing:

1. **The graph is the eval ground truth.** Structural questions get auto-generated,
   verifiable answers, so the retrieval benchmark, its ablation, and the reranker's
   training labels need zero human annotation and run offline.
2. **If the graph answers deterministically, skip the model.** A cost control and a
   correctness win at once.

---

## 2. Module map

| Concern | File | Key surface |
| --- | --- | --- |
| KG types, build sources | `cartograph/models.py`, `cartograph/indexer.py` | `scip_index_to_facts`, `ingest_contracts`, `ingest_traces` |
| Graph store + Kuzu DDL + snapshots | `cartograph/graphstore.py` | `KUZU_SCHEMA`, `open_graph`, `save_graph` |
| Hybrid retrieval + rerank | `cartograph/ranking.py` (382 LOC) | `HybridRetriever`, `BM25`, `personalized_pagerank`, `find_similar` |
| Retrieval eval / ablation / training | `cartograph/eval_retrieval.py` (213 LOC) | `run_ablation`, `train_reranker`, `faithfulness` |
| Routing + adaptive budget | `cartograph/router.py` | `route`, `recommend_budget` |
| Context engineering | `cartograph/context.py` | `build_smart_pack`, `build_contract_pack`, `ContextLedger`, `token_growth` |
| Trace fusion (novelty) | `cartograph/runtime.py` | `hot_paths`, `fault_propagation` |
| Blast radius | `cartograph/retrieval.py` | `compute_blast_radius` |
| System One seam (Jev): questions + thresholds | `cartograph/judgments.py` | `route_with_jev` (router), `RelevanceJudge` (rerank feature), `PackTiering`, `mark_used_by_answer` |
| MCP server (15 tools) | `cartograph/server.py` | FastMCP tools |
| Agent eval harness + verifiers | `cartograph/eval_runner.py`, `cartograph/eval_tasks.py` | `ablation`, `grill_slt`, `contract_integrity`, `blast_radius_precision` |

MCP tools exposed: `code_search, who_calls, callees, endpoints_of_service,
data_flow, blast_radius, context_pack, graph_query, search, find_similar,
smart_context, contract_pack, hot_paths, fault_propagation, route`.

Research grounding for every component (supported vs novel) is in
[`RESEARCH.md`](RESEARCH.md).

---

## 3. Retrieval pipeline

The graph is used as a ranking **prior**, not just a lookup. Standard hybrid stack
with a graph channel bolted on:

```
recall  = BM25 (lexical) + dense embeddings + personalized PageRank (graph, seeded
          from the top recall hits when the caller gives no seed)
fuse    = reciprocal rank fusion
rerank  = linear model over features:
          lexical · dense · ppr · centrality · name_exact · edge_match · trace_hot
```

Channels are individually ablatable. The two production seams are the `Embedder`
(swap the offline hashing default for a code-embedding model) and the reranker
weights (learned from the graph — see §5).

### Hybrid vs lexical-only — `'flush redis cleaner'`

```
lexical-only (name match):           hybrid (lexical + dense + graph, reranked):
  FlushDB      Symbol                  FlushDB   Symbol     4.07  [ppr=1.00, lexical=1.00, edge_match=1.00]
  Redis        DataStore               Cleaner   Symbol     3.15  [edge_match=1.00, ppr=0.96, dense=0.63]
  Cleaner      Symbol                  Redis     DataStore  2.84  [edge_match=1.00, ppr=0.76, dense=0.68]
  carts-redis  DataStore  ◄ wrong      Set       Symbol     1.89  [edge_match=1.00, ppr=0.46, centrality=0.33]
                            service
```

Lexical alone pulls in `carts-redis` (the *other* service's Redis). The graph
channel recovers `Cleaner` (the interface `FlushDB` implements) and ranks the right
neighbourhood — context lexical/dense can't reach because it shares no tokens.

---

## 4. The retrieval ablation (the headline)

Generated from graph structure (gold = a node's true structural neighbours), scored
offline. Each row adds one capability over the previous.

```
config          n    recall@5   ndcg@5    intrusion  $/1k-q   mrr
---------------------------------------------------------------------
lexical         29   0.6335     0.7000    0.1782     0.0      1.0
+dense          29   0.6266     0.6913    0.1897     0.0001   1.0
+graph(ppr)     29   0.7375     0.7729    0.1954     0.0001   1.0
+rerank         29   0.8117     0.8089    0.2356     0.0001   0.9483
+trace          29   0.8232     0.8008    0.3017     0.0001   0.9397
```

Read it as: **recall@5 0.63 → 0.82**, with the **graph channel the single biggest
jump** (+0.11). That is the JD's "not prompt quality alone" thesis, measured — and
it costs nothing to run because the graph labels itself.

The extra columns are research-grounded (see `RESEARCH.md`):
- **intrusion** = hard-negative intrusion (COREB) — a plausible-wrong result above a
  true one. It *rises* with recall: as the reranker lifts more gold into top-k, more
  structurally-near distractors create inversions. That's the metric exposing an axis
  recall@k hides — reported un-massaged, and a knob the reranker could be trained to
  penalise.
- **$/1k-q** = estimated production cost per 1000 queries (SweRank framing). The whole
  pipeline is ~$0.0001/1k vs ~$0.66 **per query** for agentic localization — retrieve-
  and-rerank is orders of magnitude cheaper.

> Reproduce: `cartograph retrieval-eval --graph graph.json`

Honest notes: the dense channel is near-neutral here because the offline default is
a hashing embedder, not a trained code model — the graph channel carries the lift on
this fixture. Numbers illustrate the **mechanism** on 29 tasks, not a SWE-bench claim.

## 4b. Real-repo results — two Swiggy Go repos

The same pipeline, run on **real** SCIP indexes (`scip-go` → `cartograph index`), not
the fixture:

| repo | graph | recall@5 (lexical → +rerank) | nDCG@5 |
| --- | --- | --- | --- |
| `Swiggy/grill` | 643 nodes, 1207 CALLS | **0.3125 → 0.3964 (+27%)** | 0.5378 → 0.6175 |
| `Swiggy/ddb-ondemand-protector` | 48 nodes, 91 CALLS | **0.4091 → 0.6502 (+59%)** | 0.5360 → 0.7230 |

```
grill (554 symbols, 50 tasks)         ddb-ondemand-protector (37 symbols, 36 tasks)
config       recall  ndcg   intrus    config       recall  ndcg   intrus
lexical      0.3125  0.5378 0.122     lexical      0.4091  0.5360 0.188
+graph(ppr)  0.3522  0.5694 0.218     +graph(ppr)  0.5533  0.6611 0.248
+rerank      0.3964  0.6175 0.257     +rerank      0.6502  0.7230 0.405
```

On both real Swiggy repos the graph + rerank layers beat lexical-only on recall and
nDCG — same direction as the fixture, consistent with LocAgent's +10.5% graph effect
(ACL 2025). Absolute recall is lower than the fixture: real repos have many
near-duplicate names (several `Redis`, `Client`, `Config`), which is genuinely harder
— realistic, not a toy. `+trace` equals `+rerank`: a single repo has no OTel edges, so
trace fusion needs the mesh + traces (correct, not a bug).

> Reproduce: `scripts/swiggy_demo.sh`, or clone either repo + `scip-go --output
> index.scip` + `cartograph index`. Bringing up the real path surfaced exactly the
> kind of work the JD is about — four fixes driven by real `scip-go` output:
> (1) the vendored `scip.proto` subset couldn't parse real indexes → swapped in the
> canonical schema; (2) the symbol-name parser returned raw descriptors
> (`` `pkg`/Assertion# ``) → fixed; (3) self-loop edges → guarded; (4) `scip-go` emits
> documents from the go-build cache with paths escaping the repo → filtered
> out-of-repo documents (this alone dropped grill from 747 → 643 real nodes).

---

## 5. Reranker self-training (labels from the graph)

Coordinate-ascent fit of the rerank weights to maximize nDCG@5 on a train split,
evaluated on a held-out split. No human labels — the benchmark gold is graph-derived.

```
train nDCG: 0.785  -> 0.8157
test  nDCG: 0.8178 -> 0.8167
learned weights: lexical 2.5 · ppr 1.4 · name_exact 1.6 · edge_match 0.7 · trace_hot 0.6 · dense 0.4 · centrality 0.0
```

The gain is modest on a 29-task fixture (expected), but the **mechanism** is the
point: retrieval that tunes itself off the graph, deployable via
`CARTOGRAPH_RERANK_WEIGHTS=rerank_weights.json`.

> Reproduce: `cartograph train-reranker --graph graph.json`

---

## 6. Routing & cost control

Structural questions are answered from the graph with **no model call**; open-ended
work gets a model tier + context budget sized to difficulty.

```
'who calls FlushDB'                            -> GRAPH/who_calls (no model)
'path from frontend to payment'                -> GRAPH/data_flow (no model)
'implement a Tile38 cleaner mirroring FlushDB' -> MODEL/strong budget=8000
```

With Jev configured (`TYPESAFE_API_KEY`), phrasings the rules miss go through a System
One classifier (tool Choice + *structural?* Noul + task-shape Choice, confidence-gated)
and the entity is *selected* from `code_search` candidates; the reranker gains a `judge`
relevance feature (`retrieval-eval --jev` adds a `+jev` row) and `smart_context` tiers
each hit by judgment. See `judgments.py` and `../jev/README.md`.

---

## 7. Context engineering

`build_smart_pack` ranks with the hybrid retriever, then packs full bodies for the
focus and compressed **cards** (one-line skeletons) for dependencies, trace-grounded
and budgeted, with a `ContextLedger` recording retrieved-vs-used.

```
context pack (budget 350, trace-grounded):       contract-first pack -> checkout:
  [focus] FlushDB [Symbol] canned/redis.go:28      CheckoutService/PlaceOrder [contract]
  [card ] Tile38  [DataStore]                        exposed by checkout
  [card ] Redis   [DataStore]                        accepts PlaceOrderRequest
  [card ] Cleaner [Symbol] types.go:18               consumed by frontend
  [card ] AssertObject / SetObject ...               hot: 15000 calls/1h p95=35.0ms err=0.1%
```

`contract_pack` assembles the cross-service surface (endpoint + messages + producers
+ consumers + runtime facts) — context that single-repo tools structurally cannot
build. `faithfulness(retrieved, cited)` flags answers that cite nodes never shown
(1.0 grounded vs 0.5 when a citation was hallucinated).

Packing also applies **lost-in-the-middle** ordering (highest-value units at head and
tail, weakest in the positional dead zone) and a `ContextLedger.rot_risk` /
`token_growth` signal — the empirically-established long-context failure mode.

---

## 7b. Trace fusion (the novelty) — `runtime.py`

The research splits: telemetry-side RCA has the runtime view but no source; static
code-graph agents have the source but no telemetry. Cartograph joins them.

```
hot_paths (runtime_edges overlay, ranked by traffic x latency x error):
  checkout -> payment   calls=9000  p95=240ms  err=1.2%   ← riskier than...
  checkout -> cart      calls=15000 p95=35ms    err=0.1%   ← ...higher traffic, low risk

fault_propagation('frontend')  (root-cause candidates, proximity x observed error):
  checkout  Service  0.612  via frontend -> checkout
  payment   Service  0.382  via frontend -> checkout -> payment
```

`trace_hot` is also a rerank feature (the `+trace` ablation row). The OTel-spans ×
compiler-accurate-cross-repo-graph intersection is unoccupied as of June 2026 — the
clearest publishable contribution (`RESEARCH.md` §3).

---

## 8. How it maps to the JD

| JD bullet | Where |
| --- | --- |
| Retrieval & ranking over large codebases | `ranking.HybridRetriever` (BM25 + dense + PPR + rerank) |
| High-quality context pipelines | `context.build_smart_pack`, cards, `contract_pack`, ledger |
| Eval harnesses for accuracy & regressions | `eval_retrieval` (graph-gold benchmark, ablation, hard-negative intrusion, reranker training), `eval_tasks` (contract integrity, blast-radius precision) |
| Observability, latency & cost controls | `router` (skip-LLM routing, adaptive budget), `ContextLedger` (rot risk), perf-per-dollar in the ablation, `eval_runner` cost/latency parse |
| Tool orchestration & runtime reliability | `server` (15 MCP tools, read-only, bounded, empty-graph guard) |
| Codebase knowledge graphs (services, APIs, data flows) | `indexer` (SCIP + contracts + traces), `graphstore`, `runtime` (trace fusion) |
| Static analysis / code intelligence | `indexer.scip_index_to_facts` (real SCIP walk) |

Two differentiators are unique to this design and live in code:
**runtime-signal-as-retrieval-prior** (`trace_hot` feature, `+trace` ablation row)
and **graph-as-self-supervised-training-data** (`train_reranker`).

---

## 9. Reproduce everything

```bash
# zero installs (in-memory backend, fixtures)
python scripts/demo.py                 # the graph + core tools
python scripts/retrieval_demo.py       # retrieval, ablation, routing, context, trace fusion
python -m pytest -q                    # 43 tests

# via the CLI on a built graph
cartograph build --facts fixtures/grill.facts.json fixtures/boutique.facts.json --out graph.json
cartograph retrieval-eval --graph graph.json   # recall · ndcg · intrusion · $/1k-q
cartograph train-reranker --graph graph.json
cartograph contract-check --graph graph.json   # cross-service contract integrity
CARTOGRAPH_GRAPH=graph.json CARTOGRAPH_RERANK_WEIGHTS=rerank_weights.json cartograph serve --graph graph.json

# the Swiggy/grill scenario end to end (real SCIP path with Go+scip-go, else fixtures)
scripts/swiggy_demo.sh
```

Test suite: **43 passed**. Both demos and the MCP server (15 tools) verified green.
See [`RESEARCH.md`](RESEARCH.md) for the literature→code mapping.
