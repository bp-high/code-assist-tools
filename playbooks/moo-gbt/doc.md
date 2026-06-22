# moo-gbt — house style & architecture

`moo-gbt` spans 630 symbols across 1 source areas. Its core extension points are the `RegressionLossFunction`, `ClassificationLossFunction`, `MetaEstimatorMixin`, `BaseGradientBoosting`, `LossFunction` interfaces. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

| Area | Path | Example symbols |
| --- | --- | --- |
| multiobjective_gbt | `src/multiobjective_gbt/` | BaseEnsemble, BaseGradientBoosting, BinomialDeviance, ClassificationLossFunction |

## Extension points (implement these to extend)

- **`RegressionLossFunction`** — implemented by `HuberLossFunction` (src/multiobjective_gbt/_gb_losses.py), `LeastAbsoluteError` (src/multiobjective_gbt/_gb_losses.py), `LeastSquaresError` (src/multiobjective_gbt/_gb_losses.py), `QuantileLossFunction` (src/multiobjective_gbt/_gb_losses.py). To add one, implement `RegressionLossFunction` mirroring `src/multiobjective_gbt/_gb_losses.py`.
- **`ClassificationLossFunction`** — implemented by `BinomialDeviance` (src/multiobjective_gbt/_gb_losses.py), `ExponentialLoss` (src/multiobjective_gbt/_gb_losses.py), `MultinomialDeviance` (src/multiobjective_gbt/_gb_losses.py). To add one, implement `ClassificationLossFunction` mirroring `src/multiobjective_gbt/_gb_losses.py`.
- **`MetaEstimatorMixin`** — implemented by `BaseEnsemble` (src/multiobjective_gbt/_base.py), `_BaseHeterogeneousEnsemble` (src/multiobjective_gbt/_base.py). To add one, implement `MetaEstimatorMixin` mirroring `src/multiobjective_gbt/_base.py`.
- **`BaseGradientBoosting`** — implemented by `MooGBTClassifier` (src/multiobjective_gbt/_gb.py), `MooGBTRegressor` (src/multiobjective_gbt/_gb.py). To add one, implement `BaseGradientBoosting` mirroring `src/multiobjective_gbt/_gb.py`.
- **`LossFunction`** — implemented by `ClassificationLossFunction` (src/multiobjective_gbt/_gb_losses.py), `RegressionLossFunction` (src/multiobjective_gbt/_gb_losses.py). To add one, implement `LossFunction` mirroring `src/multiobjective_gbt/_gb_losses.py`.

## Naming

- Prefix related Init-family symbols with `Init` consistently.
- Prefix related Get-family symbols with `Get` consistently.
- Prefix related Update-family symbols with `Update` consistently.
- Prefix related Raw-family symbols with `Raw` consistently.

## Component notes

- **`src/multiobjective_gbt/`** (202 symbols): BaseEnsemble, BaseGradientBoosting, BinomialDeviance, ClassificationLossFunction, ExponentialLoss, HuberLossFunction, K, LOSS_FUNCTIONS …
