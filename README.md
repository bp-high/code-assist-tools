# code-assist-tools

Four tools for making off-the-shelf AI coding agents (**Claude Code**, **opencode**)
work better on a real codebase — the *system around the model*, not the prompt.

- **[Cartograph](cartograph-mcp/)** — a service-level **code knowledge graph + MCP
  server**. The *map*: who calls what, which services expose which APIs, where data
  flows, what's hot in production. Built on SCIP (compiler-accurate, cross-repo),
  exposed to the agent over MCP, with hybrid retrieval and a graph-as-ground-truth eval
  harness.
- **[Palate](palate/)** — a per-codebase **agent-config optimizer**. The *house style*:
  it mines a codebase's conventions from a graph and generates/optimizes the agent's
  playbook (`CLAUDE.md`) with a GEPA-style coverage-vs-token loop.
- **[Almanac](almanac/)** — a **dependency deprecation & breaking-change tracker**. The
  *version awareness*: it parses the project's manifests, cross-references a deprecation
  DB built from library changelogs, and scans the code version-aware — so the agent
  knows that a loose `numpy>=1.20` will break `np.float` on upgrade, and migrates it.
- **[Crucible](crucible/)** — a **repo→RL/SFT environment generator** (Repo2RL-style). The
  *training data*: it mines a repo's commit history into verifiable tasks (parent = env
  start, message = prompt, diff = gold patch, changed tests = reward) and exposes a
  gymnasium-like `reset()/step(patch)` env — so you can train/evaluate agents on your own
  repos and commits.

**Map · house style · version awareness · training data.** Together the agent gets
structural recall (graph tools over MCP), the repo's conventions (a tuned `CLAUDE.md`), a
heads-up before a dependency bump breaks it, and a way to be trained/evaluated on the
repo's own history. All four are standalone, pure-stdlib, deterministic-core + LLM-seam,
and tested.

## Demo — playbooks for real Swiggy repos

```bash
python demo.py            # builds playbooks/<repo>/ for 4 Swiggy OSS repos (free)
python demo.py --deep     # also authors deep.md via Claude Code (spends credits)
python demo.py --only grill moo-gbt
```

Indexes **Swiggy/grill** (Go), **ddb-ondemand-protector** (Go), **swipeable-tabs**
(TypeScript) and **Moo-GBT** (Python) — one Cartograph graph each — then writes four
Palate artifacts per repo into [`playbooks/`](playbooks/). It reuses an existing graph
(`cartograph-mcp/<repo>.real.json`) when present, else clones + indexes from scratch
(needs `scip-go` / `scip-typescript` / `scip-python` on PATH; a missing one just skips
that repo). See [`playbooks/README.md`](playbooks/README.md) for the four artifacts
(`CLAUDE.md`, `doc.md`, `playbook.md`, `deep.md`).

## Using them with Claude Code / opencode

### Cartograph — graph tools over MCP
Build a graph, then wire the MCP server so the agent gets graph tools:

```bash
cd cartograph-mcp && pip install -e .
cartograph build --facts fixtures/*.facts.json --out graph.json   # or: cartograph index --scip index.scip --repo <name>
# Claude Code: copy configs/mcp.json -> .mcp.json in the repo
# opencode:    merge configs/opencode.json into opencode.json
cartograph serve --graph graph.json
```

The agent now has ~15 tools — `search` (hybrid), `who_calls`, `blast_radius`,
`smart_context`, `contract_pack`, `fault_propagation`, `hot_paths`, … Ask *"what breaks
if I change the payment service?"* or *"find code shaped like FlushDB"* and it calls the
graph instead of guessing. `route` answers pure-structural questions with no model call.

### Palate — house style as a context file
Generate a playbook from the repo's graph and put it where the agent reads it:

```bash
cd palate
palate author   --graph ../cartograph-mcp/<repo>.real.json --name <repo> --out CLAUDE.md
palate author   --graph ... --deep --repo <checkout> --out CLAUDE.md   # detailed, code-grounded (credits)
```

