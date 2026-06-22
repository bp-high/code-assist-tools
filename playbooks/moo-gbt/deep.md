# moo-gbt — house style & architecture

`moo-gbt` spans 622 symbols across 1 source areas. Its core extension points are the `RegressionLossFunction`, `ClassificationLossFunction`, `BaseGradientBoosting`, `LossFunction` interfaces. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

This library is a **fork of scikit-learn 0.23.2's gradient boosting** (`sklearn/ensemble/_gb.py` and `_gb_losses.py`), modified to optimize a primary objective subject to upper-bound constraints on one or more sub-objectives, using an Augmented Lagrangian (AL) method. Public API is two estimators re-exported from `__init__.py`:

| Symbol | File | Role |
| --- | --- | --- |
| `MooGBTClassifier`, `MooGBTRegressor` | `_gb.py` | sklearn-compatible estimators; `MooGBTClassifier:959`, `BaseGradientBoosting:` holds `fit`/`_fit_stage`/`predict` |
| `BinomialDeviance` (classifier), `LeastSquaresError` (regressor) | `_gb_losses.py` | where the multi-objective logic actually lives — gradient, leaf line-search, and dual-variable updates |

**The whole MOO mechanism is in the loss layer, not the estimator.** `BaseGradientBoosting` just threads `constraints`/`n_constraints` down to `loss_` (`_check_params` at `_gb.py:354`). Import as `from multiobjective_gbt import MooGBTClassifier` (package lives under `src/`, so install editable: `pip install -e .`).

**Critical `y` contract.** When `constraints` is non-empty, `y` must be a 2-D array / DataFrame: **column 0 is the primary objective, columns 1..n are the sub-objectives in the same order as the `constraints` list** (`_gb.py:197`, `_gb_losses.py:152-157`). With `constraints=[]` the estimators behave exactly like stock sklearn GBT and take a 1-D `y`. Each constraint is a dict `{"mu":…, "b":…}` where `b` is the upper bound on that sub-objective's loss and `mu` is the AL penalty weight.

**How AL works (read these two methods together):** `negative_gradient` blends each unsatisfied constraint into the residual via its dual variable `alpha`, and after every boosting iteration `update_terminal_regions` recomputes losses and updates each `alpha` in place on the constraint dict:

```python
# _gb_losses.py:165 — dual-variable (alpha) update, once per boosting iteration
if sub_loss_i < b_i:
    alpha_i = 0                                  # constraint satisfied → drop the term
else:
    alpha_i = mu_i * (sub_loss_i - b_i) + alpha_i
self.constraints[i-1]['alpha'] = alpha_i         # mutated in place, read back in negative_gradient
```
```python
# _gb_losses.py:721 — BinomialDeviance gradient with AL terms folded in
residual = y_0 - expit(raw_predictions.ravel())
for i, constraint in enumerate(self.constraints, 1):
    residual += constraint['alpha'] * (Y[:, i] - expit(raw_predictions.ravel()))
```

**Diagnostics:** `model.loss_.get_losses()` and `model.loss_.get_alphas()` return DataFrames indexed by `n_estimators`, with columns `primary_objective` / `sub_objective_{i}` — this is the supported way to inspect the learning trajectory (see README "Looking at MooGBT … losses").

**Gotchas:**
- `MooGBTClassifier.__init__` uses a **mutable default `constraints=[]`** (`_gb.py:1277`); the loss also mutates each constraint dict (adds an `alpha` key). Don't reuse a `constraints` list across two `fit` calls without copying.
- Deps are hard-pinned to old versions (`numpy==1.19.2`, `pandas==1.1.3`, `scikit-learn==0.23.2`). The fork calls sklearn internals that newer releases removed/renamed (`from sklearn… import expit, column_or_1d, TREE_LEAF`, and `min_impurity_split` in the `DecisionTreeRegressor` ctor at `_gb.py:216`). **Do not bump scikit-learn** without porting those call sites — it will break.
- No test suite; the two notebooks in `examples/` (`Constrained_classifer_example.ipynb`, `Constrained_regressor_example.ipynb`) are the de facto regression checks. Multiclass paths (`MultinomialDeviance`, etc.) are inherited from sklearn but **not** wired for constraints — only binary classification and least-squares regression support sub-objectives.

## Extension points (implement these to extend)

This repo is a **fork of scikit-learn's `GradientBoosting`** that adds multi-objective optimization via an augmented-Lagrangian scheme. Every extension point below exists to serve that one feature, so understand it before subclassing anything.

