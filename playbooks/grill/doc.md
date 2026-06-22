# grill — house style & architecture

`grill` spans 554 symbols across 14 source areas. Its core extension points are the `LifeCycle`, `Assertion`, `OutputAssertion`, `Cleaner`, `Stub` interfaces. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

| Area | Path | Example symbols |
| --- | --- | --- |
| canned | `canned/` | AWSSession, AccessKey, AdminClient, AdminEndpoint |
| grillgrpc | `pkg/grillgrpc/` | Assert, AssertCount, Data, Err |
| grillhttp | `pkg/grillhttp/` | AdminEndpoint, AssertCount, Base64Body, BasicAuthCredentials |
| grillelasticsearch | `pkg/grillelasticsearch/` | AddScript, Assert, AssertItemsCount, Client |
| mock | `mock/` | Assert, Clean, EXPECT, MockAssertion |
| grilldynamo | `pkg/grilldynamo/` | AccessKey, AssertItem, AssertScanCount, Client |
| grillkafka | `pkg/grillkafka/` | AssertCount, AssertMessageCount, BootstrapServers, Close |
| grillmysql | `pkg/grillmysql/` | AssertCount, Client, CreateTable, Database |

## Extension points (implement these to extend)

- **`LifeCycle`** — implemented by `ClusteredRedis` (pkg/grillclusteredredis/clustered_redis.go), `Consul` (pkg/grillconsul/consul.go), `Dynamo` (pkg/grilldynamo/dynamo.go), `ElasticSearch` (pkg/grillelasticsearch/es.go), +8 more. To add one, implement `LifeCycle` mirroring `pkg/grillclusteredredis/clustered_redis.go`.
- **`Assertion`** — implemented by `AssertionFunc` (types.go), `MockAssertion` (mock/types.go), `assertOutput` (action.go), `codeAssertion` (pkg/grillgrpc/grpc_test.go), +2 more. To add one, implement `Assertion` mirroring `types.go`.
- **`OutputAssertion`** — implemented by `assertOutput` (action.go), `codeAssertion` (pkg/grillgrpc/grpc_test.go). To add one, implement `OutputAssertion` mirroring `action.go`.
- **`Cleaner`** — implemented by `CleanerFunc` (types.go), `MockCleaner` (mock/types.go). To add one, implement `Cleaner` mirroring `types.go`.
- **`Stub`** — implemented by `MockStub` (mock/types.go), `StubFunc` (types.go). To add one, implement `Stub` mirroring `mock/types.go`.

## Naming

- Prefix related Assert-family symbols with `Assert` consistently.
- Prefix related Test-family symbols with `Test` consistently.

## Testing & data

- Put tests in `*_test` files, name test functions `Test*`, and reuse the repo's test harness.

## Component notes

- **`canned/`** (118 symbols): AWSSession, AccessKey, AdminClient, AdminEndpoint, BootstrapServers, Client, ClusteredRedis, Consul …
- **`pkg/grillgrpc/`** (57 symbols): Assert, AssertCount, Data, Err, FixedDelayMilliseconds, GRPC, Host, MatchFn …
- **`pkg/grillhttp/`** (47 symbols): AdminEndpoint, AssertCount, Base64Body, BasicAuthCredentials, Body, BodyPatterns, Cookies, EqualToCondition …
- **`pkg/grillelasticsearch/`** (31 symbols): AddScript, Assert, AssertItemsCount, Client, CreateIndex, DeleteIndices, DeleteItem, DeleteScript …
- **`mock/`** (28 symbols): Assert, Clean, EXPECT, MockAssertion, MockAssertionMockRecorder, MockCleaner, MockCleanerMockRecorder, MockStub …
- **`pkg/grilldynamo/`** (27 symbols): AccessKey, AssertItem, AssertScanCount, Client, CreateTable, DeleteItem, DeleteTable, Dynamo …
- **`pkg/grillkafka/`** (26 symbols): AssertCount, AssertMessageCount, BootstrapServers, Close, Consumer, CreateTopics, DeleteTopics, Headers …
- **`pkg/grillmysql/`** (17 symbols): AssertCount, Client, CreateTable, Database, DeleteTable, Host, Mysql, Password …
