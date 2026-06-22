# grill — house style & architecture

`grill` spans 554 symbols across 14 source areas. Its core extension points are the `LifeCycle`, `Assertion`, `OutputAssertion`, `Cleaner`, `Stub` interfaces. Follow the conventions below; prefer existing patterns and mirror the closest example when adding code.

## Project map

The framework's anatomy is the key thing to internalize — here's the rewritten section:

---

Grill is a **service-level test (SLT) framework**: it boots real infra dependencies in Docker (via `testcontainers-go`), lets you stub downstreams, calls the system-under-test, then asserts on both the response and side effects (queue contents, DB rows, downstream call counts). The black-box methodology is non-negotiable here — tests never reach into SUT internals.

**Core package `grill` (repo root)** — the engine. Don't put infra-specific code here.
- `types.go` — three one-method interfaces (`Stub`, `Assertion`, `Cleaner`) plus func-adapters (`StubFunc`, `AssertionFunc`, `CleanerFunc`). Every helper in `pkg/*` returns one of these wrapping a closure — that's why you'll see `grill.AssertionFunc(func() error {...})` everywhere instead of new struct types.
- `test_case.go` — `TestCase{Name, Stubs, Action, Assertions, Cleaners}` and `Run`. Order is fixed: stubs → `Action()` → assertions → cleaners (deferred, always run). **Assertions execute concurrently in goroutines**, so any custom assertion must be goroutine-safe.
- `runner.go` — `grill.Run(t, []TestCase)` (sequential) and `RunParallel`.
- `lifecycle.go` — `LifeCycle{Start, Stop}` + `StartAll`/`StopAll`. Each helper (`grillhttp.HTTP`, `grillgrpc.GRPC`, …) implements this; `Start` boots its container.
- `action.go` — for actions returning multiple values: wrap with `grill.ActionOutput(res, err)` and check with `grill.AssertOutput("Hi!", nil)`; use the `grill.Any` sentinel to skip a position. Equality is `reflect.DeepEqual`, except `proto.Message` values use `proto.Equal`. An assertion that needs the action's return value implements `OutputAssertion` (`SetOutput`) — the runner calls `SetOutput(output)` before `Assert()`.
- `try.go` — `grill.Try(deadline, minSuccess, assertion)` polls until the inner assertion passes `minSuccess` consecutive times; use it for eventual-consistency checks (Kafka consumed, ES indexed).
- `not.go` — `grill.Not(assertion)` inverts (passes iff inner fails).

**`canned/`** — thin `testcontainers-go` wrappers, one file per dependency (`wiremock.go`, `dynamodb.go`, `kafka.go`, `mysql.go`, `elasticsearch.go`, `redis.go`, `localstack.go`, `minio.go`, `sqs.go`, `tile38.go`, `consul.go`, `clustered_redis.go`). Each exposes a `New<X>(ctx)` returning host/port/endpoint. Container images are env-overridable — e.g. `WIREMOCK_CONTAINER_IMAGE` (default `wiremock/wiremock:2.32.0`). These contain no test logic; they only manage container lifecycle.

**`pkg/grill<infra>/`** — the user-facing helpers, each with the **same file layout**: `<infra>.go` (the `LifeCycle` wrapper around a `canned` container), `stubs.go`, `assertions.go`, `cleaners.go`, `types.go` (`Request`/`Response`/`Stub` shapes). When adding support for a new dependency, replicate this structure exactly. Example — `grillhttp.HTTP` wraps `canned.WireMock` and its `StubFromJSON` just POSTs to WireMock's admin API:

```go
func (gh *HTTP) StubFromJSON(stubStr string) grill.Stub {
	return grill.StubFunc(func() error {
		url := fmt.Sprintf("%s/__admin/mappings", gh.wiremock.AdminEndpoint)
		res, err := http.Post(url, "application/json", strings.NewReader(stubStr))
		if res != nil && res.Body != nil {
			defer res.Body.Close()
		}
		return err
	})
}
```

