# Almanac — dependency deprecation & breaking-change tracker

A coding agent will happily write `xgb.cv(..., feval=score)` or `np.float` — it has no
idea your loose `xgboost` / `numpy>=1.20` will break that on the next upgrade. Almanac
does. It reads the project's dependency manifests, cross-references a deprecation
knowledge base built from library changelogs, scans the code **version-aware**, and
nudges the agent (a `CLAUDE.md`, or a Claude Code fix run) to keep the project
upgradable.

It completes the trio: **Cartograph** is the map (structure), **Palate** is the house
style (conventions), **Almanac** is the *version awareness* (what's changing in your
deps and what breaks). Standalone and pure-stdlib; the changelog ingest (network) and
auto-fix (Claude Code) are opt-in seams.

## Run it

```bash
python -m almanac.demo                      # zero installs (sample project)
almanac scan   --repo .                      # version-aware deprecation report
almanac nudge  --repo . --out CLAUDE.md       # migration guidance the agent reads
almanac fix    --repo . --apply               # codemod simple renames (deterministic)
almanac fix    --repo . --claude              # drive Claude Code for the rest (credits)
almanac ingest --package numpy --source <CHANGELOG-url> [--llm]   # grow the DB
```

## How it works

1. **Manifests** (`manifests.py`) — parse requirements.txt / pyproject / package.json /
   go.mod into `(name, version-window)` and flag **loose** constraints (open upper bound
   = a resolver can pull a future major = where removals silently break).
2. **Knowledge base** (`knowledge.py`, `data/deprecations.json`) — rules from real
   changelogs: `{package, old→new, deprecated_in, removed_in, pattern}`. Grow it with
   `almanac ingest` (the gitingest-style step: fetch a changelog, extract rules).
3. **Version-aware scan** (`scan.py`) — match rule patterns in the code and classify
   against the declared versions:
   - `removed` — the pinned version already removed it (broken now),
   - `breaks_on_upgrade` — the loose constraint can reach the removal version,
   - `deprecated` / `private-API` — used but currently pinned safe.
4. **Nudge & fix** (`plan.py`, `fix.py`) — a `CLAUDE.md` migration guide the agent reads,
   deterministic codemods for simple renames, and a Claude Code seam for the rest (the
   "compose correction → corrected pair" step).

## What it catches — the sample project

```
[LOOSE ] numpy >=1.20 · pandas >=1.3 · xgboost (unpinned) · [PINNED] scikit-learn ==0.23.2

🔴 train.py:12  [breaks on upgrade]  np.float …   removed in numpy 1.24; numpy >=1.20 can reach it
🔴 train.py:15  [breaks on upgrade]  .iteritems()  removed in pandas 2.0; pandas >=1.3 can reach it
🟡 train.py:21  [deprecated]         feval=        deprecated since xgboost 1.6 → custom_metric
```

…and `almanac fix --apply` rewrites the simple renames (`feval=` → `custom_metric=`,
`.iteritems()` → `.items()`) as a reviewable diff.

## On the 4 real Swiggy repos

`almanac nudge` was run on each (see `../playbooks/<repo>/migration.md`):

| repo | ecosystem | result |
| --- | --- | --- |
| **Moo-GBT** | Python (sklearn 0.23 fork) | **8 findings** — imports private sklearn internals (`sklearn.utils.stats`, `sklearn.tree._tree`, `_print_elapsed_time`), pinned to 2020 versions but exactly what breaks on upgrade |
| swipeable-tabs | TypeScript/React 16 | clean (the React-18 rules don't apply; deps caret-bounded) |
| grill | Go | clean (76 deps, all pinned; the seed DB covers Python/JS — Go needs `ingest`) |
| ddb-protector | Go | clean (pinned) |

The Moo-GBT `migration.md` is the real artifact — grouped by issue with every site and a
dependency-health table:

```
## Dependencies
3 declared · 0 loose (open upper bound) · 1 with tracked issues
| scikit-learn | ==0.23.2 | PINNED | 8 |

## 🟡 Migrate before bumping the dependency
### private scikit-learn internals (sklearn.utils.stats, sklearn.tree._tree, _-prefixed)
private/internal scikit-learn API — moves between releases; ==0.23.2 works today but breaks on upgrade.
**Fix:** depend only on public scikit-learn API … vendor the helper or pin sklearn
**Sites (8):** _base.py:20, _gb.py:36, _gb.py:37, _gb.py:38, _gb.py:54, _gb.py:66, _gb_losses.py:13, _gb_losses.py:14
```

The clean repos get a one-line health summary, not a wall of pinned transitive deps —
honest, and it surfaces *loose* constraints (the real upgrade risk) when present.

## Jev (System One) seam

`almanac --jev scan|nudge|fix|ingest` (needs `TYPESAFE_API_KEY`; see
[`../jev/README.md`](../jev/README.md)). Questions and thresholds:
[`almanac/judgments.py`](almanac/judgments.py).

- **Receiver confirmation** — the low-confidence patterns (`.append(`, `.iteritems(`) that
  needed Cartograph's receiver types are judged from the line plus two lines of context:
  *does `code` call `symbol` from `package`, or an unrelated method with the same name?*
  ≥0.7 → promoted to medium confidence with its real severity (so it reaches the nudge),
  <0.2 → dropped (a `list.append`), in between → left low for a human.
- **Changelog classification before Claude** — `ingest --llm --jev`: each regex-matched
  line gets a Choice (removal / deprecation / param_rename / not_api_change); confident
  non-API lines are dropped, so Claude only writes patterns for real changes.
- **Codemod safety gate** — `fix --apply --jev`: each proposed regex rewrite is judged
  *does this exact replacement preserve behaviour on this line?*; edits below 0.6 are
  held back (listed for `--claude` or manual migration) instead of written.

## Honest scope

- The seed DB is small and curated (numpy, pandas, scikit-learn, xgboost, react); the
  point is the mechanism + `ingest`, not exhaustive coverage.
- Some patterns are inherently fuzzy (`.append(` matches `list.append`). Almanac marks
  them **low-confidence** and hides them by default (`--low` to show). This is where
  **Cartograph's graph helps** — it knows the receiver's type, so `.append(` on a
  DataFrame can be told from a list. Pairing the two makes the fuzzy rules precise.
- `ingest` extracts changelog rules heuristically; `--llm` (Claude Code) structures the
  messy lines into clean rules. Auto-`fix --claude` applies the migrations a regex can't.
