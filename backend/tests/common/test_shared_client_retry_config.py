# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""S2-BACKEND-155 -- adaptive retry configuration on the shared modules' AWS clients.

`backend/CLAUDE.md` Rule 6 requires `Config(retries={'max_attempts': 5, 'mode': 'adaptive'})` on
every module-level AWS client. The finding named four shared modules and only `common/resourceNames`
followed it; `customLogging/auditLogging`, `common/s3` and `common/dynamodb` built their clients
bare. `common/resourceNames` has since become a recorded departure: its SSM sweep runs during Lambda
init, so its client carries short timeouts and no botocore retries, and the sweep's own page loop
retries under a wall-clock budget (`DELIBERATE_DEPARTURES`).

What the missing config costs is not retry itself -- botocore's default `legacy` mode does retry a
`ThrottlingException` -- but the client-side rate limiting `adaptive` adds, which smooths a
sustained burst rather than a spike. These modules sit where that matters: the audit writer issues
`PutLogEvents` inside the request the caller is waiting on, `common/s3`'s client backs the
`head_object` in every extension/content-type validation, and `common/dynamodb`'s clients back
`get_asset_object_from_id`, which is on the Tier-2 authorization path.

Three angles, because each alone is defeatable:

* DECLARED form, by AST. botocore normalises the retries dict it is handed **in place** while
  building the client -- it pops `max_attempts` and writes `total_max_attempts` back into the
  caller's own dict -- so after import there is no `max_attempts` key left to compare against Rule
  6's wording. Only the source has it.
* PASSED to every constructor, by AST. A correct declaration that no `boto3.client(...)` receives
  governs nothing. `common/dynamodb` is the case this exists for: it binds two clients from one
  declaration, so configuring the resource and leaving the low-level client bare would satisfy the
  declaration check while leaving the paginating scans unconfigured.
* RESOLVED on the live object, which is what actually governs a call.

The real module is loaded **by file path**, not by import name. `backend/tests/mocks/common/s3.py`
shadows `common.s3` on the test `sys.path`, so `import common.s3` yields the mock and would assert
nothing about the shipped module. `conftest.py` loads by path for the same reason.

The resolved check covers `common/s3.py` only, and deliberately: loading `common/dynamodb.py` by
path executes its `from models.common import ...`, and `backend/tests/models/` is a package on the
test path, so `models` resolves to the test tree instead of the shipped one. Rather than mutate
`sys.modules` inside a shared session to force it, `common/dynamodb.py` is covered by the two AST
checks — the declaration is Rule 6's dict, and every one of its constructors receives it — and the
`s3c` case demonstrates end to end that botocore resolves that same pairing to
`adaptive`/`total_max_attempts: 6`. What is NOT covered for `dynamodb` is a botocore-side surprise
specific to the `dynamodb` service name, which is not a thing botocore does.

Rule 6 covers every AWS client in `backend/backend`, not only the shared modules, so the last three
classes assert it across the whole tree. Each states a different thing, and none of them is
implementable by importing the modules: 22 of the swept files resolve a resource name at module
level inside a `try:` that re-raises, `handlers/indexing/snsQueuing.py` indexes
`os.environ["SNS_TOPIC_ARN"]` the same way, and `backend/tests/mocks/` shadows five of them plus the
whole `handlers/authz` package. All three are pure AST over the source.

* NO client is built without a `config=` keyword (`TestTheWiderGapIsPinned`, bound at zero).
* Every `config=` value RESOLVES to Rule 6's dict, except a named list of deliberate departures.
  Presence alone governs nothing: passing an S3-shaped Config (SigV4, path addressing) to a DynamoDB
  resource satisfies a presence check while shipping S3 path-addressing on DynamoDB.
* The name a `config=` keyword refers to is BOUND, from `botocore.config`, before the line that uses
  it. A `config=retry_config` added without its import is a `NameError` at module import, which
  `python -m compileall` does not catch and which 500s every request from cold start.
