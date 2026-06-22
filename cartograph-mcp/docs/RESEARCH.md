# Cartograph — research grounding

Why this design, and where it is **supported** by the 2025–2026 literature versus
where it makes a **novel** claim. The prototype *implements the mechanisms* at
fixture scale (offline, deterministic); it does not reproduce the cited papers'
benchmark numbers. Peer-reviewed anchors are flagged; the rest are preprints /
industry reports, called out as such.

## Thesis

The literature now repeatedly shows that **graph structure beats flat retrieval**
for repo-level tasks, and that the system around the model — retrieval, context
engineering, execution-based eval — drives accuracy more than the prompt:

- **LocAgent** (ACL 2025): code-graph guidance gives **+10.5% localization accuracy**
  over no-graph agents (92.7% file-level), +12% issue resolution at Pass@10.
- **CGM** (NeurIPS 2025): graph-integrated repo model, best open-weight on SWE-bench Lite.
- **SWE-agent** (NeurIPS 2024): the agent-computer interface materially changes performance.

Cartograph's `+graph(ppr)` ablation row reproduces the *shape* of LocAgent's finding
on its own graph-derived benchmark: recall@5 **0.63 → 0.74** when the graph channel
is switched on (`cartograph retrieval-eval`).

## Component → code → grounding

| Cartograph component | File | Grounding | Status |
| --- | --- | --- | --- |
| SCIP compiler-accurate index | `indexer.scip_index_to_facts` | Prometheus (Tree-sitter is syntactic-only); cAST (EMNLP Findings 2025) | SUPPORTED choice |
| Symbol-boundary chunking | `indexer` (SCIP symbols → nodes) | **cAST** (EMNLP Findings 2025): AST chunking +4.3 Recall@5 | SUPPORTED |
| Heterogeneous code graph, multi-hop | `graphstore`, `ranking.personalized_pagerank` | **LocAgent** (ACL 2025), RepoGraph (ICLR 2025) | SUPPORTED |
| Retrieve-and-rerank | `ranking.HybridRetriever` | **SweRank** (2025), RANGER (2025), Qwen3-Reranker | SUPPORTED |
| Hard-negative intrusion metric | `eval_retrieval.hard_negative_intrusion` | **COREB** (2026): plausible-wrong above true, invisible to recall@k | SUPPORTED |
| Performance-per-dollar reporting | `eval_retrieval.estimate_cost_usd` | **SweRank**: retrieve-rerank ≪ agentic localization (~$0.66/ex) | SUPPORTED |
| Lost-in-the-middle ordering | `context._lost_in_the_middle` | **Lost-in-the-Middle** (TACL 2024), Context Rot (Chroma 2025) | SUPPORTED |
| Token-growth / context-rot instrumentation | `context.token_growth`, `ContextLedger.rot_risk` | Context Rot (2025, industry); Lost-in-the-Middle | SUPPORTED (industry) |
| Cross-service contract layer | `indexer.ingest_contracts`, `context.build_contract_pack` | DI-Bench (ACL Findings 2025), MicroRemed (2025) | PARTIAL / NOVEL |
| Contract-integrity verifier | `eval_tasks.contract_integrity` | DI-Bench + MicroRemed (dependencies as testable structure) | SUPPORTED |
| Fault-propagation candidate generator | `runtime.fault_propagation` | **SWE-Debate** (2025): fault propagation over dep graph | SUPPORTED |
| Trace-fusion (runtime_edges) | `indexer.ingest_traces`, `runtime.hot_paths` | T2L-Agent (2025/26), ThinkFL (TOSEM 2026) — *separately* | **NOVEL / GAP** |
| On/off MCP graph ablation | `eval_runner.ablation` | Help or Hurdle? (2025), MCP-descriptions (2026) | SUPPORTED design |
| Deterministic verifiers (grill, tests, blast-radius) | `eval_tasks` | **Agent-RLVR** (2025), The SWE-Bench Illusion (2025) | SUPPORTED |
| Blast-radius precision verifier | `eval_tasks.blast_radius_precision` | The SWE-Bench Illusion (2025): pass-rate is a weak oracle | SUPPORTED |
| Crisp, few, agent-agnostic MCP tools | `server.py` | MCP Tool Descriptions Are Smelly! (2026); Help or Hurdle? (2025) | SUPPORTED |

