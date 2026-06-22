# Palate — a per-codebase agent-config optimizer

Coding agents repeat the same mistakes on a codebase: wrong conventions, wrong
patterns, bloated context. Palate fixes that **once per repo**: it learns the
codebase's conventions ("taste") from a code-graph, renders them into a playbook
(`CLAUDE.md`), then **optimizes** that playbook with a GEPA-style reflective, Pareto
loop — so every future agent session is cheaper and more on-style.

**Standalone.** Palate operates on a code-graph *snapshot* (`{nodes, edges}` JSON), so
it runs with or without [Cartograph](../cartograph-mcp):

- **without** — point it at any snapshot your indexer emits (or the bundled sample);
- **with** — point it at a Cartograph `graph.json`; the format is identical, and
  Cartograph's graph is a much richer convention source (cross-repo, contracts, traces).

Pure-stdlib and deterministic; the live seam uses **Claude Code** as the LLM.

## Run it

```bash
python -m palate.demo                                   # zero installs (bundled sample)
python -m palate.demo path/to/graph.json                # on a real graph

palate mine     --graph graph.json --out CLAUDE.md      # flat convention list
palate author   --graph graph.json --out CLAUDE.md      # deeper: sectioned doc w/ project map,
                                                         #   extension points, components
palate author   --graph graph.json --deep --repo ./checkout   # deepest: Claude Code reads the
                                                              #   code & writes prose + examples
palate optimize --graph graph.json --out playbook.md    # tune coverage-per-token
```

Three depths: `mine` (flat one-liners), `author` (a structured architecture + house-style
doc — project map, real extension points with file locations and an exemplar to mirror,
per-component notes — all from graph structure, offline), and `author --deep` (Claude Code
reads the exemplar files the graph points it at and writes detailed prose with real code
snippets; spends credits).

## How it works

1. **Convention / "taste" mining** (`conventions.py`) — learns conventions from graph
   *structure*: interfaces with many implementers, naming families (`Test*`, `New*`),
   directory layout (`canned/` holds the stubs), test patterns, service→datastore. Each
   convention records the nodes it covers.
2. **Playbook artifact** (`playbook.py`) — a base preamble + addressable, tagged rules,
   so mutation edits *components*, not a prompt blob. Renders to `CLAUDE.md`.
3. **GEPA-style optimizer** (`optimize.py`) — objective = convention **coverage** minus
   a normalised **token** penalty, scored against graph-derived tasks (the graph is the
   answer key). Add/drop/rewrite mutations + a **Pareto frontier** over (coverage,
   tokens). Finds the *minimal high-coverage* playbook.

## Claude Code as the LLM (grounded in GEPA)

The offline path is deterministic and free. The live seam (`reflect.py`,
`agent_eval.py`) uses Claude Code in **three** GEPA-faithful roles — all opt-in, since
they spend Agent-SDK credits:

- **Summariser** — `palate mine --llm`: Claude Code rewrites each terse mined rule into
  a crisp, imperative one (and replies `SKIP` to drop noise like an accidental `Main…`
  prefix). Fixes the heuristic miner's wording.
- **Reflection engine (the GEPA core)** — `palate optimize --reflect`: GEPA optimizes
  text by *reflecting on eval feedback in natural language*. Palate hands Claude Code
  the current playbook + the conventions the failing tasks needed but it didn't cover,
  and Claude returns targeted rule edits. Those candidates are scored and
  Pareto-selected like any other, so a bad edit simply loses — the loop and the eval
  stay deterministic; only the *mutation operator* is the LLM.
- **Agent under optimization (the real reward)** — `agent_eval.ab_test(...)`: writes the
  playbook to `CLAUDE.md`, runs the real coding task via `claude -p`, verifies with the
  repo's tests. The actual pass-rate/token objective GEPA ultimately targets.

```python
from palate.graph import CodeGraph
from palate.optimize import optimize
from palate.reflect import ClaudeReflector            # live; spends credits

g = CodeGraph.load("graph.json")
convs = __import__("palate.conventions", fromlist=["mine_conventions"]).mine_conventions(g)
pb, report = optimize(g, reflector=ClaudeReflector(conventions=convs))
print(pb.render(), report.reflected, "LLM edits tried")
```

## Result (real `Swiggy/grill` via a Cartograph graph, 643 nodes)

The miner's quality guards (filter generated `*.pb.go`, drop boilerplate interfaces,
strip evidence counts, cap layout/naming, dedupe) take a raw 43-convention / 1120-token
dump down to **19 clean conventions / 405 tokens** — real grill rules only (`canned/`
layout, `Cleaner`/`Stub`/`Assertion` interfaces, `Test*`/`Assert*` naming), no protobuf
noise. The optimizer then confirms all 19 are load-bearing (100% coverage, no deadweight
to trim) and exposes the coverage-vs-token Pareto frontier so you can pick a tighter
budget. On a noisier graph (or before the guards) the optimizer trims deadweight; here
the miner already produces a minimal playbook.

```
raw mine (no guards)   43 conventions   1120 tokens   <- protobuf interfaces, dupes, counts
clean mine (guards)    19 conventions    405 tokens   <- real conventions, crisp wording
```

## Status & honest scope

- Pure-stdlib, deterministic, **10 tests** (`pytest`), zero runtime deps.
- The offline optimizer tunes convention **selection**; rewriting rule **text** is the
  LLM's job — now implemented via Claude Code (`--llm` / `--reflect`), with a
  deterministic operator as the offline fallback.
- The miner is heuristic (graph + name/layout stats) with quality guards (generated-code
  filter, boilerplate-interface drop, count-free wording, layout/naming caps, dedupe). A
  few method/interface pairs (`Assert`/`Assertion`, `Clean`/`Cleaner`) still read as
  redundant — the `--llm` summariser is the final polish (collapse/skip), and a learned
  indexer/embedder would enrich the graph it reads.
- Grounded in **GEPA** (reflective Pareto prompt evolution) and the convention/"taste"
  idea. The distinctive bit: using a **code-graph as both the convention
  source and the eval signal**, so the whole loop is self-supervised — and pairing it
  with Cartograph makes that graph cross-repo, contract- and trace-aware.
