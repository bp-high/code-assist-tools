"""Almanac — dependency deprecation & breaking-change tracker for coding agents.

Coding agents don't know that a project's loose `xgboost>=1.5` will break on `feval`
at 2.0, or that `np.float` was removed in numpy 1.24. Almanac does: it parses the
project's dependency manifests, cross-references a deprecation knowledge base built
from library changelogs, scans the code for affected API usage *version-aware*, and
nudges the agent (a migration plan / CLAUDE.md, or a Claude Code fix run) to keep the
project upgradable.

Standalone and pure-stdlib; the changelog ingest (network) and the auto-fix (Claude
Code) are opt-in seams. Pairs with Cartograph (use its graph for precise call sites)
and Palate (emit the migration nudge as house-style rules)."""

__version__ = "0.1.0"