"""

import ast
import importlib.util
import os
import sys

import pytest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))

# Shared modules Rule 6 covers, and the module-level attributes each binds a client to.
# `common/resourceNames.py` builds its SSM client lazily inside a function, so it has no
# module-level attribute to resolve. Every shared module is held to the constructor check; the
# declared-form check skips `common/resourceNames.py`, whose only client is the bounded sweep
# client listed in DELIBERATE_DEPARTURES (the resolution test below still holds it to that entry).
SHARED_MODULES = ["common/resourceNames.py", "common/s3.py", "common/dynamodb.py",
                  "customLogging/auditLogging.py"]
RULE_6_DECLARED_MODULES = [module for module in SHARED_MODULES if module != "common/resourceNames.py"]
RESOLVABLE_CLIENTS = [("common/s3.py", "s3c")]

RULE_6_RETRIES = {"max_attempts": 5, "mode": "adaptive"}

# Clients that deliberately receive something other than Rule 6's dict, keyed by the file and the
# `config=` expression as written. Each is a bounded or exactly-once client whose reason is recorded
# beside it in the source; a departure absent from here fails the resolution test.
DELIBERATE_DEPARTURES = {
    # The authorizer runs inside every request's latency budget, so its lazy table client takes
    # three attempts rather than five.
    ("common/auth/authorizerCore.py",
     "BotoConfig(retries={'max_attempts': 3, 'mode': 'adaptive'})"),
    # The authorizer's origin verification secret read: short timeouts and two retries, so a VPC
    # with no route to Secrets Manager falls back to the TCP peer inside the authorizer timeout.
    ("common/auth/originVerify.py", "retry_config"),
    # The listing continuation-token key read, once per Lambda process inside a listing request: short
    # connect/read timeouts in botocore's standard mode with two attempts, so a VPC with no route to
    # Secrets Manager answers the request with a 500 in seconds instead of holding it to the API timeout.
    ("common/pagingToken.py",
     "BotoConfig(connect_timeout=2, read_timeout=5, retries={'mode': 'standard', 'max_attempts': 2})"),
    # Best-effort EventBridge publishes on a hot ingestion path and on the job callback: bounded
    # connect/read timeouts so an unreachable endpoint fails fast instead of blocking the caller.
    ("handlers/indexing/sqsBucketSync.py",
     "BotoConfig(connect_timeout=3, read_timeout=5, retries={'max_attempts': 2})"),
    ("handlers/workflows/sfn/deadlineCloudJobCallback.py", "events_retry_config"),
    # The workflow.execution.completed publish on the end-state and error-handler lambdas is
    # best-effort too: bounded so an unreachable events endpoint cannot hold the terminal-status
    # write's lambda open.
    ("handlers/workflows/sfn/processWorkflowExecutionOutput.py", "events_retry_config"),
    ("handlers/workflows/sfn/handleExecutionError.py", "events_retry_config"),
    # The abort path publishes the same completion event after it writes the ABORTED status.
    ("handlers/workflows/executionService.py", "events_retry_config"),
    # An advisory trigger-save lookup, bounded so an unreachable table cannot hold the save open.
    ("handlers/workflows/workflowTriggerService.py", "lookup_retry_config"),
    # The architecture lookups of an AMI recipe save fail open, bounded so an unreachable endpoint
    # cannot hold the save past the API's deadline.
    ("handlers/addon/edh/common/edhImageBuilder.py", "lookup_retry_config"),
    # The executeWorkflowV2 Invoke is not idempotent: a retry would launch a duplicate execution.
    ("handlers/workflows/sfn/workflowTriggerDispatch.py", "invoke_config"),
    # The same executeWorkflowV2 Invoke, issued per reindex launch message.
    ("handlers/osVectorSearch/systemWorkflowLauncher.py", "invoke_config"),
    # The same executeWorkflowV2 Invoke, issued per catalog launch message (not idempotent).
    ("handlers/addon/assetDataCatalog/catalogLauncher.py", "invoke_config"),
    # The catalog query job kind's launch invoke, one attempt: a botocore retry after a read timeout could race the
    # first start of the same query id (the query function answers a repeat of a finished start with that query).
    ("handlers/addon/assetDataCatalog/dataCatalogQueryJobKind.py", "_launch_config()"),
    # The file subscriber's prune invoke waits for the callee's run and delivers once per attempt: the queue
    # redelivers a failed record, and a botocore retry after a read timeout would start a second prune beside the
    # first. Its read timeout is 910 s, above the prune function's 900 s (a test below pins both).
    ("handlers/addon/assetDataCatalog/assetDataCatalogFileSync.py", "invoke_config"),
    # Asset sync's abort invoke (synchronous, answers inside the API's 29 s) and its prune invoke (asynchronous) make one
    # attempt: the queue redelivers a failed record and both callees are idempotent. Read timeout 120 s.
    ("handlers/addon/assetDataCatalog/assetDataCatalogAssetSync.py", "invoke_config"),
    # The reconcile sweep's prune and execution-details invokes make one attempt: both callees are idempotent, a
    # failed call leaves its entry for the next pass, and a botocore retry after a read timeout would start a second
    # prune beside the first. Its read timeout is 910 s, above the prune function's 900 s.
    ("handlers/addon/assetDataCatalog/assetDataCatalogReconcileSweep.py", "invoke_config"),
    # The query lifecycle handler answers inside the API's 29 s, so no client may wait for the SDK's 60 s timeouts
    # or five adaptive attempts. Its Athena clients make one attempt with short timeouts (the handler repeats a lost
    # start itself, under the same client token, and answers an Athena TooManyRequestsException as the 429 it is),
    # and its DynamoDB and Glue clients make two attempts with short timeouts. The sum of the worst cases is held
    # under the limit by test_dataCatalogQueryService_round2.py.
    ("handlers/addon/assetDataCatalog/dataCatalogQueryService.py", "_athena_read_config"),
    ("handlers/addon/assetDataCatalog/dataCatalogQueryService.py", "_athena_start_config"),
    ("handlers/addon/assetDataCatalog/dataCatalogQueryService.py", "_dependency_config"),
    # The reindexer's asynchronous self-invoke re-queues from a cursor; a retried duplicate would enqueue
    # the same files twice.
    ("handlers/osVectorSearch/vectorReindexer.py", "invoke_config"),
    # The natural-language search's query embedding: bounded connect/read timeouts over three attempts,
    # so a hung Amazon Bedrock call fails inside the API Gateway integration timeout and answers 503.
    ("handlers/osVectorSearch/vectorSearchService.py", "BEDROCK_QUERY_CONFIG"),
    # The output step's file completion and metadata service RequestResponse invokes are not safe
    # to repeat: a botocore retry after its read timeout sent a running completion again (#1205).
    ("handlers/workflows/sfn/processWorkflowExecutionOutput.py", "invoke_config"),
    # The zip service's launch of the zipArchive workflow is not idempotent: a retry would start a
    # second run the job row never records (#1125 D8). Its abort and details read share the client.
    ("handlers/assets/zipDownloadService.py", "invoke_config"),
    # The final single-request copy of an upload or workflow output is not safe to repeat: Amazon S3
    # can store the version and still answer 503 SlowDown, and an SDK retry stores a second one. Its own
    # loop retries after checking whether the failed attempt landed (#1848).
    ("common/s3.py", "S3_ASSET_SINGLE_ATTEMPT_CLIENT_CONFIG"),
    # One apiKeyService Invoke per EDH session key: a retried create would mint a second key that no
    # session row names, so the single attempt is bounded by its own timeouts instead.
    ("handlers/addon/edh/common/edhSessionBootstrap.py", "cross_call_config"),
    # The asset buckets table populator's stack status read decides whether a deploy is a rollback; a
    # throttled DescribeStacks would run the forward overlap check on a rollback, so it gets ten attempts.
    ("handlers/buckets/crPopulateS3AssetBucketsTable.py", "CLOUDFORMATION_CLIENT_CONFIG"),
    # The EDH client's fire-and-forget Invoke of the root key sync runs inside the caller's EDH budget;
    # one short attempt, since a lost request is made again on the next rejected credential.
    ("handlers/addon/edh/common/edhRootKeySyncTrigger.py", "_LAMBDA_CLIENT_CONFIG"),
    # The root key sync's clients: bounded timeouts and two attempts, so every run logs its outcome inside
    # the function's timeout instead of hanging on one unreachable endpoint until Lambda stops it.
    ("handlers/addon/edh/edhRootKeySync.py", "sync_client_config"),
    # Best-effort Location Service key lookup on the /secure-config path: bounded so a VPC with no
    # route to the service degrades to an empty map URL inside the API Gateway integration timeout.
    ("handlers/config/configService.py", "geo_lookup_config"),
    # The audit flush client writes a request's buffered audit records before the response: bounded
    # timeouts and three attempts under the flush deadline; a record it cannot confirm goes to the
    # function log as an undelivered record instead of holding the response.
    ("customLogging/auditLogging.py", "flush_client_config"),
    # The Miris viewer-key route answers inside API Gateway's 29 s limit: its key-table write and
    # Integration Key read take short timeouts and two attempts so the request deadline holds.
    ("handlers/addon/miris/mintViewerKey.py", "key_table_config"),
    # Its file check (buckets table, one HeadObject of the file) runs before any Miris call, with the
    # same short timeouts and two attempts.
    ("handlers/addon/miris/mintViewerKey.py", "file_check_config"),
    ("handlers/addon/miris/mirisIntegration.py", "_secrets_config"),
    # The Miris status route's staleness reads (buckets table, manifest, listing) take the same short
    # timeouts and two attempts, through a Region-routing S3 client built with that override.
    ("handlers/addon/miris/getAssetStatus.py", "staleness_call_config"),
    ("common/s3.py", "self._bounded_config"),
    # The resource-name sweep runs during Lambda init, which has a 10-second limit: short timeouts and
    # no botocore retries, because the sweep's page loop retries under its own SWEEP_BUDGET_SECONDS and
    # a botocore back-off sleep would run past it.
    ("common/resourceNames.py", "sweep_client_config"),
    # The single-parameter lookup (search, the indexers, the secure-config handler) runs inside an API
    # request or a batch: short timeouts and no botocore retries, because its read loop retries under
    # PARAMETER_READ_BUDGET_SECONDS and a botocore back-off sleep would run past it (#1820).
    ("common/ssmParameters.py", "parameter_client_config"),
}

# Where a Parameter Store client may be built and a Parameter Store operation called (#1820). Every other module
# reads resource names through common/resourceNames.py, the deploy-time values through common/deployTimeValues.py and
# any other parameter through common/ssmParameters.py, so no handler builds an SSM client with Rule 6's five adaptive
# attempts, which wait out about 30 s under throttling, and none calls Parameter Store on a client of its own or one
# passed to it. The shared lookups only read; the modules below each keep an exception, with its reason.
SSM_CLIENT_MODULES = {"common/resourceNames.py", "common/ssmParameters.py"}
# Every Parameter Store operation of the Systems Manager client, as boto3 names it.
PARAMETER_STORE_OPERATIONS = frozenset({
    "get_parameter", "get_parameters", "get_parameters_by_path", "put_parameter", "delete_parameter",
    "delete_parameters", "describe_parameters", "get_parameter_history", "label_parameter_version",
    "unlabel_parameter_version",
})
# Deploy-time custom resources that build their own SSM client: the module -> (the Parameter Store operations it may
# call, why).
PARAMETER_STORE_DEPLOY_TIME_MODULES = {
    "handlers/indexing/crReindexer.py": (
        frozenset({"get_parameter"}),
        "deploy-time custom resource (15-minute function, also run by direct invoke and the local reindex utility) "
        "that reads the values the schema-deploy resource has just written, so it neither caches nor gives up early"),
    "handlers/indexing/crAssetLocationIndexMarker.py": (
        frozenset({"put_parameter", "delete_parameter"}),
        "deploy-time custom resource that writes and deletes the location index marker; the shared lookups only "
        "read"),
}
# Modules that build a Systems Manager client for operations other than Parameter Store: the module -> (the Systems
# Manager operations it calls, why). They call no Parameter Store operation; a parameter they need is read through
# common.ssmParameters.
SYSTEMS_MANAGER_CLIENT_MODULES = {
    "handlers/addon/edh/edhRootKeySync.py": (
        frozenset({"describe_document", "get_document", "send_command", "get_command_invocation"}),
        "Run Command on the EDH controller and the checks of its document; the controller's instance id is read "
        "through common.ssmParameters"),
}
# The trees the Parameter Store walk covers beside backend/backend: the pipelines (their tests excluded) and the
# backend add-ons. Neither can import common.ssmParameters, so a Parameter Store call there has no allowance: it is a
# finding to decide on, not an entry to add.
REPO_ROOT = os.path.abspath(os.path.join(BACKEND, "..", ".."))
OTHER_PARAMETER_STORE_TREES = ("backendPipelines", "backendAddons")


def _parse(relative_path):
    with open(os.path.join(BACKEND, *relative_path.split("/")), encoding="utf-8") as handle:
        return ast.parse(handle.read())


def _declared_retries(relative_path):
    """The `retries={...}` dict as written in the module, or None if there is no declaration."""
    for node in ast.walk(_parse(relative_path)):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None)
        if name != "Config":
            continue
        for keyword in node.keywords:
            if keyword.arg == "retries" and isinstance(keyword.value, ast.Dict):
                return {
                    key.value: value.value
                    for key, value in zip(keyword.value.keys, keyword.value.values)
                    if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)
                }
    return None


def _boto3_calls(tree):
    """Every `boto3.client(...)` / `boto3.resource(...)` call, as (service, keyword names, line)."""
    calls = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in ("client", "resource")):
            continue
        if not (isinstance(func.value, ast.Name) and func.value.id == "boto3"):
            continue
        service = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
        calls.append((service, {keyword.arg for keyword in node.keywords}, node.lineno))
    return calls


def _builds_a_session(node):
    """`boto3.Session()` or `boto3.session.Session()` -- the receiver shape `_boto3_calls` misses."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    if node.func.attr != "Session":
        return False
    owner = node.func.value
    if isinstance(owner, ast.Name):
        return owner.id == "boto3"
    return (isinstance(owner, ast.Attribute) and owner.attr == "session"
            and isinstance(owner.value, ast.Name) and owner.value.id == "boto3")


