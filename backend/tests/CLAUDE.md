# CLAUDE.md -- VAMS Backend Test Suite

> Auto-loaded when Claude Code works within `backend/tests/`. Covers pytest configuration, mock module hierarchy, per-handler conftest patterns, and event-shape conventions for backend unit tests. For handler patterns, see `backend/CLAUDE.md`.

---

## Running Tests

```bash
# From backend/ directory
cd backend
pip install -r requirements-dev.txt
pytest                            # Run all tests
pytest -m unit                    # Unit tests only
pytest -m integration             # Integration tests only
pytest -m "not slow"              # Skip slow tests
pytest tests/test_specific.py     # Single file
pytest -v --strict-markers        # Verbose with strict markers
pytest -n auto --dist loadfile    # Parallel, one worker per CPU (what CI runs)
```

`hypothesis` is a dev dependency for property tests, which are durable. A property that builds a Casbin enforcer per example sets `deadline=None`.

A `hypothesis` property test runs with `derandomize=True` and `deadline=None`, takes no pytest fixture inside `@given` (`HealthCheck.function_scoped_fixture`), and keeps its strategies and golden cases in a non-test module beside the tests.

### Running in parallel (`pytest-xdist`)

CI runs `pytest -q --tb=short -n auto --dist loadfile`. `--dist loadfile` sends every test in a file to the same worker, in file order, so a file's module-level setup and its in-file test order behave exactly as in a serial run. Only the order of files, and which files share a process, changes.

Every worker runs the full collection, so module-level setup in `conftest.py` and in test modules runs once per worker, the same as in a serial run. A test must still pass whichever test files ran before it in the same process. In new or edited tests:

-   Set env vars inside a test with `monkeypatch.setenv` (or `patch.dict(os.environ, ...)`), never a bare `os.environ[...] =` in a test or fixture body. Module-level env seeding at import time is fine.
-   Patch module globals and `sys.modules` entries with `monkeypatch` / `patch` / `patch.dict` so they are restored, and reset module-level caches (`resourceNames._cache`, authorizer caches, Casbin enforcer caches) in the fixture that fills them. The attribution caches of `common.fileAttribution` (bucket registrations) and `common.assetLocations` (location lookups, nested locations, the location-index readiness answer) are cleared around every test by the autouse `_isolated_location_attribution_caches` fixture in `tests/conftest.py`; a new per-process cache in those modules gets its clearer added there.
-   Write files only under `tmp_path` or a `tempfile` directory, never at a fixed path; workers run at the same time.
-   Do not depend on another file's tests having run first. Check with two different worker counts (`-n 2` and `-n auto`); a test that fails only in one of them is order-dependent. Fix the test, never skip it.
-   Do not take a timestamp from the live clock at import when the code under test compares it with its own clock (a grace period, a stale cutoff, a TTL). A worker can reach a file many minutes after it imported it, so build that timestamp when the test runs (in the test, a fixture, or a helper the test calls), or give the code a fixed `now`.

The collected count is the same with and without xdist (`pytest --collect-only -q | tail -1`). Pass `-p no:xdist` to force a plain serial run.

---

## Test Configuration (`pytest.ini`)

```ini
[pytest]
testpaths = tests
python_files = test_*.py
python_classes = Test*
python_functions = test_*
xfail_strict = true
addopts = -v --strict-markers
markers =
    unit: marks tests as unit tests
    integration: marks tests as integration tests
    slow: marks tests as slow (skipped by default)
    aws: marks tests that interact with AWS services
    temporary: pins one specific past change rather than a durable rule; list with '-m temporary' and remove at release cleanup (root CLAUDE.md Rule 13)
```

---

## Root `conftest.py`

The root `backend/conftest.py` performs critical setup before every test:

1.  **`sys.path` manipulation** -- adds `backend/`, `backend/backend/`, and `tests/mocks/` to Python path so handlers can import their normal module paths.
2.  **Environment variables** -- seeds test values for all required env vars (table names, bucket names, `VAMS_RESOURCE_PARAM_PREFIX`, etc.). These act as break-glass overrides so `get_table_name(ResourceKeys.*)` returns the test names without an SSM call.
3.  **Mock imports** -- replaces real modules in `sys.modules` with mocks from `tests/mocks/` (see below), and loads a few pure-stdlib `common` modules by path early so they are real even though `common` is mocked. `common.vectorsearch.fileClassIntent` is one: `models/vectorsearch` reads its class ids at module level, and the model test modules import that model when tests are collected.
4.  **Autouse fixture `setup_mock_imports()`** -- runs before every test to re-establish the mock module hierarchy.
5.  **No AWS request leaves a test** -- `tests/awsRequestGuard.py` refuses every botocore request, to any service, that neither moto nor a `Stubber` (or another `before-call` handler) answered, at `botocore.endpoint.Endpoint._send`. An autouse fixture fails the test that sent it, naming the service, operation and URL. A request no test claimed (sent during collection, by a module or session fixture, or by a thread that outlived its test) fails the run at session end, under `pytest-xdist` too, and the terminal summary lists it. Requests to a loopback address pass: some tests serve a local HTTP endpoint to exercise client timeouts. Stub the client the code path uses (moto, a `Stubber`, or `patch.object(module, "<client>", ...)`).
    -   **Default answers.** `tests/moduleClientStubs.py` lists the module-level clients that handler tests reach on non-critical paths without stubbing them (module source file, attribute, operations). Unless a test stubs the client itself, each listed operation answers with the error AWS gives for a missing resource (a DynamoDB table, an S3 object or bucket, a Lambda function, an Amazon Cognito user, an event bus, a state machine, a log group). The answer is a `before-call` handler registered last, so botocore validates the parameters first, a test's own `Stubber` answers before it, and it answers nothing while moto serves requests. An operation that is not listed still reaches the guard. Add an entry only for a path that treats the not-found error as non-critical; a test of the path's own behaviour stubs the client itself.
    -   **The one off switch.** The guard is never disabled. Its own tests (`tests/test_awsRequestGuard.py`) send requests on purpose and delete the entries they added from `refused_requests` before the fixture reads them. No other test may remove or edit those entries, or replace `Endpoint._send` or `Endpoint.make_request`; `test_only_the_guard_and_its_own_tests_reach_its_internals` fails on any other file that names them.
    -   The early `common.tagScope` load binds `models.common.log_errors` to the mock audit module, so an error response a handler test builds writes no audit record through a real client.

## Mocks Directory

`tests/mocks/` contains stand-in modules that are loaded in place of the real
implementations. Layout mirrors the handler package tree:

```
tests/mocks/
├── common/             # Mock common utilities (validators, dynamodb helpers, etc.)
├── customLogging/      # Mock safeLogger and audit logging
├── customConfigCommon/ # Mock config helpers
└── handlers/           # Mock cross-handler dependencies
```

When adding a new dependency that a handler imports at module load time, add a matching mock module here if the real one requires AWS or Casbin bootstrapping.

The add-on and custom lane modules are pure data and need no mock: `custom/customConstants.py`, `custom/customApiRoutes.py` and `custom/customResourceNames.py` import as the real package from `backend/backend/` on `sys.path`. `common.addonConstants` and `common.addonResourceNames` are real modules too, but `common` is a `MagicMock` in `tests/conftest.py` (not a package), so `tests/conftest.py` and the root `conftest.py` register `common.addonConstants` in `sys.modules` by path before anything loads `constants.py`, as they do for `common.apiRouteTypes` and `common.addonApiRoutes`; `tests/conftest.py` also registers `common.addonFeatures`, which both route modules import, `common.addonResourceNames`, because add-on handlers import it at module load, and the audit action registry (`common.auditActionTypes`, `common.addonAuditActions`, `common.auditActions`, which imports the pure-data `custom/customAuditActions.py` by name) right after `common.apiRoutes`. Under the mock `common`, `from common import auditActions` returns a `MagicMock` attribute; import a registry module by its full name (`from common.auditActions import ...` or `importlib.import_module("common.auditActions")`). `common/addonFeatures.py` reads `ADDON_FEATURES_ENABLED` on every call, and with the variable unset, as in a test that does not set it, the route and object-type listings include every add-on entry; a test of a listing that leaves a disabled add-on out sets or deletes the variable with `monkeypatch` (`tests/handlers/auth/test_addon_listings_follow_deployment.py`). The `handlers.auth` mock carries `AUTH_METHOD_JWT` and `AUTH_METHOD_API_KEY`, which `tests/handlers/auth/test_request_to_claims_authMethod.py` pins to the real module's values. A test that needs populated lanes loads a private copy of `constants.py` with stand-in lane modules in `sys.modules` (see `tests/common/test_constants_extension_lanes.py`) and never edits the shipped lane files. Tests that pin the constraint lists pin the `CORE_*` lists, so they hold in a fork that fills the lanes. `customLogging/logger.py` and `common/logRedaction.py` import their merged key lists from `common.constants`, so `tests/conftest.py` also loads the real `constants.py` once by path and pins `LOG_SENSITIVE_KEYS` and `LOG_TEXT_SENSITIVE_KEYS` on the mock `common.constants`; a redactor imported under the mock then redacts the real keys.

