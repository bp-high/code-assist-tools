# moo-gbt — house style

Follow this repository's established conventions over generic defaults. Prefer existing patterns and helpers; match the surrounding code.

## Conventions (learned from this codebase)

- Put new multiobjective_gbt code in `src/multiobjective_gbt/`, alongside the existing files.
- Prefix related Init-family symbols with `Init` consistently.
- Prefix related Get-family symbols with `Get` consistently.
- Prefix related Update-family symbols with `Update` consistently.
- Prefix related Raw-family symbols with `Raw` consistently.
- To add a RegressionLossFunction, implement the `RegressionLossFunction` interface; mirror the closest existing one.
- To add a ClassificationLossFunction, implement the `ClassificationLossFunction` interface; mirror the closest existing one.
- To add a MetaEstimatorMixin, implement the `MetaEstimatorMixin` interface; mirror the closest existing one.
- To add a BaseGradientBoosting, implement the `BaseGradientBoosting` interface; mirror the closest existing one.
- To add a LossFunction, implement the `LossFunction` interface; mirror the closest existing one.