## The three differentiators

1. **SCIP-based precise indexing — SUPPORTED.** Current graph papers are largely
   intra-repo and Tree-sitter-based (syntactic). SCIP is compiler-accurate and
   cross-repo; cAST shows structure-aware boundaries help. Sound, well-motivated.

2. **Cross-service contract layer — PARTIAL / NOVEL.** DI-Bench and MicroRemed
   validate dependencies-as-testable-structure and cross-service interaction, but
   modeling protos/OpenAPI/Kafka as graph **nodes** with async producer→topic→consumer
   **edges spanning repos** is under-explored — most repo graphs stop at intra-repo
   call/import edges.

3. **Runtime-trace fusion — NOVEL / RESEARCH GAP (as of June 2026).** The literature
   splits cleanly: telemetry-side RCA (ThinkFL, Eadro) works on trace-derived service
   graphs with no source-level view; static code-graph agents (RepoGraph, LocAgent,
   CGM) have no production telemetry. T2L-Agent bridges crash traces + AST but is
   single-project. **Nothing fuses OpenTelemetry production spans with a
   compiler-accurate cross-repo static code graph for a general coding agent.** That
   intersection is where `runtime.hot_paths`, `runtime.fault_propagation`, and the
   `trace_hot` rerank feature live. This is the clearest publishable contribution.

## What this round added (each research-grounded)

| Added | Grounded in | Try it |
| --- | --- | --- |
| `runtime.hot_paths` — runtime_edges overlay | T2L-Agent, ThinkFL | demo §; MCP `hot_paths` |
| `runtime.fault_propagation` — ranked root-cause candidates | SWE-Debate (2025) | MCP `fault_propagation` |
| `eval_tasks.contract_integrity` — cross-service verifier | DI-Bench, MicroRemed | `cartograph contract-check` |
| `eval_tasks.blast_radius_precision` — weak-oracle-resistant verifier | The SWE-Bench Illusion | used in `ablate` |
| `eval_retrieval.hard_negative_intrusion` — COREB metric | COREB (2026) | `cartograph retrieval-eval` |
| `eval_retrieval.estimate_cost_usd` — perf-per-dollar | SweRank (2025) | ablation `$/1k-q` column |
| `context._lost_in_the_middle` ordering | Lost-in-the-Middle (TACL 2024) | `build_smart_pack(order=...)` |
| `context.token_growth` / `rot_risk` | Context Rot (2025) | `ContextLedger` |

## Honest caveats

- This prototype demonstrates the **mechanisms** on a 29-task fixture benchmark;
  numbers illustrate behaviour, not a SWE-bench result. The offline dense channel is
  a hashing embedder (the `Embedder` swap is where a real code-embedding model goes).
- **Hard-negative intrusion rises** as the reranker lifts recall (more gold +
  plausible neighbours in top-k → more inversions). That is the metric doing its job:
  it exposes an axis recall@k hides (COREB's point), and it is a knob the reranker
  training could penalise. We report it un-massaged.
- Several cited works are preprints / under review (Prometheus → ICLR 2026; SweRank,
  COREB). Peer-reviewed anchors: LocAgent (ACL 2025), CGM (NeurIPS 2025), cAST (EMNLP
  Findings 2025), DI-Bench (ACL Findings 2025), SWE-agent (NeurIPS 2024), ThinkFL
  (TOSEM 2026), Agent-RLVR figures (2025, preprint).
- Context Rot / Anthropic context-engineering percentages are vendor-reported.
- The trace-fusion novelty claim is a targeted-search negative result — strong, but a
  very recent preprint could narrow the gap; re-check before any external publication.
