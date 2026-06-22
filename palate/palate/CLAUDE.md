# Repo — house style

Follow this repository's established conventions over generic defaults. Prefer existing patterns and helpers; match the surrounding code.

## Conventions (learned from this codebase)

- Put new canned code in `canned/`, alongside the existing files.
- Put new grillgrpc code in `pkg/grillgrpc/`, alongside the existing files.
- Put tests in `*_test` files, name test functions `Test*`, and reuse the repo's test harness.
- Put new grillhttp code in `pkg/grillhttp/`, alongside the existing files.
- Put new grillelasticsearch code in `pkg/grillelasticsearch/`, alongside the existing files.
- Put new mock code in `mock/`, alongside the existing files.
- Put new grilldynamo code in `pkg/grilldynamo/`, alongside the existing files.
- Prefix related Assert-family symbols with `Assert` consistently.
- Prefix related Test-family symbols with `Test` consistently.
- To add a LifeCycle, implement the `LifeCycle` interface; mirror the closest existing one.
- To add a Start, implement the `Start` interface; mirror the closest existing one.
- To add a Stop, implement the `Stop` interface; mirror the closest existing one.
- To add an Assert, implement the `Assert` interface; mirror the closest existing one.
- To add an Assertion, implement the `Assertion` interface; mirror the closest existing one.
- To add a SetOutput, implement the `SetOutput` interface; mirror the closest existing one.
- To add an OutputAssertion, implement the `OutputAssertion` interface; mirror the closest existing one.
- To add a Cleaner, implement the `Cleaner` interface; mirror the closest existing one.
- To add a Clean, implement the `Clean` interface; mirror the closest existing one.
- To add a Stub, implement the `Stub` interface; mirror the closest existing one.
