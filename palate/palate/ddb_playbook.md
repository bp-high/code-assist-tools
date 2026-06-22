# ddb-protector — house style

Follow this repository's established conventions over generic defaults. Prefer existing patterns and helpers; match the surrounding code.

## Conventions (learned from this codebase)

- Put new ddb-switch code in `pkg/ddb-switch/`, alongside the existing files.
- Put new ddb-switch code in `internal/ddb-switch/`, alongside the existing files.
- Prefix related Test-family symbols with `Test` consistently.
- Put tests in `*_test` files, name test functions `Test*`, and reuse the repo's test harness.
- Put new mocks code in `test/mocks/`, alongside the existing files.
- Put new config code in `config/`, alongside the existing files.
- Prefix related Config-family symbols with `Config` consistently.
- Prefix related Get-family symbols with `Get` consistently.