The asset capability registry modules are registered by path in both conftests, add-on lane first: `common.addonAssetCapabilities` and `common.assetCapabilities` (`tests/conftest.py` at module level, because `models/assetsV3.py` and `models/databases.py` import the registry and test modules import those models at collection; `conftest.py` `setup_mock_imports()`, which runs after collection and registers them again for each test). A handler loaded earlier therefore holds the functions of an older copy; `tests/assetCapabilityProbes.install(monkeypatch, namespace=<function>.__globals__)` patches the copy that handler really calls. The probes are synthetic: no test names a real capability.

`common.downloadEligibility` is registered the same way in `tests/conftest.py`, after `common.s3`, which it imports. It builds no client, so the real module loads. Its callers inject every S3 client, getter and resolver. A handler test therefore patches names on the handler module (`downloadAsset.s3`, `downloadAsset.check_s3_object_exists`, …), and the handler's wrappers pass those names to the shared checks at call time. `tests/common/test_downloadEligibility.py` tests the module directly.

### A mock must be at least as wide as the thing it replaces

`MockSafeLogger` in the root `conftest.py` stands in for the AWS Lambda Powertools `Logger` that
`safeLogger()` returns, so it implements **every** level the real object exposes — `debug`, `info`,
`warning`, `warn`, `error`, `critical`, `exception` — plus `append_keys` / `remove_keys` /
`set_correlation_id`, each accepting `*args, **kwargs`.

That breadth is not cosmetic. When the mock defined only `info`/`warning`/`error`/`exception` with a
single positional argument, two things broke:

-   **22 `logger.debug` and 3 `logger.warn` call sites raised `AttributeError`.** The failure was
    order-dependent and pointed away from its cause: `handlers/authz/__init__.py:111` logs at debug
    level only on the "reuse cached enforcer" branch, and the Casbin enforcer cache is module-level
    global state. Running `tests/handlers/authz/` alone left the cache cold and 199 tests passed; a
    full-suite run warmed it and **27 tests failed in two files nobody had touched**.
-   **`logger.info(msg, extra={...})` was rejected**, because Powertools is routinely called that way
    and the mock took exactly one positional argument.

So when you add a mock, mirror the real interface rather than the subset the first test happened to
need. A mock narrower than its subject converts ordinary code into a test failure at a distance from
its cause — see finding `S17-TEST-003`.

> The enforcer cache itself (`casbin_user_enforcer_map` / `casbin_user_policy_map`) is still global
> with no per-test reset, which is what made the above order-dependent. A fixture clearing it between
> tests would make the suite order-independent; that changes isolation semantics for every authz test,
> so it is a deliberate open item rather than an oversight.

### A `MagicMock` never ends a paging loop

`MagicMock.get(...)` returns a truthy child mock for **every** key, so a handler that pages on
`response.get('LastEvaluatedKey')` loops forever against an under-stubbed reader. `in`, by contrast,
is answered `False`, because `MagicMock.__contains__` defaults to false:

```python
m = MagicMock()
bool(m.get('LastEvaluatedKey'))     # True  -> the loop never terminates
'LastEvaluatedKey' in m             # False -> the loop ends
```

Two consequences, and both are load-bearing:

-   **Page on key PRESENCE, not on the value.** DynamoDB omits `LastEvaluatedKey` once the result set
    is exhausted, and its absence is the only end-of-set signal there is — a key that IS present does
    not promise more matching items (`Query`/`Scan` API reference: "If LastEvaluatedKey is not empty,
    it does not necessarily mean that there is more data in the result set"), because a
    `FilterExpression` is applied after the page has been read and can empty a page that still carries
    a key. So `if 'LastEvaluatedKey' not in response: break` is both the accurate contract and the form
    that stays finite under a stub. `handlers/authz/__init__.py` and
    `handlers/auth/apiKeyService.py` use it for exactly this reason.
-   **Stub every reader a paged handler can call, with a real dict.** A fixture that stubs `.scan` but
    not `.query` leaves the other path returning a bare mock. When a user-scoped listing moved from a
    scan to a GSI query, that fixture gap turned into a hang that ran the whole backend suite past
    600 s against a 167 s baseline — a timeout, not a failure, so it named no test.

#### An existence check fails the other way: an unread stub answers `True`

The same truthiness that hangs a paging loop makes an **existence** helper return a false positive on its
first read, and the two forms fail in opposite directions:

```python
m = MagicMock()
len(m.query().get('Items', []))     # 0     -> "no match"   (fails SAFE)
bool(m.query().get('Items'))        # True  -> "match found" (fails UNSAFE)
```

`MagicMock.__len__` defaults to `0` while `__bool__` defaults to `True`. So a check written as
`len(response.get('Items', [])) > 0` answers `False` against an under-stubbed reader, whereas
`common.dynamodb.query_has_match` — which stops at the first non-empty page via `if response.get('Items')`
— answers `True` after **one** read. A test asserting `assert flags['has_children'] is True` therefore
**passes having read nothing**, which is worse than an inconclusive failure: it retires the assertion.

This matters wherever a truncating existence check is converted to the shared helper, because the
conversion silently inverts what an unpatched table does to the test.

Two defences, and use both:

-   **Assert a read count or `Pager.assert_paged_to_exhaustion()` in-band on your own double.** That
    helper carries a read floor and raises `nothing read this pager`, which is what catches the
    unread-stub case rather than reporting success.
-   **Patch the object the function's `__globals__` actually resolves.** `patch.object(module, 'table')`
    is only effective when `function.__globals__ is module.__dict__`; load the same source file twice and
    the two module objects share a `__file__` while owning separate globals, so patching the second has
    no effect on a function defined in the first. Asserting that identity is a one-line harness check —
    see `tests/handlers/addon/garnetFramework/test_garnetIndexer_query_paging.py::TestTheStubsInThisFileAreActuallyRead`.

When a test must prove that a later page is reached, key the stub on `ExclusiveStartKey` rather than on
call order, and cap the number of reads it will serve. Keying on the cursor keeps the assertion at "the
cursor is threaded" instead of "exactly N reads happened", so an extra or repeated read does not break
the test; the cap turns a loop that never advances into a failure with a message instead of a hang.

#### Use the shared stubs in `tests/pagingStub.py`

Do not copy a private pager out of another test file — the shared helper is the one that carries these
guarantees, and a copy drifts from them silently. Import it as
`from backend.tests.pagingStub import BareMockReader, Pager, RoutedPager`.

| Helper                                     | What it is                                          | What it guarantees                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------------------------------ | --------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `Pager(*pages, name=..., max_reads=None)`  | A `query`/`scan` side effect serving scripted pages | Pages are keyed on `ExclusiveStartKey`, never on call index, so an extra, retried, or reordered read still resolves to the right page. Rejects the one sequence DynamoDB cannot produce: a page a LATER page continues from with no `LastEvaluatedKey` (the key is omitted only when the result set is exhausted, i.e. when there is no next page — and pages are keyed on that cursor, so such a page leaves the next unreachable). The LAST scripted page MAY carry a key: a filtered page returns zero Items and still pages on, and a loop with a bound of its own stops with a cursor outstanding. Raises if a loop resumes from a cursor it was never handed, and separately if it continues past the last scripted page. |
| `Pager.assert_paged_to_exhaustion()`       | The completeness assertion                          | Every cursor a later page answers was resumed from, stated over the SET of cursors — so it cannot pin a read count or a read order. Fails if nothing read the pager, so a single-page script cannot make it vacuous.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `Pager.resumed_from`                       | Every `ExclusiveStartKey` actually sent             | Lets a test assert "no continuation was needed" without counting calls.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `RoutedPager(on="IndexName", **pagers)`    | Independent page sequences on one table stub        | Two GSIs paged off the same table each get their own sequence, routed by a read kwarg instead of by call order.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `BareMockReader(name=..., max_reads=None)` | A reader whose every page is a bare `MagicMock`     | The shape that HANGS a value-form loop. A presence-form loop reads once and stops; the value form reads to the cap and raises with an explanation.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| `PagingLoopDidNotTerminate`                | The failure both readers raise                      | Derives from `BaseException` deliberately, because several of these loops sit in best-effort helpers that catch `Exception` and degrade quietly — an `Exception` would be swallowed and the hang would read as an ordinary degraded result.                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

`max_reads` defaults to 12, which is BELOW the page caps some loops carry of their own
(`MAX_ID_LOOKUP_PAGES`, `MAX_REFERENCING_WORKFLOW_PAGES`). A test that bounds the read count against
such a cap — "it stopped on the absent key, not by exhausting its pages" — must raise `max_reads`
above that cap, or the stub trips first and the bound can never fail: a vacuous assertion wearing a
bound's clothing.

The stubs' own contract — which sequences they accept, which they reject, and that each rejection can
actually fire — is covered by `tests/test_pagingStub.py`. Change a check in `pagingStub.py` and that
file is the one to run first: a stub that rejects legitimate behaviour makes correct code look broken,
which is how a real paging fix gets reverted.

#### Use the shared Stubber helper in `tests/vectorStub.py`

Vector-search code talks to two APIs that `moto` cannot serve: DynamoDB `SearchVectors` and Amazon Bedrock Runtime. `tests/vectorStub.py` wraps `botocore.stub.Stubber` for both — `stubbed_dynamodb(expected_calls)` and `stubbed_bedrock_runtime(expected_calls)` are context managers that yield a real botocore client with the scripted responses queued, so a test exercises request serialization against the live service model rather than a `MagicMock` that accepts anything. Write one Stubber contract test per vector operation the code performs; the helper's own checks are mutation-verified in `tests/test_vectorStub.py`, the same way `pagingStub.py` is.

Two rules follow from what the fakes can and cannot do:

-   **Never `create_table(VectorIndexes=…)` under moto.** moto's DynamoDB does not implement vector indexes; the call either raises on the unknown parameter or silently creates a table without the index, and the test then asserts against a shape the service would never produce. Use moto for plain DynamoDB, S3, SQS, SNS, SSM, and Step Functions plumbing and the Stubber helper for the vector and Bedrock calls.
-   **Bedrock is fakes only.** No test invokes a model; `stubbed_bedrock_runtime` and the house `_boto_client` fake are the only two doubles, and a handler's Bedrock error path is exercised by scripting the `ClientError` code (`AccessDeniedException`, `ThrottlingException`, `ValidationException`) into the stub.

The service-model floor that makes `SearchVectors` stubbable at all is pinned by `tests/common/test_vector_api_floor.py`, which fails loudly (never skips) when the installed botocore lacks the operation — so a dependency downgrade shows up as one clear failure rather than as a hundred `ParamValidationError`s.

The loop FORM is additionally guarded across the whole of `backend/backend` by
`tests/common/test_paging_key_presence_form.py`, which walks the tree rather than carrying a module
list. It fails on a new loop whose continuation decision reads the key's VALUE, and on a file that
assigns `ExclusiveStartKey` inside a loop without ever testing for the key's presence. Reading the
value to build a `NextToken` is not the defect and is not flagged; deciding whether to continue from
it is.

Two properties of that guard are load-bearing when you touch it:

-   **An exemption in `_KNOWN_REMAINING` names the FUNCTIONS it covers and how many sites it admits,
    never a bare file.** A file-wide exemption is a hole with no upper bound — a new value-form loop
    appended to the exempted module keeps the guard green while the same loop anywhere else turns it
    red, and the exempted module is the most paging-dense one in the backend. Both parts are upper
    bounds, so converting a site keeps the guard green; adding one anywhere in an exempt file does not.
-   **A read paged by the boto3 paginator is invisible to it by construction.** `paginator.paginate(…)`
    threads the cursor inside botocore, so there is no `LastEvaluatedKey` decision in the tree to
    inspect and neither the value-form check nor its structural converse says anything about such a
    read. Those need their own treatment — a `PaginationConfig` whose `MaxItems` is capped (Rule 15) —
    asserted per module beside that module's tests, as
    `tests/handlers/pipelines/test_pipelineService_paging.py` does for the two paginator-backed
    pipeline list reads.

### Parameter Store reads: `tests/ssmParametersStub.py`

`common/ssmParameters.py` (the bounded, cached single-parameter lookup) is a real module in tests: `tests/conftest.py` registers it at collection and the root `conftest.py` loads a fresh copy for every test, as it does `common/resourceNames.py`. A handler binds `get_parameter_value` when it is imported, so the helper state it reads (cache, back-off window, lazily built client) belongs to the copy that was registered then. A handler a test loads by path inside the test gets that test's fresh copy; a handler imported at collection shares one copy with every test in the process. So:

-   Give a by-path handler its own copy with `serve_parameters_from(module, client)`, or patch a collection-time handler's `get_parameter_value` with `load_ssm_parameters(client).get_parameter_value` through `patch.object`/`monkeypatch`. `client` is anything with `get_parameter(Name=...)`: a `MagicMock` or `ParameterStoreStub` (named values, scripted errors, a `fault` hook, the names of every call).
-   Drive the budget, cache and window with `FakeClock` and `install_clock(helper, clock, monkeypatch)`; a helper whose real clock meets a throttling stub sleeps up to `PARAMETER_READ_BUDGET_SECONDS`.
-   The EDH add-on's modules are imported at collection, and may each have bound a different copy: `tests/handlers/addon/edh/edhParameterStoreTestSupport.py` fakes Parameter Store behind every copy the loaded EDH modules read through (found from the functions they bound), and the EDH conftest resets each copy's state for every test. Use its `serve_parameters`, never a per-module SSM fake, and patch a copy's state with its `patch_globals` (`monkeypatch.setitem` on the globals dict), never `monkeypatch.setattr` on a wrapper object, whose undo can delete the module's names.
-   The OpenSearch indexers read their settings on first use: an indexer harness that calls the indexing functions directly calls `module.load_opensearch_settings()` after serving the stub.
-   Search, the indexers and `configService.py` resolve their deploy-time values through `common/deployTimeValues.py`, which the root `conftest.py` also loads fresh for every test, after resourceNames and ssmParameters. With no `VAMS_RESOURCE_PARAM_PREFIX` the resource names do not carry those keys, so the legacy reads are what a test sees: `serve_parameters_from()` binds a by-path handler's `resolve` / `resolve_together` to a private `common/deployTimeValues.py` copy reading the same helper copy, and `load_deploy_time_values(helper)` gives a collection-time handler one to patch in. To count a cold start's calls with the chunk parameters published, serve `tests/resourceNameChunksStub.py`'s `ChunkedParameterStore` (chunks, per-key and legacy parameters in one fake client) with `serve(monkeypatch, store)` before loading the handler.

### `xfail` is the ratchet for a test written before its fix

`xfail_strict = true` is set in `pytest.ini`, so a test marked `@pytest.mark.xfail(reason="FIX-### …")`
stays green while the defect exists and turns **red the moment the fix lands** — an XPASS is a failure
under strict mode, which forces whoever fixed it to delete the marker. That is how a test can be written
against a known defect without leaving the suite red, and without the marker rotting into a test that no
longer asserts anything.

The same setting is now configured for `tools/VamsCLI` (`pyproject.toml`) and the IsaacSim connector
(`tools/ExternalIntegrations/isaacsim_vams_integration/pytest.ini`). The Jest equivalent is
`it.failing`, which is strict by construction.

### `temporary` marks a test that pins one past change, not a durable rule

`@pytest.mark.temporary` (registered in `pytest.ini`) says the test exists to prove a specific change
landed — a deleted file, a removed test seam, a dead branch — rather than to hold a requirement in
place. Mark it when you write it and say what it pins:

```python
@pytest.mark.temporary  # pins the removal of the duplicated tag block in tagService.py
def test_the_duplicated_block_is_gone():
    ...
```

The marker exists because **a temporary test and a durable guardrail are indistinguishable by reading
them later.** Both scan source, both assert an absence, and both carry a docstring explaining why. At
release cleanup they are separated with `python -m pytest -m temporary -q --collect-only`, which only
works if the marker was applied up front.

Do **not** mark — and do not remove — a test whose forbidden construct is still writable, because that
guard can still fire for a good reason: a broader IAM wildcard, a `cdk-nag` suppression, a mutating
call from a read-only path, a validator regex that hardcodes a partition. Nor a positive/negative
**control** whose subject is deliberately a string that does not exist.

The shortcut "the forbidden literal appears nowhere in the source, so the test is spent" is **wrong** —
a forbid-forever guardrail also has zero occurrences, and that absence is the guard working. Full
criterion: root `CLAUDE.md` Rule 13.

### Add-on tests live with the add-on

An add-on's tests sit under `tests/handlers/addon/<add-on>/`, and its own test-suite rules (harness
modules, captured fixtures) live in that add-on's `CLAUDE.md`. An add-on that ships routes records, per
shipped permission template, the methods each template allows on them as `ROUTE_GRANTS` in
`tests/handlers/addon/<add-on>/addonRouteGrants.py`: `tests/handlers/auth/test_permission_templates_addon_routes.py`
merges every such file, refuses a route two sources decide, and evaluates each decision through the real
policy generation and Casbin evaluation.