- **Claude Code** reads `CLAUDE.md` from the repo root automatically.
- **opencode** reads `AGENTS.md` / its rules — save the playbook there.

Three depths: `mine` (flat conventions) → `author` (sectioned architecture doc) →
`author --deep` (Claude Code reads the code and writes prose + real snippets).

### Almanac — keep the agent from breaking on a dependency bump
Scan the project, then hand the agent a migration nudge (or let it apply the fix):

```bash
cd almanac
almanac scan  --repo <checkout>                     # version-aware deprecation report
almanac nudge --repo <checkout> --out CLAUDE.almanac.md   # guidance the agent reads
almanac fix   --repo <checkout> --apply             # codemod simple renames (deterministic)
almanac fix   --repo <checkout> --claude            # drive Claude Code for the rest (credits)
```

The nudge is a `CLAUDE.md` fragment — append it to the repo's `CLAUDE.md` (Claude Code)
or `AGENTS.md` (opencode) so every edit stays upgrade-safe. Fuzzy patterns (`.append(`)
are where **Cartograph's graph** pays off again: it knows the receiver type, so a
DataFrame append is told from a list append.

### Crucible — train/evaluate the agent on the repo's own history
Mine commits into verifiable tasks, then export or roll out:

```bash
cd crucible
git clone <url> repo               # full clone — the history is the dataset
crucible mine  --repo repo          # commits -> task-worthy count
crucible build --repo repo --out tasks.jsonl   # SWE-bench-style tasks (+ real patch/test_patch)
crucible run   --repo repo --claude  # roll out Claude Code on the env, score pass@1 (credits)
```

Each task's reward is the project's **own tests** (Agent-RLVR-style), with a localization
signal that sharpens with Cartograph's blast radius. `tasks.jsonl` feeds TRL/Repo2RL
trainers; `crucible run` evaluates an agent (pass@1, mean reward).

## What's been validated on real Swiggy code

- **Cartograph** indexed grill / ddb / swipeable-tabs / moo-gbt via
  `scip-{go,typescript,python}` (one pipeline, three languages). On the graph-derived
  retrieval benchmark, **graph + rerank lifts recall@5 +27–59% over lexical-only** on
  the real Go repos (see `cartograph-mcp/docs/ARCHITECTURE.md`).
- **Palate** generated `CLAUDE.md` / `doc.md` / `playbook.md` / `deep.md` for all four
  ([`playbooks/`](playbooks/)). The deep docs are code-grounded — grill's identifies the
  SLT/testcontainers architecture with a real snippet; moo-gbt's identifies the
  scikit-learn fork and the multi-objective `y`-contract.
- **Almanac** scanned Moo-GBT (a scikit-learn 0.23 fork) and flagged 8 imports of
  private sklearn internals (`sklearn.utils.stats`, `sklearn.tree._tree`) — pinned to
  2020 versions where they exist, exactly what breaks on a sklearn upgrade.
- **Crucible** mined grill's history (115 commits) into **34 verifiable RL tasks** with
  real `patch`/`test_patch`, and resets a live git-worktree env per task (reward = grill's
  own `go test`).

## Layout

```
code-assist-tools/
├── cartograph-mcp/   the code graph + MCP server + eval harness   (README, docs/)
├── palate/           the per-codebase playbook optimizer          (README)
├── almanac/          the dependency deprecation tracker           (README)
├── crucible/         the repo→RL/SFT environment generator        (README)
├── playbooks/        generated playbooks for 4 Swiggy repos       (README)
└── demo.py           builds playbooks/ (+ --migrate nudges, --tasks RL data)
```

## Docs
- [cartograph-mcp/README.md](cartograph-mcp/README.md) · [docs/ARCHITECTURE.md](cartograph-mcp/docs/ARCHITECTURE.md) · [docs/RESEARCH.md](cartograph-mcp/docs/RESEARCH.md)
- [palate/README.md](palate/README.md) · [almanac/README.md](almanac/README.md) · [crucible/README.md](crucible/README.md) · [playbooks/README.md](playbooks/README.md)