`grillgrpc` is richer: stubs support `Request.MatchFn` (custom request predicate) and `Response.TemplateFn` (mutate the canned response based on the actual request) — see `pkg/grillgrpc/grpc_test.go`.

**A full test case** reads declaratively (from `grpc_test.go`):

```go
tests := []grill.TestCase{{
	Name:  "Test_ReturnsStubResponse",
	Stubs: []grill.Stub{helper.Stub(request, response)},
	Action: func() interface{} {
		res, err := client.Hello(context.Background(), &hello.HelloRequest{Message: "Hi"})
		return grill.ActionOutput(res.Message, err)
	},
	Assertions: []grill.Assertion{grill.AssertOutput("Hi!", nil), &codeAssertion{expected: codes.OK}},
	Cleaners:   []grill.Cleaner{helper.ResetAllStubs()},
}}
grill.Run(t, tests)
```

**`mock/types.go`** — generated GoMock mocks (`MockStub`, `MockAssertion`, `MockCleaner`) of the core interfaces; for unit-testing the framework itself. Regenerate with MockGen, don't hand-edit (`DO NOT EDIT` header).

**Gotchas for agents:** every `*_test.go` needs a running Docker daemon (real containers, not in-process fakes) — they are integration tests and slow. Helpers must be `Start`ed (typically in `TestMain`/setup) before use and `Stop`ped after. Put new infra logic in a new `pkg/grill<x>/` + `canned/<x>.go` pair; keep the root `grill` package infra-agnostic.

## Extension points (implement these to extend)

All grounded. Here's the rewritten section:

---

This package is a Go integration-test harness (`package grill`) built on Testcontainers. Extending it means implementing one of these small interfaces; pick by what you're adding.

**`LifeCycle`** (`lifecycle.go`) — add a containerized dependency (Redis, Dynamo, ES, Consul, …). The interface is just two methods:

```go
type LifeCycle interface {
	Start(ctx context.Context) error
	Stop(ctx context.Context) error
}
```

`StartAll(ctx, grills...)` / `StopAll` drive every registered service, so a new backend only has to spin up its container in `Start` and tear it down in `Stop`. Mirror `pkg/grillclusteredredis/clustered_redis.go`: hold a `*canned.X` from the `canned` package, build it in `Start`, and call `Container.Terminate(ctx)` in `Stop`:

```go
func (cr *ClusteredRedis) Start(ctx context.Context) error {
	clusterRedis, err := canned.NewClusteredRedis()
	cr.clusteredRedis = clusterRedis
	if err != nil {
		return err
	}
	return nil
}
func (cr *ClusteredRedis) Stop(ctx context.Context) error {
	return cr.clusteredRedis.Container.Terminate(ctx)
}
```

Each backend lives in its own `pkg/grill<name>/` package (12 today: clusteredredis, consul, dynamo, elasticsearch, grpc, …). Add public accessors (`Host()`, `Port()`, `Get(key)`, `HGetAll(key)`) so tests can read state for assertions — these are not part of `LifeCycle`, they're the backend's test-facing API.

**`Assertion`** (`types.go`) — `Assert() error`. The core check primitive. For ad-hoc checks you don't need a new type: `AssertionFunc` adapts any `func() error` into an `Assertion`. The same pattern (`Stub`/`StubFunc`, `Cleaner`/`CleanerFunc`) holds for the other three interfaces:

```go
type Assertion interface {
	Assert() error
}
type AssertionFunc func() error
func (fn AssertionFunc) Assert() error { return fn() }
```

**`OutputAssertion`** (`action.go`) — extends `Assertion` with `SetOutput(output interface{})`, for asserting on an action's return values rather than external state. The harness calls `SetOutput` with the action's results, then `Assert()`. Implement this (not bare `Assertion`) when the check needs the call's output. Use `AssertOutput(...)` / the `grill.Any` sentinel to skip positions; note it special-cases `proto.Message` with `proto.Equal` instead of `reflect.DeepEqual`:

