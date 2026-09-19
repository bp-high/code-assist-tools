# jev — the System One seam

[Jev](https://typesafe.ai) is TypeSafe AI's *System One* model: it evaluates a `state`
against typed questions and returns calibrated decisions in one forward pass — never
free text. Three primitives:

| Primitive | Asks | Returns |
| --- | --- | --- |
| **Noul** | is this true? | `noul` ∈ [0, 1], the probability of yes |
| **Choice** | which of these options? | `choice` + a probability per option + `confidence` |
| **Score** | where on these ordered levels? | `score` (probability-weighted position) + `confidence` |

That is exactly the shape of the decision points inside a coding-agent toolchain that
were regexes, rank positions, or a full Claude call: *route this query, rerank these
candidates, is this hit real, is this rule noise, is this commit a chore, is this
command destructive.* Jev answers in 70–500 ms for ~$0.04 per million input tokens,
so it can sit at every one of them. It cannot generate a name, a regex or prose — those
seams stay with Claude Code. **Jev decides, Claude writes.**

## Setup

```bash
pip install -e ./jev                       # or just have ../jev on sys.path (the tools find it)
cp .env.example .env                       # paste your key from https://console.typesafe.ai/
set -a; source .env; set +a                # exports TYPESAFE_API_KEY
jev ping                                   # key ok? lists models
jev ask --state "who calls FlushDB" --noul "Is this a call-graph question?"
jev route "implement a Tile38 cleaner mirroring FlushDB"     # -> {"model": "sonnet", ...}
```

No SDK dependency: `jev/client.py` is a stdlib client for `POST /v1/systemone` with
backoff on 429/529 and a usage ledger (`jev.usage.cost_usd`). `Jev.from_env()` returns
`None` when `TYPESAFE_API_KEY` is unset, and every seam below takes `jev=None` and
keeps its deterministic path — so the offline tests stay green and free. `FakeJev`
scripts answers for tests.

## Where it is wired in

Each tool keeps **all its questions and thresholds in one file**, `<tool>/judgments.py`,
so a reviewer can read what is asked and where the cut-offs are without spelunking.

| Tool | Seam | Was | Now (with `--jev` / key set) |
| --- | --- | --- | --- |
| **Cartograph** | `route` (MCP tool, `router.py`) | 8 regexes; anything else → "use a model" | regex first; on a miss one request: Choice over 11 graph tools + Noul *structural?* + Choice task shape. Entities are **selected** from `code_search` candidates in a second request (never generated); unsure → model route, with tier + budget from the shape |
| | `search` / reranker (`ranking.py`) | linear rerank over 7 structural features | + a `judge` feature: one Noul per candidate ("must a developer read/change this for `query`?"), 20 per request. Weight 0 offline; `retrieval-eval --jev` adds a `+jev` row, `train-reranker --jev` learns the weight from graph-gold labels (judgments cached per query) |
| | `smart_context` (`context.py`) | rank position decides full body vs card | per hit: Choice **full_body / card / skip** → budget buys what the task needs; `mark_used_by_answer` fills the ledger's used-flags so `utilization()` is measured |
| | `ablate` (`eval_runner.py`) | one `--model` for every task | `--jev`: model tier routed per task prompt |
| **Palate** | `mine --llm` (`reflect.py`) | one Claude call per convention, Claude told to reply `SKIP` for noise | Noul *is this noise?* per convention first (one request); only keepers get a Claude call. `mine --jev` prunes even without Claude |
| | `optimize` (`optimize.py`) | coverage = tag overlap, so an LLM/hand rule with a wrong tag claims coverage | `CoverageEvaluator(judge=SemanticCoverage)`: LLM/hand rules are judged from their **text** (Noul per needed convention, cached); mined rules still trust tags |
| | `AgentEvaluator` (`agent_eval.py`) | pass-rate − token penalty | + model tier per task; after each run the diff is judged per rule (followed / violated / n.a.) → `extra["dead_rules"]` |
| | `author --deep` (`deep.py`) | every section (or a hand list) goes to Claude | Score per section "how much would the code help"; top `--max-sections` go to Claude |
| **Almanac** | `scan` / `nudge` (`scan.py`) | fuzzy patterns (`.append(`) stuck at low confidence, hidden from the nudge | Noul per fuzzy hit over the line + 2 lines of context: ≥0.7 promoted (severity restored), <0.2 dropped, else left for a human |
| | `ingest --llm` (`changelog.py`) | Claude structures every regex-matched line | Choice **removal / deprecation / param_rename / not_api_change** per line drops the noise; Claude writes patterns only for survivors |
| | `fix --apply` (`fix.py`) | a regex rewrite is applied wherever it matches | Noul *does this exact rewrite preserve behaviour on this line?*; unsafe edits are held back for `--claude` |
| **Crucible** | `mine` / `build` (`tasks.py`) | any commit with code + tests ≤10 files is a task ("wip", "bump version" become prompts) | Choice kind (chore/revert dropped), Noul *is the subject a usable prompt?*, Score difficulty → cleaner tasks, `kind`/`difficulty` in `tasks.jsonl` |
| | reward (`reward.py`, `env.py`) | failing patch: 0.1 + 0.4·file-overlap | 0.1 + 0.2·overlap + 0.2·**progress** (Score of the patch vs the gold patch); tests still dominate |
| | `run --claude` (`runner.py`) | fixed model | model tier per task; progress in each row |
| **Every runner** | `claude -p --dangerously-skip-permissions` | no guard | `jev guard` as a Claude Code **PreToolUse** hook: Noul *destructive?* / *leaks secrets?* per Bash command, blocks ≥0.7 / ≥0.8 (`hooks/claude-settings.example.json`) |

## Patterns used (from the TypeSafe skill)

- **Fan-out.** Every independent question about one state goes in one request
  (`rel_0..rel_19`, `tier_i`, `noise_i`, …); batches of 20–30 keep the state small
  because Jev's accuracy drops with irrelevant bulk.
- **Select, don't generate.** Entities, kinds and tiers are Choices over options the
  code already found; a `none` option is always offered so an omission is reported, not
  guessed.
- **Confidence-gated routing.** A low-confidence Choice never acts: the router falls
  back to the rules, triage keeps the task, the guard allows the command (fail-open,
  `JEV_GUARD_FAIL_CLOSED=1` to invert).
- **Thresholds are constants**, per tool, in `judgments.py`. They are starting points:
  validate on your repos with the graph-gold evals (`cartograph retrieval-eval --jev`)
  and Almanac's sample project before trusting them.
- **Claude Code hook.** Install the TypeSafe agent skill for prompt-time help:
  `claude plugin marketplace add typesafe-ai/skills && claude plugin install typesafe@typesafe-ai`.

## Cost and limits

Input-only pricing ($0.042/Mtok, output free); ~250k tokens/s and 1,200 req/min rate
limits; 64k tokens per request (32k for state + the longest question). A full
`retrieval-eval --jev` on the fixture is a few cents. `jev.usage.as_dict()` is printed
by every CLI that spends.

## Tests

```bash
cd jev && python -m pytest -q            # client, retries, FakeJev, route_model, guard
```

Each tool's `tests/test_jev_seams.py` exercises its seams with `FakeJev` — no key, no
network.