**The real extension surface is the loss hierarchy in `src/multiobjective_gbt/_gb_losses.py`, not the estimators.** `MooGBTClassifier` / `MooGBTRegressor` (in `_gb.py`) are thin wrappers; they delegate all the multi-objective math to a concrete `LossFunction`. You add a loss, not a new estimator. The class tree is:

```
LossFunction (ABC)
├── RegressionLossFunction      → LeastSquaresError, LeastAbsoluteError, HuberLossFunction, QuantileLossFunction
└── ClassificationLossFunction  → BinomialDeviance, MultinomialDeviance, ExponentialLoss
```

**What "multi-objective" actually means for a loss.** When constraints are passed, `y` is a 2-D array: column 0 is the primary objective, columns 1..n are sub-objectives. Three methods must branch on `self.n_constraints` and fold in the dual variable `alpha_i` per constraint. The pattern, from `LeastSquaresError.negative_gradient`:

```python
if self.n_constraints:
    y_0 = Y[:, 0]
    residual = y_0 - raw_predictions.ravel()
    for i, constraint in enumerate(self.constraints, 1):
        y_i = Y[:, i]
        alpha_i = constraint['alpha']
        residual += alpha_i * (y_i - raw_predictions.ravel())
    return residual
else:
    return Y - raw_predictions.ravel()
```