```go
func (assert *assertOutput) Assert() error {
	for i := 0; i < len(assert.output); i++ {
		if assert.expected[i] != Any {
			if out, ok := assert.output[i].(proto.Message); ok {
				// proto messages compared with proto.Equal, not DeepEqual
			}
		}
	}
}
```

**`Cleaner`** (`Clean() error`) and **`Stub`** (`Stub() error`), both in `types.go` — for post-test cleanup and for stubbing downstream calls, respectively. Same `…Func` adapter convention as `Assertion`.

**Mocks are generated, not hand-written.** `mock/types.go` is MockGen output (`// Code generated by MockGen. DO NOT EDIT. // Source: types.go`). If you add or change a method on `Stub`/`Assertion`/`Cleaner` in `types.go`, regenerate `mock/types.go` rather than editing it. `MockOutputAssertion` does not exist — `OutputAssertion` lives in `action.go`, outside MockGen's `Source: types.go`.

## Naming

Here's the rewritten section:

```markdown
This is a service-level-test (SLT) framework. Two symbol families form its public API, and the prefixes are load-bearing — keep them exact when adding a backend under `pkg/grill*` or extending the core.

**`Assert*` — assertion constructors.** Every helper that produces a `grill.Assertion` is named `Assert<Subject>`, e.g. `AssertCount`, `AssertScanCount`, `AssertItem`, `AssertValue`, `AssertObject`, `AssertExist`, `AssertFileExists`, `AssertMessageCount`. They are methods on a backend handle (`*Redis`, `*Dynamo`, `*HTTP`, `*Tile38`, …) and return `grill.Assertion`, so callers drop them straight into a `TestCase.Assertions` slice. The prefix is what lets a reader scan a test and know "this verifies state," and it's what makes `grill.Not(helper.AssertExist(...))` read correctly. A new Redis check belongs as `func (gr *Redis) AssertTTL(...) grill.Assertion`, never `CheckTTL` or `ExpectTTL`. The one core constructor, `AssertOutput` (`action.go`), follows the same rule for action return values.

```go
func (gr *Redis) AssertValue(key, expected string) grill.Assertion {
	return grill.AssertionFunc(func() error {
		conn := gr.Pool().Get()
		defer conn.Close()
		output, err := conn.Do("GET", key)
		// ... compare output to expected, return a descriptive error on mismatch
		return nil
	})
}
```

**`Test*` — Go test entry points and the case type.** The framework's case struct is `grill.TestCase` (`test_case.go`); the runners are `grill.Run` / `grill.RunParallel`. Per-backend test functions are `Test<Backend>` (`TestElasticSearch`, `TestTry`, `TestAssertOutput`), and individual cases set `Name: "TestMockHTTP_StubPresent"`, `"TestDynamo_PutItem"` — `Test<Backend>_<Scenario>`. This is partly Go's own rule (`go test` only runs `func TestXxx(*testing.T)`) and partly convention so a failing case name points straight at backend and scenario.

Don't mix the families: a name starting `Assert` constructs an assertion value, a name starting `Test` is a `*testing.T` entry point or the case struct. Reusing either prefix for anything else breaks both the grep-ability of the API and `go test` discovery.
```

## Testing & data

- **Layout & naming.** Tests live in `*_test.go` beside the code under test, with `Test*` functions and the same package name as the directory (`grill` at root, `grillredis`/`grillkafka`/… under `pkg/`). Infra-backed tests use testcontainers-go, so **Docker must be running** locally — they are not hermetic unit tests.

- **The harness is the `grill.TestCase` model, not raw `t` assertions.** A test declares four ordered phases — `Stubs` → `Action` → `Assertions` → `Cleaners` — and hands them to `grill.Run(t, []grill.TestCase{...})`. This keeps the SUT a black box: you stub downstreams, invoke the public API in `Action`, then assert on the response and on side effects (queue contents, DB rows). Each infra helper (e.g. `grillredis.Redis`) is started **once per test func** with `helper.Start(ctx)`, after which its `Stub*`/`Assert*`/`*Clean` methods plug straight into the phases:

```go
helper := &Redis{}
if err := helper.Start(context.TODO()); err != nil {
    t.Errorf("error starting redis grill, error=%v", err)
    return
}
tests := []grill.TestCase{{
    Name:       "Test_GetSet",
    Stubs:      []grill.Stub{helper.SelectDB(1), helper.Set("one", "1")},
    Action:     func() interface{} { return nil },
    Assertions: []grill.Assertion{helper.AssertValue("one", "1")},
    Cleaners:   []grill.Cleaner{helper.FlushDB()},
}}
grill.Run(t, tests)
```

- **Phase semantics that bite you** (see `test_case.go`): a failing `Stub` aborts the case early; `Cleaners` always run via `defer`, so always pair stubbed state with a cleaner (`FlushDB`, `DeleteTopics`, `DeleteTable`) to keep cases isolated. **Assertions run concurrently in goroutines** — they must be independent and must not share mutable state.

- **Asserting the `Action`'s return value:** use `grill.AssertOutput(want...)` (an `OutputAssertion`; `Run` wires `SetOutput` for you). Use the sentinel `grill.Any` for positions you don't care about, e.g. `grill.AssertOutput(resp, grill.Any)` to check a value but ignore the error slot.

- **Eventual/async side effects:** wrap any assertion in `grill.Try(deadline, minSuccess, assertion)`. It polls the inner assertion and only passes after `minSuccess` *consecutive* successes within `deadline` (resetting the streak on any error), which avoids flakiness when an outgoing message/DB write lands after `Action` returns.

- **Framework-internal unit tests** (no containers) are table-driven subtests with `t.Run(tt.name, …)`, using gomock — `ctrl := gomock.NewController(t)` and `mock.NewMockAssertion(ctrl)` (see `try_test.go`, `action_test.go`). `grill.RunParallel` exists but shares one `*testing.T` across goroutines; prefer `grill.Run` unless you specifically need parallel cases.

## Component notes

Here's the rewritten section:

---

The codebase has two layers plus a small core. **Don't confuse them**: `canned/` provisions raw infra; `pkg/grill*` wraps it into the test DSL.

**Core framework (repo root, package `grill`).** Everything builds on three interfaces in `types.go` — `Stub`/`Assertion`/`Cleaner` — each with a `…Func` adapter (`StubFunc`, `AssertionFunc`, `CleanerFunc`) so helpers return closures, not new types. A `TestCase` (`test_case.go`) bundles `Stubs → Action → Assertions → Cleaners`. `TestCase.Run` (in `test_case.go`) runs stubs sequentially, calls `Action` once, then fires **all assertions concurrently in goroutines**, and runs cleaners in a `defer`. Implication: assertions must be independent and not share mutable state. `runner.go` exposes `Run`/`RunParallel`; `lifecycle.go` exposes `StartAll`/`StopAll(ctx, grills…)` which start/stop containers in parallel — call these once per test binary (usually `TestMain`), not per case.

**`action.go` — the response-matching DSL.** `Action` returns `interface{}`; wrap multiple return values with `grill.ActionOutput(body, statusCode, err)`. Assert them positionally with `grill.AssertOutput(...)`, using `grill.Any` to skip a slot. `proto.Message` values are compared with `proto.Equal`, everything else with `reflect.DeepEqual`. `AssertOutput` is an `OutputAssertion`; `Run` injects the action result via `SetOutput` before asserting. `try.go`/`not.go` add `grill.Try(deadline, minSuccess, assertion)` (polls until N consecutive successes — use for async/eventual-consistency checks like Kafka/ES) and `grill.Not(assertion)` (inverts).