---

### Bucket registration tests share one world and their contract fixtures

`tests/handlers/buckets/_world.py` builds the bucket registration routes over moto tables made from the CDK storage stack's definitions. Its `RuleEnforcer` decides by the rules a test states per object type and action, and answers a Tier 1 `api` probe with `api` unless a rule names it; its `service_object` decides the unaudited advisory checks. `call(event, allow_5xx=False)` fails a test on a 5xx it did not ask for, and `probe_record` / `probe_summary` read the probe-marked records an answer wrote. These files tie the bucket contract to the other stacks:

-   `tests/fixtures/bucketHistoryLines.json` is read by the web and CLI suites too: each `transitions` list with the history line it gives and each entry's step, which a backend suite asserts against `common/bucketRegistrations.transition_steps`.
-   `tests/fixtures/bucketAccessPolicySteps.json` holds the steps the access policy route answers for one registration and the AWS CLI commands the web page marks as code; the backend suite fails when a step is reworded without it, and the web suite reads its cases from it.
-   `tests/handlers/buckets/test_cli_refusal_fragments.py` holds the CLI's next-step fragments (`BUCKET_*_FRAGMENT` in `tools/VamsCLI/vamscli/constants.py`) and `tools/VamsCLI/tests/bucket_refusals.py`, the only copy of the API texts the CLI test fake uses, to the backend messages. A reworded message fails it until both follow.
-   `tests/models/test_openapi_bucket_registration_contract.py` holds the bucket enums and fields of `documentation/VAMS_API.yaml` to the code.

