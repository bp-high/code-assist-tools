# ddb-protector — house style & architecture

`ddb-protector` spans 39 symbols across 5 source areas. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

Here's the rewritten section:

```markdown
A single Go AWS Lambda (`cmd/ddb-switch`, built for the `go1.x` runtime, handler binary `ddb-switch`) that flips a DynamoDB table between on-demand (`PAY_PER_REQUEST`) and provisioned billing. It is the worker in a SAM-deployed pipeline — `sam/cu-limiter-ddb.yaml`: a CloudWatch alarm on `ConsumedReadCapacityUnits` → EventBridge rule `DdbSwitchRule` → Step Function `DdbAutoScaleLimit` → this Lambda, with SNS notifications. Generate the deployable template with `create_template.py` (wires in IAM roles, SNS topics, table name, threshold), then `sam build` / `sam deploy`. The pipeline exists to cap per-table cost, since DynamoDB on-demand RCU/WCU limits are account-level, not table-level (see `README.md`).

**Layout**
- `cmd/ddb-switch/main.go` — wires zap logger, real `dynamodb.New(session)`, loads `config.Config` via `envconfig.Process`, calls `lambda.Start(handler.Handle)`.
- `internal/ddb-switch/ddb_switch.go` — `Handler` + `Handle`/`updateTableMode`. The orchestration and AWS side-effects.
- `pkg/ddb-switch/` — pure, importable helpers: `BillingMode` enum (`billing_mode.go`), `DdbScalingEvent` (`ddb_scaling_event.go`), `GetBillingMode`/`GetTableName`/`GetNewCloudWatchEvent` (`ddb_utils.go`). No AWS calls; safe to unit-test directly.
- `config/config.go` — `Config.ProvisionedCapacityUnits.{Rcu,Wcu}`, both `string`, populated from env vars `RCU`/`WCU` (set in the SAM template, e.g. `RCU: 1000`, `WCU: 1`).
- `test/mocks/ddb.go` — `Mocks` embeds `dynamodbiface.DynamoDBAPI` + `testify/mock`, overriding only `DescribeTable`/`UpdateTable`.

**Conventions / gotchas**
- Both `pkg/ddb-switch` and `internal/ddb-switch` declare `package ddbswitch` (dir name ≠ package name). Callers import with the alias `ddb_switch "github.com/Swiggy/ddb-ondemand-protector/pkg/ddb-switch"`. Module path is `github.com/Swiggy/...`.
- **The Lambda is a stateless toggle, not a "set to X".** `updateTableMode` reads the *current* mode and flips it. The Step Function relies on this: `first_switch` makes it provisioned, then after a `Wait` (~24h, `87000s`) `switch_db` flips it back. Don't add a target-mode parameter without revisiting the state machine.
- Mode is **inferred**, never read from a billing-mode field — `GetBillingMode` treats RCU==0 && WCU==0 as `PAY_PER_REQUEST`:
  ```go
  func GetBillingMode(o *dynamodb.DescribeTableOutput) BillingMode {
      if *o.Table.ProvisionedThroughput.ReadCapacityUnits == 0 &&
         *o.Table.ProvisionedThroughput.WriteCapacityUnits == 0 {
          return PAY_PER_REQUEST
      }
      return PROVISIONED
  }
  ```
- RCU/WCU are stored as strings and `strconv.Atoi`'d at switch time in `updateTableMode` — a non-numeric env value fails the Lambda, not deploy. AWS allows only one billing-mode switch per table per 24h, which is why the Wait is so long.
- Event payload is `{"table_name": "..."}` (`DdbScalingEvent`, JSON tag `table_name`); `Handle` takes `json.RawMessage`. EventBridge maps the alarm's `metricStat.metric.dimensions.TableName` into this shape via `InputTransformer`.

**Tests** live in `internal/ddb-switch/ddb_switch_test.go` (and `pkg/ddb-switch/ddb_utils_test.go`). Run `go test ./...`. They drive `Handle` against `mocks.Mocks`, asserting on the exact `*dynamodb.UpdateTableInput` produced — e.g. `TestSwitchToProvisioned` stubs `DescribeTable` to return RCU/WCU 0 and expects an `UpdateTable` with `BillingMode: "PROVISIONED"` and the configured units. To cover a new branch, set up `DescribeTable` to return the starting mode, then assert the matching `UpdateTable` input.
```