```go
Action: func() interface{} {
    res, err := http.Get(fmt.Sprintf("http://localhost:%s/test", helper.Port()))
    got, _ := ioutil.ReadAll(res.Body)
    return grill.ActionOutput(string(got), res.StatusCode, err)
},
Assertions: []grill.Assertion{
    grill.AssertOutput(grill.Any, 404, nil), // skip body, match status+err
    helper.AssertCount(&testStub.Request, 1),
},
```

**`canned/` — infra provisioning only.** One file per dependency (`wiremock.go`, `elasticsearch.go`, `dynamodb.go`, `kafka.go`, `mysql.go`, `redis.go`, `clustered_redis.go`, `consul.go`, `tile38.go`, `sqs.go`, `localstack.go`, `minio.go`). Each `New<X>(ctx)` starts a `testcontainers-go` container and returns a struct exposing `Host`/`Port`/`AdminEndpoint` or a typed `Client`. Config is env-driven via helpers in `canned/util.go`: image overrides (`WIREMOCK_CONTAINER_IMAGE`, etc.), `TESTCONTAINERS_PROVIDER` (`docker`|`podman`), `TESTCONTAINERS_RYUK_DISABLED`, and AWS defaults (`AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`/`AWS_REGION`→`ap-southeast-1`). **Don't put assertion logic here** — `canned` knows nothing about the `grill` interfaces.

**`pkg/grill<x>/` — the user-facing helpers.** Each package has the same five files: `<x>.go` (the `LifeCycle` type embedding the matching `canned.*`, with `Start`/`Stop`), `stubs.go`, `assertions.go`, `cleaners.go`, `types.go`, plus `<x>_test.go`. Methods return `grill.Stub`/`grill.Assertion`/`grill.Cleaner` closures. When adding a capability, add the method to the right file here and keep `canned` purely about the container. Example wrapper (`pkg/grillhttp/http.go`):

```go
type HTTP struct{ wiremock *canned.WireMock }

func (gh *HTTP) Start(ctx context.Context) error {
    wiremock, err := canned.NewWiremock(ctx)
    if err != nil { return err }
    gh.wiremock = wiremock
    return nil
}
```

- **`pkg/grillhttp`** drives WireMock entirely over its HTTP admin API (`/__admin/requests/count`, `/__admin/mappings/reset`) at `wiremock.AdminEndpoint`. `Stub`/`StubFromJSON`/`StubFromFile`, `AssertCount`, `ResetAllStubs`. `types.go` holds the rich WireMock request/response shapes (`BodyPatterns`, `EqualToCondition`, `Cookies`, `BasicAuthCredentials`, `Base64Body`).
- **`pkg/grillgrpc`** is the exception with **no container** — `Start` boots an in-process `grpc.Server` on `:0` with a unary interceptor `recorder` (`recorder.go`) that records calls and serves stubbed responses. Register your service with `gg.RegisterServices(fn)` before `Start`. `Request` matches by `Package`/`Service`/`Method` plus an optional `MatchFn`; `Response` supports `Data` (must be a pointer for proto), `Err`, `FixedDelayMilliseconds`, and `TemplateFn` to derive the response from the request.
- **`pkg/grillelasticsearch`** exposes the typed `*elasticsearch.Client` via `Client()`; `AssertItemsCount(index, count, expected)` does a `SearchRequest` and `reflect.DeepEqual`s `[]json.RawMessage` hits (count-only when `expected` is empty). Has `AddScript`/`DeleteScript` alongside index/item ops.
- Other helpers (`grilldynamo`, `grillkafka`, `grillmysql`, `grillredis`, `grillclusteredredis`, `grills3`, `grillsqs`, `grilltile38`, `grillconsul`) follow the identical layout; see the README support matrix for each one's Stub/Assertion/Cleaner set.

**`mock/types.go`** is **generated** (`mockgen`, `// DO NOT EDIT`) from the root `types.go` — regenerate it rather than hand-editing if the core interfaces change.