## Import Pattern in Tests

Tests import from the `backend.backend.*` path (the root `conftest.py` puts both `backend/` and `backend/backend/` on `sys.path`, so both forms resolve to the same modules — pick the explicit `backend.backend.*` form for clarity):

```python
from backend.backend.handlers.assets.assetService import lambda_handler
from backend.backend.models.assetsV3 import CreateAssetRequestModel
```

---

## Writing New Tests

```python
import pytest
from unittest.mock import MagicMock, patch
import json

@pytest.mark.unit
class TestYourHandler:
    """Tests for your handler"""

    def test_get_item_success(self):
        event = {
            'requestContext': {
                'http': {
                    'method': 'GET',
                    'path': '/items/test-item-id'
                }
            },
            'queryStringParameters': {},
            'headers': {
                'authorization': 'Bearer test-token'
            }
        }
        context = MagicMock()

        with patch('backend.backend.handlers.your.handler.your_table') as mock_table:
            mock_table.get_item.return_value = {
                'Item': {'itemId': 'test-item-id', 'name': 'Test'}
            }
            response = lambda_handler(event, context)

        assert response['statusCode'] == 200
        body = json.loads(response['body'])
        assert body['itemId'] == 'test-item-id'
```

### Event-Shape Coverage

Backend handlers run behind API Gateway REST API (v1), which shapes events differently from HTTP API v2 (see `backend/CLAUDE.md` Rule 16). Unit tests that hand-build a v2-shaped event will pass while the deployed handler crashes on the real REST-shaped event. When a handler reads `requestContext['http']`, `pathParameters`, or `queryStringParameters`, cover the REST-shaped event in tests — including `pathParameters: None` and `queryStringParameters: None` for the "no params" case.

---

## Per-Handler `conftest.py`

Create handler-specific `conftest.py` files for environment variables and mocks unique to that handler:

```python
# tests/your_domain/conftest.py
import os

os.environ['YOUR_SPECIFIC_TABLE'] = 'test-table'
os.environ['YOUR_SPECIFIC_BUCKET'] = 'test-bucket'
```

Handler-specific mocks (custom `patch` targets, fixtures for common event shapes) belong here as well, so each domain's tests remain self-contained.