## Naming

The draft's three "families" all live in this repo. Here's the rewritten section:

---

Go's tooling enforces some of these for you; the rest are conventions this repo follows so symbols group predictably across `config/`, `pkg/ddb-switch/`, and `internal/ddb-switch/`.

- **`Test`-prefixed functions are mandatory, not stylistic.** Go's `testing` package only runs functions matching `func TestXxx(t *testing.T)`. Name each test `Test<UnitUnderTest><Scenario>` so the target and case read off the name. Existing tests pair the production symbol with the behavior: `GetTableName` → `TestGetTableName` / `TestGetTableNameError`; the switch flows → `TestSwitchToProvisioned`, `TestSwitchToPayPerRequest`, `TestErrorInDescribeTable`, `TestErrorInUpdateTable`. A new test for `GetBillingMode` should be `TestGetBillingMode<Case>`, not `TestBilling`.

- **`Get`-prefix the package's pure derivation functions in `pkg/ddb-switch/ddb_utils.go`.** These are the exported helpers that read or transform an input and return `(value, error)` without mutating state — `GetBillingMode`, `GetTableName`, `GetNewCloudWatchEvent`. Reserve `Get` for that shape; the AWS-mutating operations in `internal/ddb-switch` (e.g. `SwitchTo...`) deliberately do **not** use it. When adding a new pure reader to `ddb_utils.go`, follow the existing signature and naming:

```go
/*
GetTableName - This function parses the cloudwatch event to get the table name
*/
func GetTableName(e json.RawMessage) (string, error) {
	event := &DdbScalingEvent{}
	err := json.Unmarshal(e, event)
	if err != nil {
		return "", err
	}
	return event.TableName, nil
}
```

- **`Config` is the single env-bound type in `config/config.go`.** There is one config struct, named `Config`, populated from environment variables via `envconfig` tags (`RCU`, `WCU`). Keep all process configuration on this struct rather than introducing parallel `Settings`/`Options` types — adding a new tunable means adding a field here with its `envconfig` tag, so the family stays in one place:

```go
type Config struct {
	ProvisionedCapacityUnits struct {
		Rcu string `envconfig:"RCU"`
		Wcu string `envconfig:"WCU"`
	}
}
```

## Testing & data

Here's the rewritten section body:

```markdown
Tests live next to the code they cover (`internal/ddb-switch/ddb_switch_test.go`,
`pkg/ddb-switch/ddb_utils_test.go`), share the package name (no `_test` package
suffix), name functions `Test*`, and assert with `testify/assert`. Run the suite
with `go test ./...`.

The AWS DynamoDB API is never hit in tests. All table calls go through the
`dynamodbiface.DynamoDBAPI` interface, and `test/mocks/ddb.go` provides a single
mock (`mocks.Mocks`, embedding `testify/mock.Mock`) implementing only the two
methods the handler uses: `DescribeTable` and `UpdateTable`. Inject it via
`NewDdbHandler(logger, ddbAPI, cfg)` and program expectations with `.On(...).Return(...)`.

Two gotchas the mock signatures enforce:
- `DescribeTable` returns `(output, err)` — stub both args: `.Return(output, nil)`.
- `UpdateTable` returns only `error` — stub **one** arg: `.Return(nil)`, not `.Return(nil, nil)`.

Matchers are exact: build the same `*dynamodb.DescribeTableInput` / `*UpdateTableInput`
the handler will construct, or the expectation won't match. Drive a handler test by
synthesizing the trigger with `ddb_switch.GetNewCloudWatchEvent(tableName)` and feed
it to `handler.Handle(cwEvent)`:

```go
ddbAPI := new(mocks.Mocks)
cfg := config.Config{}
cfg.ProvisionedCapacityUnits.Rcu, cfg.ProvisionedCapacityUnits.Wcu = "10", "10"
handler, _ := NewDdbHandler(zap.NewNop(), ddbAPI, cfg)
cwEvent, _ := ddb_switch.GetNewCloudWatchEvent("testTable")
ddbAPI.On("DescribeTable", input).Return(output, nil)
ddbAPI.On("UpdateTable", updateInput).Return(nil)
assert.NoError(t, handler.Handle(cwEvent))
```

The switch direction is decided by the table's current capacity: zero RCU/WCU in the
`DescribeTable` output means the table is already `PAY_PER_REQUEST`, so the handler
issues a `PROVISIONED` update (with the configured RCU/WCU); non-zero means it issues
a `PAY_PER_REQUEST` update (no throughput field). Set the mocked
`ProvisionedThroughputDescription` accordingly to choose the path under test. For
error paths, return an error from the relevant mock and assert the handler propagates
it verbatim — e.g. `assert.Equal(t, "error describing table: oops", err.Error())`.
```