def _load_by_path(module_name, relative_path):
    """Execute the shipped module from disk, bypassing whatever `sys.path` resolves its name to."""
    if BACKEND not in sys.path:
        # The module's own `from common... import` lines still resolve by name.
        sys.path.insert(0, BACKEND)
    spec = importlib.util.spec_from_file_location(
        module_name, os.path.join(BACKEND, *relative_path.split("/")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _resolved_retries(client):
    """The retries dict botocore resolved, for a client or a resource."""
    config = getattr(getattr(client, "meta", None), "config", None)
    if config is not None and hasattr(config, "retries"):
        return config.retries or {}
    return client.meta.client.meta.config.retries or {}


def _source_files():
    """Every parseable module under `backend/backend`, as (relative path, tree)."""
    for directory, _, filenames in os.walk(BACKEND):
        if "__pycache__" in directory:
            continue
        for filename in sorted(filenames):
            if not filename.endswith(".py"):
                continue
            path = os.path.join(directory, filename)
            try:
                with open(path, encoding="utf-8") as handle:
                    tree = ast.parse(handle.read())
            except (SyntaxError, UnicodeDecodeError):
                continue
            yield os.path.relpath(path, BACKEND).replace(os.sep, "/"), tree


def _config_symbols(tree):
    """The names this module binds to `botocore.config.Config`, alias included."""
    symbols = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "botocore.config":
            symbols.update(alias.asname or alias.name for alias in node.names
                           if alias.name == "Config")
    return symbols


def _constant_dict(node):
    if not isinstance(node, ast.Dict):
        return None
    return {key.value: value.value for key, value in zip(node.keys, node.values)
            if isinstance(key, ast.Constant) and isinstance(value, ast.Constant)}


def _module_config_bindings(tree):
    """Module-level `name = Config(...)` assignments, as name -> (line, retries dict or None)."""
    symbols = _config_symbols(tree)
    bindings = {}
    for statement in tree.body:
        if not (isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Call)
                and len(statement.targets) == 1 and isinstance(statement.targets[0], ast.Name)):
            continue
        callee = statement.value.func
        if not (isinstance(callee, ast.Name) and callee.id in symbols):
            continue
        retries = None
        for keyword in statement.value.keywords:
            if keyword.arg == "retries":
                retries = _constant_dict(keyword.value)
        bindings[statement.targets[0].id] = (statement.lineno, retries)
    return bindings


def _sibling_imports(relative_path, tree):
    """`from . import x` bindings, as name -> the sibling module's relative path."""
    package = relative_path.rsplit("/", 1)[0] if "/" in relative_path else ""
    siblings = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
            for alias in node.names:
                name = alias.asname or alias.name
                siblings[name] = f"{package}/{alias.name}.py" if package else f"{alias.name}.py"
    return siblings


def _client_sites(tree):
    """Every `boto3.client(...)` / `boto3.resource(...)`, as (line, service, config value node)."""
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if not (isinstance(callee, ast.Attribute) and callee.attr in ("client", "resource")):
            continue
        if not (isinstance(callee.value, ast.Name) and callee.value.id == "boto3"):
            continue
        service = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
        config = next((keyword.value for keyword in node.keywords if keyword.arg == "config"), None)
        sites.append((node.lineno, service, config))
    return sites


_SIBLING_BINDINGS = {}


def _site_retries(relative_path, tree, config):
    """The retries dict the `config=` value carries, or None when it cannot be resolved.

    Resolves the three forms the codebase uses: an inline `Config(...)`, a module-level name, and a
    one-hop `sibling._retry_config` reached through a `from . import sibling`.
    """
    if isinstance(config, ast.Call):
        callee = config.func
        if isinstance(callee, ast.Name) and callee.id in _config_symbols(tree):
            for keyword in config.keywords:
                if keyword.arg == "retries":
                    return _constant_dict(keyword.value)
        return None
    if isinstance(config, ast.Name):
        binding = _module_config_bindings(tree).get(config.id)
        return binding[1] if binding else None
    if isinstance(config, ast.Attribute) and isinstance(config.value, ast.Name):
        sibling = _sibling_imports(relative_path, tree).get(config.value.id)
        if sibling is None:
            return None
        if sibling not in _SIBLING_BINDINGS:
            path = os.path.join(BACKEND, *sibling.split("/"))
            if not os.path.exists(path):
                _SIBLING_BINDINGS[sibling] = {}
            else:
                with open(path, encoding="utf-8") as handle:
                    _SIBLING_BINDINGS[sibling] = _module_config_bindings(ast.parse(handle.read()))
        binding = _SIBLING_BINDINGS[sibling].get(config.attr)
        return binding[1] if binding else None
    return None


class TestDeclaredForm:
    @pytest.mark.parametrize("relative_path", RULE_6_DECLARED_MODULES)
    def test_the_module_declares_the_rule_6_retry_config(self, relative_path):
        declared = _declared_retries(relative_path)
        assert declared is not None, (
            f"{relative_path} declares no `Config(retries={{...}})`; Rule 6 requires one for its "
            f"AWS client")
        assert declared == {"max_attempts": 5, "mode": "adaptive"}, (
            f"{relative_path} declares retries={declared}, not the "
            f"{{'max_attempts': 5, 'mode': 'adaptive'}} Rule 6 requires")

    @pytest.mark.parametrize("relative_path", SHARED_MODULES)
    def test_every_client_the_module_builds_is_handed_a_config(self, relative_path):
        bare = [(service, line) for service, keywords, line in _boto3_calls(_parse(relative_path))
                if "config" not in keywords]
        assert bare == [], (
            f"{relative_path} builds client(s) {bare} (service, line) without `config=`, so the "
            f"module's retry_config does not apply to them")


class TestResolvedOnTheLiveClient:
    """What botocore resolved, which is what governs a call."""

    @pytest.mark.parametrize("relative_path,attribute", RESOLVABLE_CLIENTS)
    def test_the_client_resolves_adaptive_mode_and_six_attempts(self, relative_path, attribute):
        module = _load_by_path(
            "_shipped_" + relative_path.replace("/", "_")[:-3], relative_path)
        retries = _resolved_retries(getattr(module, attribute))
        assert retries.get("mode") == "adaptive", (
            f"{relative_path}:{attribute} resolves retry mode {retries.get('mode')!r}; Rule 6 "
            f"requires 'adaptive', which is what adds client-side rate limiting under a sustained "
            f"burst")
        assert retries.get("total_max_attempts") == 6, (
            f"{relative_path}:{attribute} allows {retries.get('total_max_attempts')} total "
            f"attempts, not the 6 that max_attempts=5 resolves to")

    def test_the_shipped_module_is_loaded_not_its_mock(self):
        """Positive control for the loader.

        `tests/mocks/common/s3.py` shadows `common.s3` on the test sys.path. If this suite ever
        started asserting against the mock, every assertion above would be about a test double.
        """
        module = _load_by_path("_shipped_control_s3", "common/s3.py")
        assert module.__file__.replace("\\", "/").endswith("backend/backend/common/s3.py"), (
            f"loaded {module.__file__} rather than the shipped common/s3.py")
        assert hasattr(module, "S3_VERSIONS_PAGE_SIZE"), (
            "the loaded module lacks S3_VERSIONS_PAGE_SIZE, which only the shipped module defines")


class TestEveryConfigResolvesToRule6:
    """What a `config=` keyword actually carries, across the whole of `backend/backend`.

    The ratchet below is presence-only, so it cannot tell a Rule 6 config from any other one. This
    class resolves the value: an inline `Config(...)`, a module-level name, or a one-hop
    `sibling._retry_config`. The departures live in `DELIBERATE_DEPARTURES`, keyed by the expression
    as written, so a new one has to be added there rather than tolerated by omission.
    """

    def test_no_client_receives_a_config_that_is_not_rule_6(self):
        surveyed, unexplained = set(), set()
        for relative_path, tree in _source_files():
            for line, service, config in _client_sites(tree):
                if config is None:
                    continue                        # the ratchet below owns the bare case
                surveyed.add((relative_path, line, service))
                if _site_retries(relative_path, tree, config) == RULE_6_RETRIES:
                    continue
                if (relative_path, ast.unparse(config)) in DELIBERATE_DEPARTURES:
                    continue
                unexplained.add((relative_path, line, service, ast.unparse(config)))
        assert surveyed, (
            "the walker found no configured AWS client anywhere in backend/backend, so the "
            "assertion below would pass having resolved nothing")
        assert unexplained == set(), (
            f"{len(unexplained)} client(s) receive a config that is not Rule 6's "
            f"{RULE_6_RETRIES} and are not in DELIBERATE_DEPARTURES: {sorted(unexplained)}")

    def test_every_deliberate_departure_still_names_a_real_client(self):
        """Anti-rot for the list above, without pinning the departures in place.

        Asserting the departures are still non-Rule-6 would turn TIGHTENING one into a failure. This
        asserts only that each entry still describes a `config=` expression that exists, so a
        removed or renamed client turns the stale entry red.
        """
        written = set()
        for relative_path, tree in _source_files():
            for _, _, config in _client_sites(tree):
                if config is not None:
                    written.add((relative_path, ast.unparse(config)))
        assert written, "no `config=` expression was collected, so the check below is vacuous"
        assert DELIBERATE_DEPARTURES <= written, (
            f"DELIBERATE_DEPARTURES names client config(s) that no longer exist: "
            f"{sorted(DELIBERATE_DEPARTURES - written)}")


class TestTheConfigNameIsBoundBeforeItIsUsed:
    """The cold-start `NameError` class, which no import-based check in this suite can reach.

    `config=retry_config` written without `from botocore.config import Config`, or with the
    declaration placed BELOW the client it configures, raises at module import: every request to
    that Lambda returns 500 from the first invocation, and `python -m compileall` is silent about
    it. Both are decidable from the source.
    """

    def test_every_config_name_has_a_module_level_config_binding(self):
        surveyed, unbound = set(), set()
        for relative_path, tree in _source_files():
            bindings = _module_config_bindings(tree)
            for line, service, config in _client_sites(tree):
                if not isinstance(config, ast.Name):
                    continue
                surveyed.add((relative_path, line, service))
                if config.id not in bindings:
                    unbound.add((relative_path, line, config.id))
        assert surveyed, "no client passes `config=<name>`, so nothing was resolved"
        assert unbound == set(), (
            f"a `config=` name is not bound to a module-level `Config(...)` built from a symbol "
            f"imported from botocore.config, so the module raises NameError on import: "
            f"{sorted(unbound)}")

    def test_no_config_declaration_sits_below_the_client_it_configures(self):
        surveyed, late = set(), set()
        for relative_path, tree in _source_files():
            bindings = _module_config_bindings(tree)
            for line, service, config in _client_sites(tree):
                if not (isinstance(config, ast.Name) and config.id in bindings):
                    continue
                surveyed.add((relative_path, line, service))
                declared_at = bindings[config.id][0]
                if declared_at > line:
                    late.add((relative_path, config.id, declared_at, line))
        assert surveyed, "no resolvable `config=<name>` was found, so no ordering was checked"
        assert late == set(), (
            f"a Config declaration follows the client it is passed to, which is a NameError at "
            f"module import: {sorted(late)}")


class TestTheWiderGapIsPinned:
    """No AWS client in `backend/backend` is built without a `config=` keyword."""

    # Measured across backend/backend: 176 `boto3.client(...)`/`boto3.resource(...)` call sites, all
    # of them handed a `config=`. The bound is zero rather than a tolerance because Rule 6 admits no
    # exception for the keyword itself -- what the config CONTAINS is where the deliberate
    # departures live, and TestEveryConfigResolvesToRule6 owns those. A new bare client turns this
    # red naming its file.
    #
    # The bound covers `backend/backend` only, so a green run here is not "no bare client anywhere".
    # `backendPipelines/` is held to the same rule by its own ratchet,
    # `tests/common/workflows/test_pipeline_boto_clients_configured.py` -- which also covers the
    # receiver shapes this file's walker does not see (below).
    MAX_UNCONFIGURED = 0

    def test_no_shared_module_is_among_the_unconfigured(self):
        bare = self._unconfigured()
        shared = [path for path in bare if path.startswith(("common/", "customLogging/"))]
        assert shared == [], f"a shared module regressed to a bare AWS client: {shared}"

    def test_the_handler_gap_has_not_grown(self):
        bare = self._unconfigured()
        assert len(bare) <= self.MAX_UNCONFIGURED, (
            f"{len(bare)} module-level clients omit `config=`, above the pinned "
            f"{self.MAX_UNCONFIGURED}. A new AWS client needs `config=retry_config` per "
            f"backend/CLAUDE.md Rule 6. Full list: {bare}")

    def test_the_walker_can_still_see_a_bare_client(self):
        """Negative control for a bound of zero, which otherwise passes if `_boto3_calls` stops
        matching. Feeds the walker a module that IS bare and asserts it is reported."""
        tree = ast.parse("import boto3\nsns = boto3.client('sns')\n")
        bare = [service for statement in tree.body
                for service, keywords, _ in _boto3_calls(ast.Module(body=[statement],
                                                                    type_ignores=[]))
                if "config" not in keywords]
        assert bare == ["sns"], (
            f"the walker reported {bare} for a module with one bare `boto3.client('sns')`, so a "
            f"count of zero over the real tree proves nothing")

    def test_no_client_is_built_off_a_session_where_the_walker_cannot_see_it(self):
        """The walker matches a literal `boto3.` receiver, so `session.client(...)` is invisible to it.

        `backend/backend` builds no client that way today -- the three `boto3.Session()` calls in the
        indexers and search take credentials only -- so the bound above is honest. This states the
        precondition rather than leaving it as an accident: a client built off a session would be
        silently exempt from every assertion in this class, which is worse than an uncovered file
        because the count would still read zero.

        `backendPipelines` had exactly that escape (`kubernetes_utils.py`, a bare
        `session.client('sts')`), which is why its ratchet resolves session receivers.
        """
        offenders = []
        examined = 0
        for relative_path, tree in _source_files():
            examined += 1
            sessions = {
                target.id
                for node in ast.walk(tree)
                if isinstance(node, ast.Assign)
                for target in node.targets
                if isinstance(target, ast.Name) and _builds_a_session(node.value)
            }
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                if node.func.attr not in ("client", "resource"):
                    continue
                owner = node.func.value
                reached = (isinstance(owner, ast.Name) and owner.id in sessions) \
                    or _builds_a_session(owner)
                if reached:
                    offenders.append(f"{relative_path}:{node.lineno}")

        assert examined >= 100, (
            f"only {examined} source files walked; an empty offender list would prove nothing")
        assert offenders == [], (
            "these clients are built off a boto3 Session, which this file's walker does not match -- "
            "so they are exempt from the `config=` bound without appearing in it. Either pass "
            "`config=retry_config` and widen `_boto3_calls`/`_client_sites` to resolve session "
            "receivers (see tests/common/workflows/test_pipeline_boto_clients_configured.py), or "
            "build the client from the module directly:\n  " + "\n  ".join(offenders))

    def test_the_session_detector_fires_on_both_session_spellings(self):
        """Control for the empty set above. `backend/backend` has no session-built client, so the
        assertion is satisfied equally by "none exist" and by a detector that matches nothing."""
        sample = ast.parse(
            "import boto3\n"
            "s1 = boto3.Session()\n"
            "s2 = boto3.session.Session()\n"
            "creds = boto3.Session().get_credentials()\n"   # NOT a client -- must not be flagged
        )
        assigns = [node.value for node in sample.body if isinstance(node, ast.Assign)]
        assert _builds_a_session(assigns[0]) is True, "boto3.Session() not recognised"
        assert _builds_a_session(assigns[1]) is True, "boto3.session.Session() not recognised"
        # The credentials call is a Session construction too; what keeps it out of the offender list
        # is that `.get_credentials` is not in ("client", "resource"), which the rule above checks.
        creds_call = assigns[2]
        assert isinstance(creds_call.func, ast.Attribute)
        assert creds_call.func.attr == "get_credentials"
        assert _builds_a_session(creds_call) is False

    @staticmethod
    def _unconfigured():
        bare = []
        for directory, _, filenames in os.walk(BACKEND):
            if "__pycache__" in directory:
                continue
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                path = os.path.join(directory, filename)
                relative = os.path.relpath(path, BACKEND).replace(os.sep, "/")
                try:
                    with open(path, encoding="utf-8") as handle:
                        tree = ast.parse(handle.read())
                except (SyntaxError, UnicodeDecodeError):
                    continue
                for statement in tree.body:
                    for service, keywords, _ in _boto3_calls(ast.Module(body=[statement],
                                                                        type_ignores=[])):
                        if "config" not in keywords:
                            bare.append(relative)
        return sorted(bare)


def _parameter_store_sources():
    """Every parseable module the Parameter Store walk covers, as (label, tree): backend/backend by its path under
    it (as the rest of this file names modules), and every ``.py`` under OTHER_PARAMETER_STORE_TREES outside a
    ``tests`` directory, by its path from the repository root."""
    yield from _source_files()
    for top in OTHER_PARAMETER_STORE_TREES:
        root = os.path.join(REPO_ROOT, top)
        for directory, subdirectories, filenames in os.walk(root):
            subdirectories[:] = sorted(d for d in subdirectories
                                       if d not in ("tests", "__pycache__", "node_modules", "cdk.out")
                                       and not d.startswith("."))
            for filename in sorted(filenames):
                if not filename.endswith(".py"):
                    continue
                path = os.path.join(directory, filename)
                try:
                    with open(path, encoding="utf-8") as handle:
                        tree = ast.parse(handle.read())
                except (SyntaxError, UnicodeDecodeError):
                    continue
                yield os.path.relpath(path, REPO_ROOT).replace(os.sep, "/"), tree


def _operation_calls(tree, operations):
    """Every call of one of ``operations`` as a method, on any receiver (a name, an attribute such as ``ctx.ssm``,
    or a call result such as ``boto3.client(name)``), as (line, operation, receiver as written)."""
    calls = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in operations):
            calls.append((node.lineno, node.func.attr, ast.unparse(node.func.value)))
    return calls


