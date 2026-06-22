# moo-gbt — house style

Follow this repository's established conventions over generic defaults. Prefer existing patterns and helpers; match the surrounding code.

## Conventions (learned from this codebase)

- Put new multiobjective_gbt code in `src/multiobjective_gbt/`, alongside the existing files.
- Prefix related Init-family symbols with `Init` consistently.
- To add a MetaEstimatorMixin, implement the `MetaEstimatorMixin` interface; mirror the closest existing one.
- Prefix related Get-family symbols with `Get` consistently.
- To add a BaseGradientBoosting, implement the `BaseGradientBoosting` interface; mirror the closest existing one.