## Component notes

I have everything I need. Here's the rewritten section:

---

This is a single AWS Lambda (Go, `aws-lambda-go`) that flips one DynamoDB table between on-demand and provisioned billing as a cost guardrail. It's the *worker* in a larger AWS SAM pipeline (Step Function + CloudWatch alarm + EventBridge rule, see `README.md`); the Go code only knows "switch this table's mode," not the orchestration. The package import path is `github.com/Swiggy/ddb-ondemand-protector` (note: repo dir is `ddb-ondemand-protector`).

**Wiring & entrypoint — `cmd/ddb-switch/main.go`**: builds a real `dynamodb.New(session)` client, loads `config.Config` from env via `kelseyhightower/envconfig`, constructs the handler, and registers `lambda.Start(handler.Handle)`. The event payload is `{"table_name": "..."}` — that's the entire contract.

**`internal/ddb-switch/ddb_switch.go`** — the only stateful logic. `Handler{logger, svc, config}` is built by `NewDdbHandler`; **always inject `svc` as `dynamodbiface.DynamoDBAPI`, never the concrete client** — that interface is what makes the mock in `test/mocks` work. `Handle` does: parse table name → `DescribeTable` → decide direction → `UpdateTable`, returning any AWS error verbatim (tests assert on the exact error string). The switch direction is decided by current mode, not the event:

```go
if ddb_switch.GetBillingMode(result) == ddb_switch.PAY_PER_REQUEST {
    rcuLimit, _ := strconv.Atoi(handler.config.ProvisionedCapacityUnits.Rcu) // RCU/WCU come from env, as strings
    updateInput = &dynamodb.UpdateTableInput{
        BillingMode:           aws.String("PROVISIONED"),
        ProvisionedThroughput: &dynamodb.ProvisionedThroughput{ReadCapacityUnits: aws.Int64(int64(rcuLimit)), ...},
        TableName:             result.Table.TableName,
    }
} else {
    updateInput = &dynamodb.UpdateTableInput{BillingMode: aws.String("PAY_PER_REQUEST"), TableName: result.Table.TableName}
}
```

It's an idempotent toggle: on-demand → provisioned (using configured RCU/WCU), anything else → on-demand. Note the string literals `"PROVISIONED"` / `"PAY_PER_REQUEST"` are the AWS API values and are **distinct** from the `pkg` enum of the same names.

**`pkg/ddb-switch/`** — pure, dependency-light helpers (importable, no AWS client state):
- `billing_mode.go`: `BillingMode` enum (`PROVISIONED`, `PAY_PER_REQUEST`). These are local `iota` ints, *not* the AWS strings above.
- `ddb_utils.go`: `GetBillingMode` infers mode by checking `ProvisionedThroughput.ReadCapacityUnits == 0 && WriteCapacityUnits == 0` → on-demand (AWS reports 0/0 for on-demand tables — this is the key heuristic). `GetTableName` unmarshals the event; `GetNewCloudWatchEvent` marshals one (used by tests to fabricate events).
- `ddb_scaling_event.go`: `DdbScalingEvent{TableName string \`json:"table_name"\`}` — the event schema.

**`config/config.go`** — `Config.ProvisionedCapacityUnits.{Rcu,Wcu}` are **`string`** (envconfig tags `RCU`/`WCU`), parsed with `strconv.Atoi` at use site. A non-numeric `RCU`/`WCU` env var surfaces as a handler error, not a startup failure.

**`test/mocks/ddb.go`** — `Mocks` embeds `mock.Mock` + `dynamodbiface.DynamoDBAPI` and overrides only `DescribeTable`/`UpdateTable`. Tests in `internal/ddb-switch/ddb_switch_test.go` drive the four paths (to-provisioned, to-on-demand, describe error, update error) by stubbing `.On("DescribeTable", input).Return(output, err)`. To simulate an on-demand table, return a `DescribeTableOutput` with RCU/WCU both `0`; for provisioned, non-zero. Run with `go test ./...`.