def _ssm_client_builders(sources):
    return {label for label, tree in sources for _, service, _ in _client_sites(tree) if service == "ssm"}


class TestParameterStoreReadsAreBounded:
    """No handler builds its own Parameter Store client or calls Parameter Store outside the shared lookups (#1820).

    Search, both OpenSearch indexers, the secure-config handler, the workflow output step and the EDH Workstations
    add-on (its capacity reservation zone check, AMI recipe parent images, workstation session web URL and root key
    sync controller lookup) built one with Rule 6's dict or read Parameter Store on a client passed to them, so a
    throttled read waited out five adaptive retries: search failed after about 30 s, the web app's start waited 19
    s, the file indexer's init timed out, and the output step failed 3 of 1,000 runs on its copy-engine name. They
    now read through common/resourceNames.py, common/deployTimeValues.py and common/ssmParameters.py, whose clients
    are the bounded departures above.

    Two angles, both pure AST over the source: where an ``ssm`` client is built, and where a Parameter Store
    operation is called on any receiver, which also sees a call on a client passed in (``ctx.ssm.get_parameter``) or
    built inline. The walk covers backend/backend (core, add-on and custom lanes), backendPipelines/ outside its
    tests, and backendAddons/. Not seen: an operation reached by name (``getattr(client, "get_parameter")``) or a
    client built off a boto3 Session, which TestTheWiderGapIsPinned keeps out of backend/backend.
    """

    MOVED = ("handlers/osSemanticSearch/search.py", "handlers/osSemanticSearch/osAssetIndexer.py",
             "handlers/osSemanticSearch/osFileIndexer.py", "handlers/config/configService.py",
             "handlers/workflows/sfn/processWorkflowExecutionOutput.py",
             "handlers/addon/edh/common/edhCapacityReservations.py", "handlers/addon/edh/common/edhImageBuilder.py",
             "handlers/addon/edh/common/edhSessionBootstrap.py", "handlers/addon/edh/common/edhAmiRecipes.py")

    @pytest.fixture(scope="class")
    def sources(self):
        return list(_parameter_store_sources())

    def test_the_walk_covers_every_tree(self, sources):
        labels = [label for label, _ in sources]
        assert sum(1 for label in labels if not label.startswith(OTHER_PARAMETER_STORE_TREES)) >= 100
        for top in OTHER_PARAMETER_STORE_TREES:
            assert os.path.isdir(os.path.join(REPO_ROOT, top)), f"{top}/ is gone, so the walk no longer covers it"
        # backendAddons/ holds recipe bundles and no Python today; the pipelines hold hundreds of modules.
        assert any(label.startswith("backendPipelines/") for label in labels), "the walk read no pipeline module"
        assert not any("/tests/" in label for label in labels if label.startswith("backendPipelines/"))

    def test_only_the_listed_modules_build_an_ssm_client(self, sources):
        building = _ssm_client_builders(sources)
        assert SSM_CLIENT_MODULES <= building, "a shared lookup no longer builds its client, so this proves nothing"
        allowed = SSM_CLIENT_MODULES | set(PARAMETER_STORE_DEPLOY_TIME_MODULES) | set(SYSTEMS_MANAGER_CLIENT_MODULES)
        unexpected = building - allowed
        assert unexpected == set(), (
            f"{sorted(unexpected)} build their own SSM client. Read resource names with "
            f"common.resourceNames.get_resource_name(), deploy-time values with common.deployTimeValues.resolve() "
            f"and other parameters with common.ssmParameters.get_parameter_value() or read_parameter_value()")

    def test_no_parameter_store_call_outside_the_shared_lookups(self, sources):
        surveyed, unexplained = 0, []
        for label, tree in sources:
            for line, operation, receiver in _operation_calls(tree, PARAMETER_STORE_OPERATIONS):
                surveyed += 1
                if label in SSM_CLIENT_MODULES:
                    continue
                allowance = PARAMETER_STORE_DEPLOY_TIME_MODULES.get(label)
                if allowance is not None and operation in allowance[0]:
                    continue
                unexplained.append("{}:{} {}.{}()".format(label, line, receiver, operation))
        assert surveyed, "the walker found no Parameter Store call at all, not even in the shared lookups"
        assert unexplained == [], (
            "these call Parameter Store outside common/resourceNames.py and common/ssmParameters.py. Read the value "
            "through common.ssmParameters (or common.resourceNames / common.deployTimeValues):\n  "
            + "\n  ".join(unexplained))

    @pytest.mark.parametrize("relative_path", sorted(SYSTEMS_MANAGER_CLIENT_MODULES))
    def test_a_systems_manager_module_calls_no_parameter_store_operation(self, relative_path):
        calls = _operation_calls(_parse(relative_path), PARAMETER_STORE_OPERATIONS)
        assert calls == [], f"{relative_path} calls Parameter Store ({calls}), so read through common.ssmParameters"

    @pytest.mark.parametrize("relative_path", sorted(PARAMETER_STORE_DEPLOY_TIME_MODULES))
    def test_a_deploy_time_module_still_builds_its_client_and_calls_each_listed_operation(self, relative_path):
        """Anti-rot: an entry whose module moved to the shared lookup, or stopped calling an operation, leaves."""
        operations, reason = PARAMETER_STORE_DEPLOY_TIME_MODULES[relative_path]
        tree = _parse(relative_path)
        assert reason.strip() and operations
        assert "ssm" in {service for _, service, _ in _client_sites(tree)}, f"{relative_path} builds no SSM client"
        called = {operation for _, operation, _ in _operation_calls(tree, PARAMETER_STORE_OPERATIONS)}
        assert operations <= called, f"{relative_path} no longer calls {sorted(operations - called)}"

    @pytest.mark.parametrize("relative_path", sorted(SYSTEMS_MANAGER_CLIENT_MODULES))
    def test_a_systems_manager_module_still_builds_its_client_and_calls_each_listed_operation(self, relative_path):
        operations, reason = SYSTEMS_MANAGER_CLIENT_MODULES[relative_path]
        tree = _parse(relative_path)
        assert reason.strip() and operations
        assert "ssm" in {service for _, service, _ in _client_sites(tree)}, f"{relative_path} builds no SSM client"
        called = {operation for _, operation, _ in _operation_calls(tree, operations)}
        assert operations <= called, f"{relative_path} no longer calls {sorted(operations - called)}"

    def test_the_lists_do_not_overlap(self):
        assert not (set(PARAMETER_STORE_DEPLOY_TIME_MODULES) & set(SYSTEMS_MANAGER_CLIENT_MODULES))
        assert not ((set(PARAMETER_STORE_DEPLOY_TIME_MODULES) | set(SYSTEMS_MANAGER_CLIENT_MODULES))
                    & SSM_CLIENT_MODULES)
        for operations, _ in SYSTEMS_MANAGER_CLIENT_MODULES.values():
            assert not (operations & PARAMETER_STORE_OPERATIONS)

    @pytest.mark.parametrize("snippet,expected", [
        ("ctx.ssm.get_parameter(Name=name)", [(1, "get_parameter", "ctx.ssm")]),
        ("boto3.client(service).put_parameter(Name=n, Value=v)", [(1, "put_parameter", "boto3.client(service)")]),
        ("ssm.get_parameters_by_path(Path=p)", [(1, "get_parameters_by_path", "ssm")]),
        ("client().describe_parameters()", [(1, "describe_parameters", "client()")]),
        ("ssm.send_command(DocumentName=d)", []),
        ("get_parameter_value(name)", []),
    ], ids=["attribute-receiver", "call-result", "bare-name", "factory", "run-command", "shared-lookup"])
    def test_the_walker_sees_a_parameter_store_call_on_any_receiver(self, snippet, expected):
        """Negative controls: an empty result over the tree means nothing if the walker cannot see these."""
        assert _operation_calls(ast.parse(snippet), PARAMETER_STORE_OPERATIONS) == expected

    @pytest.mark.parametrize("relative_path", MOVED)
    def test_the_moved_handlers_build_none_and_call_none(self, relative_path):
        tree = _parse(relative_path)
        assert "ssm" not in {service for _, service, _ in _client_sites(tree)}
        assert _operation_calls(tree, PARAMETER_STORE_OPERATIONS) == []