The dual update lives in the **base** `LossFunction.update_terminal_regions` (it's shared, you do *not* override it): after each stage it recomputes each `sub_loss_i` and bumps `alpha_i` whenever the sub-objective exceeds its budget `b` — `alpha_i = mu_i*(sub_loss_i - b_i) + alpha_i`, else 0. So a constraint dict has keys `b`, `mu`, and `alpha` (the estimator seeds `alpha=0` in `BaseGradientBoosting.__init__`).

**To add a regression loss, implement these abstract methods** mirroring `LeastSquaresError`: `__call__` (the scalar loss), `negative_gradient` (with the constrained branch above), `_update_terminal_region` (per-leaf line search, also constrained), `_get_loss_function_value` (used by the dual update — note this is required and is the one easy to forget), and `init_estimator`. Classification additionally needs `_raw_prediction_to_proba`, `_raw_prediction_to_decision`, and `get_init_raw_predictions`.

**Then wire it up in two more places or it won't be selectable:**
1. Add it to the `LOSS_FUNCTIONS` dict at the bottom of `_gb_losses.py` (e.g. `'ls': LeastSquaresError`).
2. Add the string to `_SUPPORTED_LOSS` on the estimator (`MooGBTClassifier._SUPPORTED_LOSS = ('deviance', 'exponential')`); `BaseGradientBoosting._check_params` validates against both.

**Constructor-signature gotcha — this is the trap.** `_check_params` (`_gb.py:375-380`) instantiates losses with *three different signatures*:

```python
if is_classifier(self):
    self.loss_ = loss_class(self.n_classes_, self.constraints, self.n_constraints)
elif self.loss in ("huber", "quantile"):
    self.loss_ = loss_class(self.alpha)          # NO constraints passed
else:
    self.loss_ = loss_class(self.constraints, self.n_constraints)
```

Consequently `HuberLossFunction`, `QuantileLossFunction`, `MultinomialDeviance`, and `ExponentialLoss` call `super().__init__()` *without* `constraints`/`n_constraints` and are **not multi-objective-capable** — only `ls`, `lad`, and binary `deviance` (`BinomialDeviance`) currently support constraints. A new regression loss meant to support constraints must take `(constraints, n_constraints)` and pass them up (`super().__init__(constraints=..., n_constraints=...)`); a new classification loss must take `(n_classes, constraints, n_constraints)` like `BinomialDeviance`. If your loss only needs single-objective behavior, route it through the `huber`/`quantile` branch instead, or it will receive the wrong arguments.

**Don't override `fit`, `_fit_stage`, or `update_terminal_regions`** — they are generic over `loss.K` (trees per stage) and `loss.is_multi_class`, and they already drive the dual-variable bookkeeping. Set `is_multi_class = True` (class attribute) only if you fit one tree per class. Inspect results post-fit via `get_loss_function_values()` / `get_alpha_values()` on the estimator, which surface `loss_.losses` / `loss_.alphas`.

## Naming

Here's the rewritten section:

```markdown
These prefixes are a method-naming *contract*, not a style preference. The loss
classes in `src/multiobjective_gbt/_gb_losses.py` form a polymorphic hierarchy
(`LossFunction` → `RegressionLossFunction`/`ClassificationLossFunction` → the
concrete `LeastSquaresError`, `MultinomialDeviance`, etc.), and `_gb.py` calls
these methods through the `self.loss_` interface without knowing the concrete
type. Rename one override and the dispatch in `BaseGradientBoosting` silently
breaks. So when you add a loss or touch an existing one, keep the prefix exact.

- **`init`** — estimator/state bootstrapping. `init_estimator()` (every loss),
  `check_init_estimator()`, plus `VerboseReporter.init()` and
  `BaseGradientBoosting._init_state()` / `self.init_`. A loss MUST implement
  `init_estimator()`; it returns the model used for the stage-0 prediction.
- **`get`** — read-only accessors: `get_losses()`, `get_alphas()`,
  `_get_loss_function_value()`.
- **`update`** — mutate boosting state in place: `update_terminal_regions()`
  (public, called per tree) and `_update_terminal_region()` (the per-leaf hook
  each concrete loss overrides). `VerboseReporter.update()` follows the same idea.
- **`raw`** — work in raw (pre-link) prediction space:
  `_raw_prediction_to_proba()`, `_raw_prediction_to_decision()`.

Prefixes compose in order — a method that *gets* the *initial* predictions in
*raw* space is named exactly that, and it is required on every loss:

​```python
def get_init_raw_predictions(self, X, estimator):
    """Return the initial raw predictions."""
    pass
​```

Mirror the leading-underscore convention too: public protocol methods
(`update_terminal_regions`, `get_init_raw_predictions`) have no underscore; the
per-subclass hooks they delegate to (`_update_terminal_region`,
`_get_loss_function_value`, `_raw_prediction_to_proba`) are prefixed `_`.
```

## Component notes

I have enough to write a grounded section.

---

This package is a **fork of scikit-learn's `sklearn.ensemble._gb`** that adds multi-objective optimization via an Augmented Lagrangian. The public API is two classes only — re-exported in `__init__.py`:

```python
from multiobjective_gbt import MooGBTClassifier, MooGBTRegressor
```

**The core idea.** A standard GBT minimizes one loss on a 1-D `y`. MooGBT minimizes a *primary* objective subject to *upper-bound constraints* on one or more *sub-objectives*. You pass a wide `y` (a 2-D array / DataFrame) where **column 0 is the primary objective and columns 1..n are the sub-objectives in the same order as `constraints`**. With no constraints, both classes behave as the stock sklearn GBT.

**How constraints are specified.** `constraints` is a list of dicts, one per sub-objective, each with `mu` (AL penalty / dual step size) and `b` (upper bound on that sub-objective's loss):

```python
constrained_gbt = MooGBTClassifier(n_estimators=100, constraints=[{"mu": 100, "b": 0.6}])
constrained_gbt.fit(X_train, y_train)  # y_train has columns [primary, sub_obj_1]
```

Note `__init__` **mutates each constraint dict in place**, injecting `constraint['alpha'] = 0` (`_gb.py:179-183`). The dual variable `alpha` is then updated every boosting iteration in `LossFunction.update_terminal_regions` (`_gb_losses.py:148-176`): `alpha_i = mu_i * (sub_loss_i - b_i) + alpha_i` when the sub-loss exceeds `b`, else reset to 0. Lower `b` → sub-objective optimized harder; lower `mu` → primary optimized better but slower convergence.

**Scale guardrail (`_gb.py:547-571`).** When constraints are present, `fit` asserts every objective column shares the same min and max as the primary; mismatched scales raise `"Multi Objectives have different scale"`. Normalize all objective columns to a common range before fitting.

**Where the multi-objective math lives.** Only `LeastSquaresError` (regressor default, `loss='ls'`) and `BinomialDeviance` (classifier default, `loss='deviance'`) have constraint-aware branches — see the `if self.n_constraints:` paths in `negative_gradient`, `_update_terminal_region`, and `_get_loss_function_value` in `_gb_losses.py`. The other losses (`LeastAbsoluteError`, `HuberLossFunction`, `QuantileLossFunction`, `MultinomialDeviance`, `ExponentialLoss`) are **inherited from sklearn unchanged and do NOT support constraints** — and several (`HuberLossFunction`, `ExponentialLoss`, `MultinomialDeviance`) still call `super().__init__()` with the old single-arg signature, so they will `TypeError` against the new `LossFunction.__init__(n_classes, constraints, n_constraints)`. Treat constrained mode as supported only for `'deviance'` and `'ls'`.

**Inspecting the optimization.** During training the loss object accumulates per-iteration history; retrieve it for diagnostics:

```python
losses = constrained_gbt.loss_.get_losses()   # DataFrame: n_estimators, primary_objective, sub_objective_1...
alphas = constrained_gbt.loss_.get_alphas()   # DataFrame of dual variables per iteration
```

(`LOSS_FUNCTIONS` at `_gb_losses.py:1006` maps loss strings to classes; `'deviance'` is `None` there and resolved specially in `_check_params`.)
