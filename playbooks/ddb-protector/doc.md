# ddb-protector — house style & architecture

`ddb-protector` spans 39 symbols across 5 source areas. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

| Area | Path | Example symbols |
| --- | --- | --- |
| ddb-switch | `pkg/ddb-switch/` | BillingMode, DdbScalingEvent, GetBillingMode, GetNewCloudWatchEvent |
| ddb-switch | `internal/ddb-switch/` | Handle, Handler, NewDdbHandler, TestErrorInDescribeTable |
| mocks | `test/mocks/` | DescribeTable, DynamoDBAPI, Mock, Mocks |
| config | `config/` | Config, ProvisionedCapacityUnits, Rcu, Wcu |
| ddb-switch | `cmd/ddb-switch/` | main |

## Naming

- Prefix related Test-family symbols with `Test` consistently.
- Prefix related Config-family symbols with `Config` consistently.
- Prefix related Get-family symbols with `Get` consistently.

## Testing & data

- Put tests in `*_test` files, name test functions `Test*`, and reuse the repo's test harness.

## Component notes

- **`pkg/ddb-switch/`** (13 symbols): BillingMode, DdbScalingEvent, GetBillingMode, GetNewCloudWatchEvent, GetTableName, PAY_PER_REQUEST, PROVISIONED, TableName …
- **`internal/ddb-switch/`** (12 symbols): Handle, Handler, NewDdbHandler, TestErrorInDescribeTable, TestErrorInUpdateTable, TestSwitchToPayPerRequest, TestSwitchToProvisioned, config …
- **`test/mocks/`** (6 symbols): DescribeTable, DynamoDBAPI, Mock, Mocks, UpdateTable, mocks
- **`config/`** (5 symbols): Config, ProvisionedCapacityUnits, Rcu, Wcu, config
- **`cmd/ddb-switch/`** (2 symbols): main