class TestPruneInvokeTimeout:
    """The file subscriber's prune invoke (single attempt) waits longer than the prune function runs."""

    def test_the_read_timeout_is_above_the_prune_function_timeout_and_equals_the_pipeline_client(self):
        text = open(os.path.join(BACKEND, "handlers", "addon", "assetDataCatalog", "assetDataCatalogFileSync.py"),
                    encoding="utf-8").read()
        config = __import__("re").search(r"invoke_config = Config\((.*)\)", text).group(1)
        prune_timeout = 900  # buildAssetDataCatalogPruneFunction: Duration.seconds(900)
        pipeline = os.path.join(REPO_ROOT, "backendPipelines", "system", "assetDataCatalog", "lambda", "catalogClients.py")
        with open(pipeline, encoding="utf-8") as handle:
            declared = int(__import__("re").search(r"OPEN_PIPELINE_READ_TIMEOUT_SECONDS = (\d+)", handle.read()).group(1))
        assert f"read_timeout={declared}" in config and declared == 910 > prune_timeout
        assert '"total_max_attempts": 1' in config

    def test_asset_sync_uses_a_single_attempt_client_with_a_short_read_timeout(self):
        text = open(os.path.join(BACKEND, "handlers", "addon", "assetDataCatalog", "assetDataCatalogAssetSync.py"),
                    encoding="utf-8").read()
        config = __import__("re").search(r"invoke_config = Config\((.*)\)", text).group(1)
        assert "read_timeout=120" in config and '"total_max_attempts": 1' in config
