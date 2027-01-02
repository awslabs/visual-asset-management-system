---
inclusion: fileMatch
fileMatchPattern: ["tools/VamsCLI/**", "tools/VamsMCP/**", "tools/ExternalIntegrations/**"]
---

# VamsCLI Development Workflow & Rules

This document provides comprehensive guidelines for developing and extending VamsCLI. Follow these rules to ensure consistency, quality, and maintainability across all implementations.

> **Steering Document Sync (bidirectional):** This document mirrors the Claude Code steering in `tools/VamsCLI/CLAUDE.md` and, in its MCP propagation sections, `tools/VamsMCP/CLAUDE.md` (and cross-cutting rules in the root `CLAUDE.md`). Whenever you change a rule, pattern, or convention here, make the equivalent change in those `CLAUDE.md` files in the same change — and whenever those `CLAUDE.md` files change, reflect it back here. Keep the two sets of documents saying the same thing.

> **Add-on steering:** an add-on's own steering lives in `.kiro/steering/ADDON_*.md` (`inclusion: fileMatch`), which loads when you edit that add-on's files; this document covers core and the lanes an add-on plugs into.

## 🏗️ **Architecture Overview**

### **File Structure Standards**

```
tools/VamsCLI/
├── vamscli/
│   ├── main.py              # CLI entry point with global options (+ ADDON_COMMANDS, CUSTOM_COMMANDS)
│   ├── version.py           # Version management
│   ├── constants.py         # ALL API endpoints and configuration constants (re-exports addon_constants)
│   ├── addon_constants.py   # Add-on API_* paths, FEATURE_* names (mirror infra/common/addonAppFeatures.ts) and shared messages
│   ├── custom_constants.py  # FORK EXTENSION POINT: a fork's API_* paths + FEATURE_CUSTOM_* (shipped empty)
│   ├── auth/                # Authentication providers
│   │   ├── __init__.py
│   │   ├── base.py          # Base interfaces
│   │   └── cognito.py       # Specific implementations
│   ├── commands/            # Command implementations (one file per command group)
│   │   ├── __init__.py
│   │   ├── setup.py         # Setup commands
│   │   ├── auth.py          # Authentication commands
│   │   └── addon/           # Add-on lane: ADDON_COMMANDS (__init__.py) + one module per add-on (edh.py, data_catalog.py)
│   └── utils/               # Shared utilities
│       ├── __init__.py
│       ├── api_client.py    # HTTP client and API methods; inherits AddonAPIClientMixin, CustomAPIClientMixin
│       ├── addon_api_client.py  # Add-on lane: AddonAPIClientMixin, aggregating one mixin per add-on
│       ├── addon/           # One client mixin + exceptions module per add-on (edh_api_client.py, edh_exceptions.py, data_catalog_api_client.py, data_catalog_exceptions.py)
│       ├── request_paths.py # route_path(): one path segment per value; imports nothing from the package
│       ├── profile.py       # Configuration and profile management
│       └── exceptions.py    # Custom exception hierarchy
├── tests/                   # Test files (mirror command structure; add-on tests under tests/addon/)
├── setup.py                 # Package configuration
├── pyproject.toml          # Modern Python packaging
├── requirements.txt        # Runtime dependencies (ranged, hand-written); matches pyproject.toml and setup.py (tests/test_packaging_manifests.py)
├── requirements-dev.txt    # Dev extra (ranged, hand-written)
├── requirements-build.txt  # The [build-system] requires of pyproject.toml (ranged, hand-written)
├── uv.lock                 # uv's resolution of the ranges, for development, CI and the audit; installing the package with pip never uses it
├── requirements.lock       # Hashed `uv export` of uv.lock (runtime + `build` group), which the EDH Linux AMI recipes install;
│                           #   regenerate with the command in its header (infra/test/addon/edh/edhAmiRecipeLocks.test.ts)
└── README.md               # User documentation
```

### **Command Groups (`setup`, the core groups, and add-on groups)**

The core groups are registered in `main.py` via `cli.add_command()`:

```
setup, auth, assets, asset-version, asset-links, file, profile, database,
bucket, tag, tag-type, metadata, metadata-schema, comment, subscription, features,
search, sync, workflow, pipeline, execution, industry, user, role, api-key,
zip-download, compliance, audit, job
```

`zip-download` (`create`, `list`, `get`, `download`, `cancel`, `delete`) drives the Download as Zip API. It is
gated on `FEATURE_ZIPDOWNLOADS` from the profile's feature switches first and the API's 404 body second, and
raises `ZipDownloadDisabledError` (`Zip downloads are not available for this deployment`). `download` streams the
archive from the URL route and never prints the URL (the `--verbose` echo shows it with its `X-Amz-Signature` and `X-Amz-Security-Token` masked). `list --all-users` (with `-d`/`-a`) calls the all-users list route. MCP mirrors it as `list_zip_downloads`
(`all_users=True` for the all-users route) and `get_zip_download` (read), `create_zip_download` and `get_zip_download_url` (write tier, not in `autoApprove`), and
`cancel_zip_download` and `delete_zip_download` (destructive tier). Command file
`vamscli/commands/zip_download.py`, helpers `vamscli/utils/zip_downloads.py`.

`job` (`kinds`, `list`, `get`, `create`, `cancel`, `output-url`) drives the core Jobs API (`/jobs`, no feature switch). `list --all-users`
(with `-d`, optionally `-a`) calls `/jobs/all-users`; `create` takes `--params-file` and repeatable `--param KEY=VALUE` (no client size cap; the kind sets it);
`cancel` needs `--confirm`. Job-related 404s all read `JobNotFoundError` (or `JobKindNotFoundError` for a kind), and the CLI
never derives a permission. Errors are mapped by route (a 409 or kind 404 on create is a request refusal; 429 and 503 are `JobLimitError`; body `code` and `retryAfterSeconds` are kept, and a coded 429 is not retried). Command file `vamscli/commands/job.py`, helpers `vamscli/utils/jobs.py`.

`bucket` (`list`, `get`, `register`, `update`, `enable`, `disable`, `validate`, `delete`, `access-policy`) drives the asset bucket
registration routes. `list` reads `GET /buckets` (every deployment; `--show-inactive` sends `showInactive` and
`showDisconnected`, so a deployment before 2.8.0 still lists the disconnected rows; the paging and text view
shared with `database list-buckets` in `vamscli/utils/bucket_registrations.py`); every other command is gated on
`FEATURE_RUNTIMEBUCKETS` with `runtime_buckets_off_message` (`requires_feature` takes a message function): the
setting is off, the VAMS version is before 2.8.0 (the sign-in recorded no `runtimeBucketRegions` in
`/secure-config`), or either one (`RUNTIME_BUCKETS_DISABLED_MESSAGE`, `_UNSUPPORTED_MESSAGE`,
`_DISABLED_OR_UNSUPPORTED_MESSAGE`). The API's 400, 404 and 409 are `InvalidBucketRegistrationError`,
`BucketRegistrationNotFoundError` and `BucketRegistrationConflictError` with the API's reason, and a route the
deployment no longer has is `BucketRegistrationUnavailableError` (`RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE`: sign in
again). `enable` and `delete` add a next step to the 409s matched by the `BUCKET_*_FRAGMENT` constants, which
`backend/tests/handlers/buckets/test_cli_refusal_fragments.py` holds to the backend messages (`tests/bucket_refusals.py`
is the test fake's only copy of the API texts). The text views use the Bucket Management labels and history line,
print a `notRun` check as not run with a `Summary:` line and a `To pass:` line under a failed or warned check from `BUCKET_CHECK_TO_PASS` (`constants.py`, the web report's `CHECK_HELP` `toPass` texts; `backend/tests/handlers/buckets/test_cli_check_texts.py` holds one to every check id the backend defines and each to the web's), and `register` prints its next steps as CLI commands;
`--json-output` is the answer unchanged. `validate --wait` prints a progress line per read until the run ends
(`wait_for_bucket_validation`) and exits 1 on `failed`, a replaced run or the timeout; `access-policy` prints the
generated bucket policy, key-policy statements, EventBridge entry and CORS rule (`GET /buckets/{bucketId}/accessPolicy`).
MCP mirrors it as `get_bucket` and `get_bucket_access_policy` (read) and `register_bucket`, `update_bucket`,
`validate_bucket` and `delete_bucket` (destructive tier); `list_buckets(show_inactive=True)` sends both parameters,
the tools answer the CLI's `runtime_buckets_off_message` sentence without the switch, and the bucket registration
tools' descriptions have all but used up their 700-character budget (`MAX_BUCKET_REGISTRATION_TOTAL_CHARS`), so a new
word needs a cut. Command file `vamscli/commands/bucket.py`.

The add-on groups are registered from `commands/addon/` (`ADDON_COMMANDS`): `edh` (EDH Workstations), `data-catalog` (Asset Data Catalog). See [Add-on Commands and MCP Tools](#add-on-commands-and-mcp-tools).

Sync has a nested sub-command group:

-   `sync file push` / `sync file pull` -- directory synchronization with an asset (S3-sync-style size+mtime diff, `.vamsignore` support, archive/permanent-delete safeguards)

Pipeline / workflow / execution cover the overhauled pipeline/workflow/execution APIs:

-   `pipeline create|get|list|update|delete|unarchive`, `pipeline template create|get|list|update|delete`, `pipeline tag-schema get|set`
-   `workflow create|get|list|update|delete|unarchive`, `workflow trigger list|get|set|delete`, `workflow execute` (asset-less multi-file), `workflow list-executions` (per-asset history)
-   `execution list` (global, permission-filtered, filterable; each row carries `outputTypes`, the File/Metadata/Result subset the run produced), `execution details` (a nested group via `DetailsGroup`: `execution details <id>` is the whole detail view unchanged, and `execution details metadata|files|results <id>` page one part of it — `metadata` renamed from the shipped flat `details-metadata`, a BREAKING change; `files` pages the input/output file collections; `results` pages the concatenated result text (`--auto-paginate`, the default with `--output/-o FILE`, concatenates every page; `--starting-token` resumes)), `execution logs`, `execution abort` (single or `--group-id`; `--json-output` carries every top-level sibling of the handler's `message` — `warnings`, `notAbortable` — through `_payload_with_warnings`, so a field added upstream reaches scripts, the MCP server and the connectors without a CLI change), `execution rerun`, `execution permanent-delete`

Comment and subscription cover the comments and subscriptions APIs:

-   `comment list|get|add|update|delete` -- every command takes `-d/--database-id` and `-a/--asset-id` (two databases may hold assets with the same asset ID). `list` takes `-v/--asset-version-id` as a query filter; `add` sends the version in the body and reports the `commentId` the API generates; `get`, `update` and `delete` address a comment by its own `-c/--comment-id`
-   `subscription create|update|delete|unsubscribe|check` -- each takes a required `-d/--database-id`, sent as `databaseId` in the body
-   `subscription list|create|update|delete|unsubscribe|check` -- every command acts only for the signed-in user: `create` and `unsubscribe` take only the caller's own user ID (`unsubscribe` removes only that entry, through its own route), `list` and `check` show only the caller, and the API refuses `update` and `delete` with 403 for every caller

Comment and subscription cover the comments and subscriptions APIs:

-   `comment list|get|add|update|delete`, `subscription list|create|update|delete|unsubscribe|check`

Compliance covers the schema registry, bindings, evaluation, quarantine, cascades and the audit trail:

-   `compliance schema list|get|create|update|delete` (`list --auto-paginate` reads every page in `_read_every_schema_page`; `create`/`update` take `--schema-file`, and a database scope (`update -d`, or `create` of an existing name with `-d`) is refused while the schema is bound in another database, `GLOBAL` never; `delete` requires `--confirm`)
-   `compliance bind|unbind|bindings` (`-d` for a database, `-d -a` for one asset's override; a database change is applied in the background and `--wait` follows it, exit 1 unless applied, a change a later one replaced reported with `replacedBy`; the database answering not found during the wait is the change failing, with the deleted-database reason), `compliance evaluate|sweep|state|evaluations` (`sweep -n` for a schema, `sweep -d` for one database's tracked assets; `sweep` follows `NextToken` while one is present, and `assetsRemaining` counts only what the last call read and did not reach; `evaluate -n` with a schema other than the bound one is a dry run: `Dry Run: yes`, no evaluation id, nothing recorded)
-   Compliance evaluation in the CLI: `sweep -d` calls `POST /compliance/evaluate/{databaseId}`. Both sweeps go through `_follow_sweep`, which continues while a `NextToken` is present, adds up each call's counts (`_SWEEP_SUMMED_COUNTS`, among them `skipped` and `superseded`; a call counts only the rows it read) and stops early only on `--no-follow` or a call that hands back the token it was sent. A dry run (`evaluate -n`) answers `dryRun: true` with no `evaluationId` and counts its pipeline rules in `pipelineRulesNotRun`; `format_evaluation` opens with the `Dry Run: yes` line and prints no evaluation id for it.
-   `compliance quarantine list|release|exception|revoke-exception`, `compliance cascade list|get|create|approve|reject`, `compliance audit`
-   `compliance evaluate` prints `pipelineRulesWaiting` and `compliance evaluations` a `Waiting: <rule>` line for each pipeline rule of a pending evaluation whose `pipelineExecutions` entry is `waiting`/`launching` (it waits for a running execution of its workflow; no execution is named); `compliance schema create|update` print each entry of the answer's `warnings` (pipeline rules sharing a workflow) as `Warning:`
-   The compliance `schema list`, `cascade list`, `bindings`, `state -d`, `quarantine list`, `evaluations` and `audit` page on `--max-items`/`--starting-token` (`--limit` is `audit`'s alias; `audit --max-items` is at most 200, and `audit -d -a` with `--event-type` or `--text` reads the global listing filtered to that asset) and print the `NextToken` hint (`schema list --auto-paginate` reads every page instead, stopping only on an absent token, a token handed back or `MAX_SCHEMA_LISTING_PAGES`); `cascade create --no-approval` / `cascade approve` return 202 with `state` `executing` and no result — poll `cascade get`. Mirrors `tools/VamsCLI/CLAUDE.md`.

Audit covers the audit log search API (`/audit/*`). Every `audit` command is gated by `@requires_feature(FEATURE_AUDITLOGSEARCH, AUDIT_SEARCH_DISABLED_MESSAGE)` (the `AUDITLOGSEARCH` switch in the deployment feature list, present unless `app.auditLogging.search.enabled` is false; off in the EU Sovereign template): without it the command prints "Audit Log Search is not enabled on this deployment" and makes no API call. Present in the list = enabled; the feature is new in 2.7.0, so no older deployment has routes without the key:

-   `audit groups|search|results|show|stop|export` -- `groups` lists the log groups the caller may search with the deployment's limits; `search` starts a search (`APIClient.start_audit_query`), waits with the server long poll (`wait_for_audit_query`: sequential polls of `wait=20`, honours `pollAfterMs`, retries a dropped poll `AUDIT_NETWORK_RETRIES` times, gives up after `--timeout` with `AuditSearchTimeoutError` carrying the handle) and reads up to `--max-rows` rows; `--no-wait` prints the handle; `results --handle` reads one page (`--page-token`) or `--all` up to `--max-rows`; `show --handle --record-id` pages the search until it finds the `recordId` (there is no single-record route); `stop` is not destructive and takes no `--confirm`; `export --format csv|ndjson` joins the API's chunks in order and writes them verbatim, to `-o FILE` (written beside the target and moved into place, refuses an existing file without `--overwrite`) or standard output. The API's `warnings` (for example `recheckTimeBudget`, set on a page or export chunk whose server-side recheck ran out of time, so rows may be missing) reach every output: `audit_search.merge_warnings` keeps the start answer's and every page's or chunk's entries once (`collect_rows`, `search`, `export`), the text views print each as `Warning:`, an export to standard output prints them on standard error after the text, and `--json-output` carries them as `warnings`. Every `audit` command returns its result (Rule 16). Filters are repeatable options built by `utils/audit_search.build_filters`; `--contains` (3 to 64 characters of `[A-Za-z0-9 ._:@+/-]`, at most 3) and the 20-value cap are checked before any request and a refused term is never echoed. `includeProbes` is always sent (false unless `--include-probes`). Time options take `24h`/`7d`, `now`, ISO 8601 or epoch seconds.
-   The CLI never counts, hides or infers rows: it prints `rowCount` and rows as the API returned them, never a count of records the caller may not see, and a stopped (`Cancelled`) search shows no rows. The generic 403 (route, or any unknown, undeployed or not-allowed group) is the usual `PermissionDeniedError`; the one 404 is `AuditQueryNotFoundError` whichever of unknown, expired, someone else's or no-longer-allowed it was; a 400 is `InvalidAuditRequestError` carrying the server's generic text. A deployment without the routes (the gateway's `Missing Authentication Token` 403) is `AuditSearchNotSupportedError`. Every call goes through `APIClient._audit_request`. `vamscli compliance audit` is the compliance evaluation trail and is unrelated; the two commands' help text cross-references each other.
-   Audit content stays out of the CLI log file: `redact_sensitive` (`utils/logging.py`, `_summarize_audit_payload`) replaces a start body's `contains` terms and `users`/`entityIds`/`apiKeyIds` values, a page's `Items`, an export chunk's `content` and a shown row's detail with counts, lengths and the row identity (pinned by `tests/test_audit_api_client.py::TestLogFileKeepsAuditContentOut`). The values typed for `--contains`, `--user`, `--entity-id` and `--api-key-id` are kept out of the `Command arguments` log line and the `--verbose` argument echo by `LogMaskedOption` (the `--verbose` request and response echo goes through `_console_view`, which masks credentials and applies the same audit summary, and is never written to the log file) (`utils/logging.py`): mark any option whose value says what or who is being looked for with `cls=LogMaskedOption` and `log_command_start` logs only a count and a length (`tests/test_audit_log_masking.py`, which reads the real log file). `--contains` limits come from `audit groups` (`audit_search.get_contains_limits`, cached per deployment and profile for 5 minutes; defaults 3 terms and 64 characters when unavailable); the MCP audit tools call the same helper.

Industry has nested sub-command groups:

-   `industry engineering bom <command>`
-   `industry engineering plm <command>`
-   `industry spatial glb <command>`

## 📋 **Development Workflow Checklist**

### **Phase 1: Pre-Implementation**

-   [ ] **Analyze Requirements**: Understand the new feature/command requirements
-   [ ] **Check Architecture**: Ensure the new feature fits existing patterns
-   [ ] **Plan API Integration**: Identify any new API endpoints needed
-   [ ] **Review Dependencies**: Check if new dependencies are needed

### **Phase 2: Implementation**

#### **Step 1: Constants & Configuration**

-   [ ] **Add API Endpoints**: Add all new API endpoints to `constants.py` (an add-on's to `addon_constants.py`)
-   [ ] **Add Configuration**: Add any new configuration constants
-   [ ] **Add Feature Switch Constants**: Add feature switch constants if referencing features
-   [ ] **Update Version**: Update version if this is a new release

#### **Step 2: Exception Handling**

-   [ ] **Classify Exception Type**: Determine if exception is global infrastructure or command-specific business logic
-   [ ] **Add Custom Exceptions**: Create specific exceptions in `utils/exceptions.py` under appropriate category
-   [ ] **Update Exception Imports**: Add new exceptions to `utils/__init__.py`
-   [ ] **Plan Error Messages**: Design user-friendly error messages
-   [ ] **Follow Exception Hierarchy**: Use `GlobalInfrastructureError` or `BusinessLogicError` base classes

#### **Step 3: API Client Enhancement**

-   [ ] **Add API Methods**: Add new API methods to `utils/api_client.py` (an add-on's to its mixin under `utils/addon/`)
-   [ ] **Follow Naming Convention**: Use descriptive method names (e.g., `call_login_profile`)
-   [ ] **Include Error Handling**: Handle HTTP errors appropriately; map `401` to `AuthenticationError` and leave `403` to `_make_request`, which raises the typed 403s itself
-   [ ] **Guard Global Errors**: Precede every broad handler that raises (a bare `except`, or one naming `Exception`, `BaseException` or `VamsCLIError`) with `except GlobalInfrastructureError: raise` in the same `try`; a handler naming a global type re-raises with a bare `raise` (ratchet: `tests/test_api_client_global_error_guards.py`)
-   [ ] **Add Documentation**: Include docstrings with examples

#### **Step 4: Command Implementation**

-   [ ] **Create/Update Command File**: Add commands to appropriate file in `commands/`
-   [ ] **Apply Decorators**: Use `@requires_setup_and_auth` for new API-dependent commands (or `@requires_api_access` for backward compatibility)
-   [ ] **Remove Duplicated Setup Checks**: Don't duplicate setup/config validation (handled by decorators)
-   [ ] **Handle Only Business Logic Exceptions**: Focus on domain-specific error handling
-   [ ] **Include Help Text**: Comprehensive help with examples
-   [ ] **Handle User Input**: Validate and sanitize user inputs

#### **Step 5: Main CLI Integration**

-   [ ] **Register Commands**: Add new commands to `main.py` (an add-on's group to `ADDON_COMMANDS` in `commands/addon/__init__.py`)
-   [ ] **Update Global Options**: Add any new global options if needed
-   [ ] **Update Exception Handling**: Give a new `GlobalInfrastructureError` a branch in `utils/global_exceptions.py`

### **Phase 3: Quality Assurance**

#### **Step 6: Testing**

-   [ ] **Write Unit Tests**: Create tests in `tests/` directory
-   [ ] **Test Success Cases**: Test normal operation flows
-   [ ] **Test Error Cases**: Test all error scenarios
-   [ ] **Mark a temporary test** — a test proving one specific change landed (a deleted branch, a removed
        helper, a reworded message) carries `@pytest.mark.temporary` (registered in `pyproject.toml`) plus a
        line naming what it pins, so release cleanup finds it with `pytest -m temporary --collect-only`.
        This suite runs `--strict-markers`, so the marker must stay registered or every test using it fails.

        The marker is required because a temporary test and a durable guardrail cannot be told apart by
        reading them later — both scan source, both assert an absence. Do **not** mark a test whose
        forbidden construct is still writable (`test_api_error_body.py`'s "every error path uses the
        helper", the `test_log_redaction.py` guards), nor a control whose subject is deliberately a string
        that does not exist. Full criterion: root `CLAUDE.md` Rule 13; Claude Code counterpart:
        `tools/VamsCLI/CLAUDE.md`.

-   [ ] **Test CLI Interface**: Use `CliRunner` for command testing. `CliRunner` bypasses `main()`, so
        behavior implemented there (the `standalone_mode=False` call and its `UsageError` /
        `ClickException` → JSON handling) can only be covered by spawning `python -m vamscli.main`
        as a subprocess — and such a test MUST supply its own config home. The subprocess has no
        pytest loaded, so `check_setup_required`'s `if 'pytest' in sys.modules` escape hatch does not
        apply and the setup gate is live: with a real profile on the developer's machine the test
        reaches the behavior under test, while on a clean checkout or in CI the gate fires first and
        every case sees a `SetupRequired` payload instead (no `error_type` key, no `Usage:` text).
        Point `HOME`, `USERPROFILE` and `APPDATA` at a `tmp_path` containing one
        `profiles/default/config.json` (see the `cli_env` fixture in
        `tests/test_json_output_purity.py`) and assert `"Setup Required" not in output` as a control,
        so a fixture that stops satisfying the gate fails loudly rather than testing the wrong error.
        When reproducing such a CI failure locally, do not simply blank `HOME`: that also hides
        `~/.aws` (botocore then raises `ProfileNotFound` for the shell's `AWS_PROFILE`) and, on
        Windows, leaves the temp `APPDATA` without `vamscli/logs` (the rotating file handler raises
        `FileNotFoundError`). Both are artifacts of the simulation, not defects.
-   [ ] **Exit Non-Zero With `sys.exit`**: A command that ends non-zero without raising calls
        `sys.exit(n)`, never `ctx.exit(n)`. `main()` runs the CLI with `standalone_mode=False`, under
        which Click turns `ctx.exit(n)` into a return value that the entry point drops, so the
        installed CLI exits 0 while `CliRunner` sees `n` (D167, #335). Test such an exit through
        `main()` (`TestTheWaitsExitStatusThroughTheEntryPoint` in `tests/test_compliance_commands.py`).
        Claude Code counterpart: `tools/VamsCLI/CLAUDE.md` "JSON Output Contract" rule 7.
-   [ ] **Run All Tests**: Ensure `pytest` passes

#### **Step 7: Documentation**

-   [ ] **Update README**: Add new commands to README.md
-   [ ] **Update Help Text**: Ensure all help text is comprehensive
-   [ ] **Add Examples**: Include usage examples in documentation
-   [ ] **Update Installation Guide**: If installation process changes

#### **Step 8: Code Quality**

-   [ ] **Run Black**: Format code with `black vamscli/`
-   [ ] **Run MyPy**: Type check with `mypy vamscli/`
-   [ ] **Check Imports**: Ensure all imports are properly organized
-   [ ] **Review Error Messages**: Ensure user-friendly error messages

#### **Step 9: MCP and Connector Propagation**

Three consumers sit **downstream of the CLI** and must be carried through in the same change. The VAMS MCP server (`tools/VamsMCP/`) imports `vamscli`'s `APIClient` and `ProfileManager` directly. The external connectors (`tools/ExternalIntegrations/`) instead shell out to the `vamscli` **executable** and parse its `--json-output`, so they are coupled to the command surface itself — command names, subcommands, flags, and response JSON keys.

**In a fork**, the chain runs through the fork extension points instead of `constants.py`, `utils/api_client.py`, `commands/` and `server.py`; see [Fork Extension Points](#fork-extension-points-commands-client-methods-mcp-tools). The checklist below applies unchanged.

**MCP server:**

-   [ ] **Review MCP Impact**: Check whether `tools/VamsMCP/vams_mcp/server.py` calls the `APIClient` method you changed. A renamed method, new required parameter, or changed response shape breaks the MCP tool silently — it only surfaces at agent runtime.
-   [ ] **Record the Method in the Coverage Manifest** (`tools/VamsMCP/CLAUDE.md` Rule 15): every public `APIClient` method (core, add-on and fork mixins) appears in exactly one table of `tools/VamsMCP/tests/api_coverage.py`: `TOOLS` (the tools that call it), `EXCLUDED` (no tool by decision, with a one-line reason: setup and sign-in, upload, user/role/constraint administration, the EDH desktop sign-in) or `NOT_YET_EXPOSED` (a recorded gap). `tests/test_api_coverage.py` fails CI on a new method with no entry, a stale entry, a method in two tables, and any difference between `TOOLS` and the `client.api.<method>` calls the tools make, so a new CLI method needs its MCP decision in the same change. Uploads, sync and user, role and constraint administration stay CLI-only, and the server instructions say so.
-   [ ] **Add an MCP Tool**: If the new `APIClient` method is something agents should be able to call, add an `@mcp.tool(title="...", annotations=<CONST>)` + `@tool_result` function in the correct gate section (read at top, writes under `if CONFIG.enable_writes:`, destructive under `if CONFIG.enable_destructive:`). The tier is about STORED DATA, so `abort_execution` is write-tier even though it is irreversible; the compute risk is carried by the README's `autoApprove` caution and `tools/VamsMCP/CLAUDE.md` Rule 4, which name `execute_workflow`, `rerun_execution` and `abort_execution` together. An add-on tool that starts, resumes, extends the lease of or interrupts billed compute stays out of `autoApprove` the same way, and its add-on's subsection of the MCP "Add-on Tools" names it. An add-on's tools go in its module under `tools/VamsMCP/vams_mcp/addon_tools/` instead of `server.py` (see [Add-on Commands and MCP Tools](#add-on-commands-and-mcp-tools)). A required-true request field is not a confirmation to re-expose: `delete_asset` sends `confirmPermanentDelete=True` because `DeleteAssetRequestModel` declares an `always=True` validator rejecting any other value, so surfacing it as a tool parameter would give the agent a boolean whose only non-erroring value is `True`.
-   [ ] **Write the Description for the Agent, Within Its Budget** (`tools/VamsMCP/CLAUDE.md` Rule 11): the docstring is the MCP description every connected agent reads each session. Line 1 says when to use the tool (core tools start `Use ...`), then the parameters that matter, then what the result means for a conclusion (bounds, truncation, credential and compute warnings stay). Handler quirks and maintainer rationale go in code comments or `tools/VamsMCP/CLAUDE.md`. Each description is at most 1,200 characters, apart from the short named list in `tests/test_agent_surface.py`, each tool set's descriptions together at most 30,000 (the full core surface other than the compliance tools at most 32,000), and the compliance tools (`COMPLIANCE_TOOLS`, the `compliance` tool set) together at most 18,700. The four audit tools (the opt-in `audit` set) keep a total of their own, at most 4,000 (`MAX_AUDIT_TOTAL_CHARS` in `tests/test_agent_surface.py`), outside the core total. The asset bucket registration tools (`BUCKET_REGISTRATION_TOOLS`: `get_bucket`, `register_bucket`, `update_bucket`, `validate_bucket`, `delete_bucket`) keep one too, at most 700 (`MAX_BUCKET_REGISTRATION_TOTAL_CHARS`), outside the core total, so they take no room from the other core tools. Text that only guides a parameter value (allowed values, refusal `code` names, omitted versus `[]`) goes in the parameter's `Field(description=...)`, which this budget does not count. Cut text before adding text.
-   [ ] **Annotate by Gate** (Rule 12): pass the tier's constant from `tools/VamsMCP/vams_mcp/annotations.py`: `READ` in the read block, `WRITE` under `enable_writes`, `DESTRUCTIVE` under `enable_destructive`, and `COMPUTE` / `DESTRUCTIVE_COMPUTE` (`openWorldHint: true`) for a tool that starts, resumes, extends, stops or terminates billed compute. The one exception is `vams_audit_stop`: it sits in the read block with `STOP_OWN_SEARCH` (not read-only, not destructive, idempotent), because it stops the caller's own search and removes no data. Give every tool a `title`. `tests/test_agent_surface.py` checks every core and add-on tool against its block.
-   [ ] **Type a Stable Read Result** (Rule 13): return a model from `tools/VamsMCP/vams_mcp/results.py` (a list tool usually subclasses `Page`) so the tool publishes an `outputSchema`. The model describes the dict the tool already returns (`extra="allow"`, optional fields, loose types, only set keys dumped), so the text JSON does not change.
-   [ ] **Never Tell the Agent to Run a CLI** (Rule 14): an error result states the fact and, for a sign-in problem, asks the agent to have the user sign in, with the command in `user_action` as the user's step (`NotAuthenticated`). Name a new tool family or start point in `SERVER_INSTRUCTIONS` (at most 2,000 characters), and run `tools/VamsMCP/evals/agent-scenarios.md` before a release that changes tools, descriptions or instructions.
-   [ ] **Pre-flight a Feature-Gated Add-on Tool**: its first statement is `client.require_feature(<FEATURE_*>, <*_DISABLED_MESSAGE>)`, both names from `vamscli.addon_constants`: the MCP counterpart of the CLI's `@requires_feature`. It reads the profile's login-time feature-switch snapshot and raises `FeatureDisabledError` with the CLI's own sentence, which `@tool_result` returns as data. Without it, a deployment that never created the add-on's routes answers API Gateway's 403, which the client reports only as a request no deployed route matches, naming no feature switch.
-   [ ] **Return Errors as Data, With Their Fields**: `@tool_result` returns a raised error as `{"error", "error_type"}` plus the exception's `json_fields`, merged without replacing those two, as the CLI's `--json-output` carries them: for example `blockedBy` (`waf`, or `waf-or-stage` for a bare API Gateway `Forbidden`) and `requestId` of a `RequestBlockedError`, a request the deployment's AWS WAF web ACL blocked before VAMS handled it. A new machine-readable fact belongs on the CLI exception's `json_fields`, so the CLI and every tool carry it alike.
-   [ ] **Check Pagination Shape**: `VamsClient.paginate()` is driven by the list field name — whatever field the handler returns the list under, passed as `items_key` — and unwraps the legacy `message` envelope. Read the handler's response model rather than checking against a list of names: the names in use today are `Items`, `items`, `versions`, `metadata`, and the compliance `evaluations`/`entries`/`quarantinedAssets`/`schemas`/`cascades`, and the query result fields `rows`/`files`. Confirm the `items_key` still matches the endpoint's response. **Three envelope variants exist and they are not interchangeable** — an unenveloped body (the asset/database and metadata-schema/api-key methods); `{"message": {"Items": [...], "NextToken": ...}}`, where the page is nested UNDER `message` so the envelope must be unwrapped before the items key applies (the subscriptions list); and `{"message": [row, ...]}`, a **bare array** with no items key and no token at all (both asset-scoped comment listings). Do **not** route the bare-array shape through `paginate()`: it finds no items key and returns zero rows on a perfectly successful 200. Lift the list and report the bound with `_bounded_message_list()` instead. The failure is silent in the worst direction — an empty result reads as "no comments exist".
-   [ ] **Give the List Tool a `starting_token`, and State Its Bound**: `paginate()` stops at `max_items` or at `max_pages` (a per-call work bound on the server process, which a larger `max_items` deliberately does not raise), sets `truncated` with a `note` naming which fired — including the case where one page returned more rows than `max_items` and carried no token, which a token-only check misses — and returns the outstanding `NextToken`. Every paginated read tool takes a `starting_token` that forwards it as the first page's `startingToken`, and says so in its docstring. Without that pair the ceiling is a wall and the rows past it are unreachable through the server at all.
-   [ ] **Never expose a parameter the endpoint cannot honour — the converse of the rule above.** Two shapes, both found in the comment routes: a parameter the handler **accepts and ignores** (`showDeleted` is forwarded by `get_handler` and read by none of the three asset-scoped service functions), and a parameter whose value **can never be obtained** (`starting_token` on a route that drops its `NextToken`, so a caller can pass a token it has no way to get). Expose neither. A flag that silently does nothing is worse than its absence, because a green result now carries a false claim: the operator believes they asked for deleted comments and were shown none. Where the capability genuinely exists on a sibling route, reach that route rather than exposing a parameter on the one that ignores it — and where it exists nowhere, say so in the docstring instead of offering the parameter.
-   [ ] **Repeat Filter-Pinned Query Parameters on Every Page**: Some continuation tokens are only valid alongside the filters that produced them — the paged execution-detail metadata read pins its token to the request's `collection` and `pipelineId`, and the handler answers a mismatch with a 400. `paginate()` sends only `pageSize` and `startingToken`, so merge those filters into the params inside the `fetch_page` callable rather than on the first request alone.
-   [ ] **Carry Out-of-Band Bound Signals Through**: A handler can answer successfully while withholding rows, and it says so in a field alongside the items — a top-level `warnings` array, a `truncatedCollections` list, or an echoed filter window such as the executions list's `filterStartDate`. `paginate()` rebuilds its result from the accumulated items alone and drops all of them, so an agent reports an understated count or concludes an object does not exist. A `warnings` array can carry more than one entry, because more than one bound can shorten the same page (the global executions list reports both its distinct-asset permission-check cap and its per-request work budget), so collect every entry rather than the first, and do the same in the CLI's own `--auto-paginate` aggregate — it rebuilds its result from the items too. Use `server.py`'s `_paginate_with_page_metadata(fetch_page, passthrough_keys=...)` for a list endpoint that can report those, and `_unwrap_message_with_warnings()` for a single call whose `warnings` array is a sibling of `message` (the pipeline saves). Then say in the docstring what the flag means for the agent's conclusion, not merely that the field exists.
-   [ ] **Forward Every Narrowing Parameter**: An omitted optional parameter silently pins the agent to the server default. `get_execution_logs` without `limit`/`next_token` caps a container's output at 100 events with no way past the first page; `list_workflows` without `include_archived` makes the archived id that `unarchive_workflow` requires undiscoverable. Read the matching `vamscli` command for the endpoint's full parameter set, and send a parameter only in the mode that acts on it (the log paging parameters go in `full` mode only — truncated mode returns one joined blob and no continuation token).
-   [ ] **Verify Placement and Uniqueness**: The tools are plain module-level `def`s, so both ways placement goes wrong leave a valid, importable module. A repeated tool name silently shadows the earlier definition, and a `def` past the `if __name__` entrypoint or outside its gate block is simply never executed — in both cases the tool is missing at run time with no error. `tests/test_server_tools.py` asserts against the source layout for exactly this, and `tests/test_addon_tools.py` holds the modules of `addon_tools/` to the same layout; keep those checks passing.
-   [ ] **Update MCP Docs**: Add the tool to the `tools/VamsMCP/README.md` tool list, and to the `autoApprove` array of that README's sample MCP host config if it is a safe read — never a tool that returns a credential (`create_api_key`, `create_user_api_key` hand back the one-time key value; the presigned-URL tools hand back bearer URLs), one that returns credential inventory (the API-key reads), one that starts or stops compute, or a read that **bills on every call** (`search_nlp` embeds the query with Amazon Bedrock, so it stays out of `autoApprove` and its docstring says so — `tools/VamsMCP/CLAUDE.md` Rule 4's three-place rule: the rule, the README caution, and the docstring must agree). An add-on's tools are listed in its subsection of the README's "Add-on tools", with its safe reads in that subsection's `autoApprove` addition, never in the core sample. Document a new environment variable in `tools/VamsMCP/.env.example` **and** in the README's `env` sample. That file is a reference list, not a dotenv template: nothing in the package loads a `.env` (and a cwd-upward search would not reliably find it, since a host spawns the console script from an arbitrary directory), so never write documentation telling a reader to copy it — a `.env` beside the server is silently ignored and the usual next step is to delete the gate guard in source. A tool whose parameters or response fields change also needs its README paragraph updated — that list is the only place the parameter set is documented outside the docstring.
-   [ ] **Place the Tool in a Tool Set** (`tools/VamsMCP/CLAUDE.md` Rule 17): add its name to the right set in `tools/VamsMCP/vams_mcp/toolsets.py` (`consumer` takes reads only). Every named set holds at most 100 tools, the most a remote client lists, with every gate and add-on on; `tests/test_toolsets.py` fails on a tool in no set and on a set past either limit. The `audit` set (`toolsets.AUDIT_TOOLS`: `vams_audit_groups`, `vams_audit_search`, `vams_audit_results`, `vams_audit_stop`) is opt-in on both transports: `Selection.includes` registers those tools only when `audit` is named, so `all`, `consumer`, `operator` and `admin` never carry them (a test that wants every tool selects `all,audit`). A search starts a billable CloudWatch Logs Insights query and audit records may be sensitive, so an audit-like tool goes in this opt-in set, its description says both, and it stays out of the README `autoApprove` sample. The switch is the second gate: `_audit_search_switched_off()` keeps a signed-in stdio server from registering the four tools when its feature snapshot was read and lacks `AUDITLOGSEARCH`, and each tool opens with `_require_audit_search()`, which answers the CLI's `AUDIT_SEARCH_DISABLED_MESSAGE` as data on either transport. The stdio default is `all` (every tool except the opt-in `audit` tools); the remote default is `consumer`.
-   [ ] **Store No Credential** (`tools/VamsMCP/CLAUDE.md` Rule 2): never add an API-key or password environment variable that gets persisted. Auth comes from the `vamscli` profile over stdio, and from each request's own verified token in remote mode. Remote mode has no shared API key or service identity, and the server mints no secret of its own: the server is distributed publicly for bring-your-own-account use.
-   [ ] **Keep Remote Mode's Rules** (`tools/VamsMCP/CLAUDE.md` Rule 16): a tool reads its client only through `CLIENT` (in remote mode it resolves to the request's own client, built from that request's verified token) and keeps no state between calls; the request's token is forwarded, by design, only to the auth file's `apiUrl` for that request; nothing logs, returns or stores a token; the HTTP transport binds to `127.0.0.1` unless `VAMS_MCP_HOST` says otherwise; the stdout rule applies over stdio only. A non-read tool past its remote time budget answers that its outcome is unknown and names a read tool to check with (`server._OUTCOME_CHECKS`), never inviting a retry, and one user may have at most `VAMS_MCP_MAX_CALLS_PER_USER` calls in progress. Also:
    -   **The token is verified before any tool or resource runs.** `http_app.RemoteGate` checks every request except the RFC 9728 metadata routes with `remote_auth.TokenVerifier` (RS256 against the issuer's JWKS, `iss`, an audience in the auth file, `exp`, `token_use`, a named user, the API authorizer's machine-token rules). No token or a bad one answers `401` with `WWW-Authenticate: Bearer resource_metadata="..."`; key sets that cannot be read answer `503` and nothing passes.
    -   **No path around `RemoteGate`, and no test bypass.** Detecting a header is not verifying it. Tests sign real tokens with keys a loopback fake issuer serves.
    -   **A wider bind needs an `https` resource URL.** `http_app.check_exposure` refuses a bind beyond loopback without one, and no example publishes the port on all interfaces.
    -   **External-token rules stay in parity with `authorizerCore.py`.** For an external IdP the verifier reads the audience through the auth file's `audienceClaims` (default `aud`; the first claim present decides) and the user through `userIdClaim` (default the chain `cognito:username`, `username`, `sub`: the first that is a non-empty string). `tools/VamsMCP/tests/parity/external_token_cases.json` runs through both sides (`tools/VamsMCP/tests/test_remote_auth_parity.py` and `backend/tests/common/auth/test_authorizerCore_remote_mcp_parity.py`), so change a rule in both places and add a case to the file.
    -   **A tool never decides a permission or reads a profile.** The VAMS API's authorizer and Casbin decide each call for the request's user. No module-level state is written per request, and the only shared cache is the deployment's feature switches (`FeatureSwitchCache`), which are not per user. Remote mode combined with `VAMS_PROFILE` is refused at start.
    -   **One user cannot starve the others.** Tool bodies run on their own thread limiter and token verification on another (`http_app._verify_limiter`); the verifier never holds its cache lock across a key-set download. A user has at most `VAMS_MCP_MAX_CALLS_PER_USER` (8) calls in progress, counted until each worker thread ends; a call past it is answered `TooManyConcurrentCalls` without running. A call whose body never started in a worker thread gives its slot back and answers `ServerBusy`, which invites a retry because nothing ran.
    -   **The gate reads the request body whole** (at most 1 MiB, declared or chunked; `413` otherwise) before the SDK sees the request.
    -   **The SDK's DNS rebinding check covers the resource host and loopback only.** The gate is VAMS's own rather than the SDK's auth middleware; the SDK still carries the protocol and its DNS rebinding check, which `transport_security_settings` configures for the resource's host and loopback.
-   [ ] **Update Every Document the Change Touches** (root `CLAUDE.md` Pattern 7 rule 8): the CLI docs-site pages (`documentation/docusaurus-site/docs/cli/`), the MCP docs-site pages (`documentation/docusaurus-site/docs/mcp/` and the add-on MCP page) so that every registered MCP tool is named on the docs site and not only in `tools/VamsMCP/README.md`, the API reference (`documentation/docusaurus-site/docs/api/`, `documentation/VAMS_API.yaml`), the user-guide pages, the steering of both families, and `CHANGELOG.md` with `documentation/docusaurus-site/docs/additional/revisions.md`. Do not type command, group or tool counts into prose unless a repo script derives them.
-   [ ] **Roll the MCP Version**: When the server's contract with the CLI changes, bump both `tools/VamsMCP/pyproject.toml` and `tools/VamsMCP/vams_mcp/__init__.py` alongside `tools/VamsCLI/vamscli/version.py`.
-   [ ] **Support Both `mcp` Major Versions** (`tools/VamsMCP/CLAUDE.md` Rule 10): `mcp` 1.x exposes `FastMCP` from `mcp.server.fastmcp`; `mcp` 2.x renamed it `MCPServer` in `mcp.server.mcpserver` and removed the old module. Keep `server.py`'s `try`/`except ImportError` alias (`McpServer`) and the `mcp>=1.10.0,<3.0.0` pin, and test against both majors before widening the pin. CI tests the `mcp` that `tools/VamsMCP/uv.lock` pins (`uv sync --frozen`), so a newer release inside the pin is tested only once the lock is moved to it; when you touch `@mcp.tool(...)` arguments or return types, also run the newest 1.x and the floor yourself (`pip install "mcp==1.10.0" "pydantic<2.12"`). 1.10.0 is the oldest release with tool titles and structured output (1.9.x cannot register these tools), and mcp 1.10.0 to 1.21.1 need `pydantic<2.12`. mcp 2.x spells `ToolAnnotations` fields in snake_case in Python (`read_only_hint`) and camelCase on the wire, so a test reads a tool through `tool.model_dump(by_alias=True)` to hold on both.
-   [ ] **Run MCP Tests**: `cd tools/VamsMCP && pytest`, using the server's own virtual environment (tests mock the client; no live deployment needed; an add-on module's tests under `tests/addon/` pass a mocked client to its `register`). CI runs the same suite in the `vamsmcp-test` job. The `mcp` SDK requires Pydantic v2 while the VAMS backend requires v1, so installing this server into a shared environment breaks the entire backend test suite at collection. Assert the params that reach the `APIClient`, not just that the call happened — a dropped optional parameter is a silent server-default that no assertion on the return value catches.

**External connectors** — required whenever a command name, subcommand, option/flag, or `--json-output` response shape changes. Nothing catches connector drift at build or import time: a renamed flag fails at connector runtime with a non-zero CLI exit, and a renamed or removed JSON key silently yields a blank field, which is worse.

-   [ ] **Isaac Sim** (`isaacsim_vams_integration/vams/connector/isaacsim/vams_cli_service.py`): verify the argument lists passed to `subprocess.run` still match the CLI, and that each `@dataclass` field's `item.get("jsonKey", ...)` maps a key the command actually returns.
-   [ ] **Isaac Sim storage adapter** (`isaacsim_vams_integration/vams/connector/isaacsim/storage_adapter/server.py` and `token_helper.py`): unlike the other connector code it imports `vamscli` Python (`APIClient`, `route_path`, `API_DATABASE_ASSETS`, `list_databases`, `list_asset_files`, `download_asset_file`, `ProfileManager`, `get_authenticator`). A rename or signature change of those names breaks the Content window at runtime only, because its unit tests mock the client; it is not in `tools/VamsMCP/tests/api_coverage.py`.
-   [ ] **ArcGIS Pro** (`arcgispro-connector-for-vams/Services/VamsCliService.cs`): verify the interpolated argument strings, plus the `[JsonPropertyName("jsonKey")]` attributes in `Models/VamsModels.cs`.
-   [ ] **Map keys to the right command**: `file list` items and the `file info` response are **different shapes**. A listing item carries `dateCreatedCurrentVersion` and no `contentType`/`lastModified`; `file info` carries `contentType`/`lastModified` and no `dateCreatedCurrentVersion`. Mapping a key onto the wrong command yields a permanently empty value with no error.
-   [ ] **Guard ArcGIS computed properties**: a computed convenience property whose name matches a mapped JSON field (for example `Key` alongside `[JsonPropertyName("key")]`) **must** carry `[JsonIgnore]`. Deserialization runs with `PropertyNameCaseInsensitive`, so the collision throws `InvalidOperationException` while building type metadata and fails the entire response, not just that field.
-   [ ] **Keep `--profile` on every invocation, PREPENDED**: an omitted `--profile` resolves to whatever `profile switch` last recorded (see Profile Resolution), so a connector that skips the flag runs against another deployment. It is a group-level option, so a flag appended after the subcommand is rejected with Click's "no such option" — an argv-membership assertion passes while the command still fails at runtime. Both connectors prepend it centrally, in `_execute_command` and `ExecuteCommandAsync`; add it there rather than at each call site. `profile info <name>` takes the profile as a **positional** as well, which must track the configured name too.
-   [ ] **Keep credentials on stdin, never on argv**: the connectors pipe the password and the override token to `--password-stdin` / `--token-override-stdin` (see Credential Input). A connector-side flag rename is caught only by the paired suites — `tools/VamsCLI/tests/test_auth_secret_not_in_argv.py` and `isaacsim_vams_integration/tests/test_vams_cli_service_secrets.py` — because the connectors do not import the package.
-   [ ] **Validate the command surface**: confirm every group/subcommand/flag the connectors pass still resolves (walk `cli.commands[group].commands[cmd].params`), then spot-check a live `--json-output` response for the keys each connector parses.

**Agent skill:**

-   [ ] **Review the Agent Skill**: `tools/VamsAgentSkill/SKILL.md` self-discovers commands via `vamscli --help`, so ordinary command additions need no edit. Update it only when a **structural** rule changes: entity creation/deletion ordering, identifier semantics, permission scoping, or a new mutating command category.

Reverse direction applies too: if working on the MCP server or a connector reveals a missing or incorrect `APIClient` method, fix it in the CLI rather than hand-rolling raw requests in the consumer.

## 🔧 **Implementation Standards** (numbered "Standard N"; the Mandatory Rules below keep "Rule N")

### **API Endpoint Management**

#### **Standard 1: All API Endpoints in Constants**

```python
# ✅ CORRECT - Add to constants.py
API_LOGIN_PROFILE = "/auth/loginProfile"
API_DATABASE_ASSETS = "/database/{databaseId}/assets"
API_UPLOADS = "/uploads"

# ❌ INCORRECT - Don't hardcode in methods
def list_database_assets(self, database_id):
    return self.get(f"/database/{database_id}/assets")  # BAD
```

In a fork, the fork's paths go in `vamscli/custom_constants.py` instead (see [Fork Extension Points](#fork-extension-points-commands-client-methods-mcp-tools)).

#### **Standard 2: Import Constants in API Client**

```python
# ✅ CORRECT - Import from constants
from ..constants import API_LOGIN_PROFILE, API_DATABASE_ASSETS

# ✅ CORRECT - Use constants in methods; a value joined onto a prefix constant is one segment
def call_login_profile(self, user_id: str):
    endpoint = f"{API_LOGIN_PROFILE}/{_path_segment(user_id)}"
    return self.get(endpoint)
```

#### **Fork Extension Points (commands, client methods, MCP tools)**

An add-on is optional, upstream-maintained code enabled by configuration: it either integrates VAMS with an external solution deployed and run separately (Garnet Framework, Physna), supplying the VAMS-side components, or is a stand-alone non-core component that VAMS deploys in full when enabled (the licensed VNTANA and VEERUM viewers). Custom is fork code, which upstream ships empty. Upstream functionality goes in the add-on lane when it integrates an external solution, depends on an AWS service outside the tier-1 set, or implements a use-case lens for an industry; viewers and pipelines (with the pipeline system that runs them) keep their own lanes, and a fork uses the custom lane. The tier-1 AWS services are Amazon S3, DynamoDB, API Gateway, Lambda, IAM, Cognito, CloudFront, Application Load Balancer, Route 53, Amazon VPC and its endpoints, CloudFormation, AWS KMS, Step Functions, EventBridge, SQS, SNS, Secrets Manager, Systems Manager Parameter Store, CloudWatch, CloudTrail, AWS WAF and Certificate Manager. Search (Amazon OpenSearch Service) and the maps (Amazon Location Service) are core today and move to the add-on lane later, vector search (query-time Amazon Bedrock embedding, `app.vectorSearch.enabled`) is a recorded core exception behind its switch, and the AWS Deadline Cloud pipeline execution type (`app.pipelines.deadlineCloudExecutionTypeEnabled`) stays core as part of the optional pipeline system; no new feature that needs one of those services joins them in core. Every add-on has an on/off toggle in configuration and is off by default, except the Asset Data Catalog add-on, which is on by default in the commercial templates and off in the GovCloud and EU Sovereign templates. Definition, exemptions and current add-ons: `documentation/docusaurus-site/docs/developer/addons-overview.md`.

A fork adds CLI commands and MCP tools without editing `main.py`, `constants.py`, `utils/api_client.py` or `tools/VamsMCP/vams_mcp/server.py`. Each splices in a fork-owned file that upstream ships empty and never edits:

-   `vamscli/custom_constants.py` — the fork's `API_*` paths and `FEATURE_CUSTOM_*` names. It imports nothing from `vamscli`, so the files below can import it without a cycle. `tests/test_constants_contract.py` checks each path against the backend route lists (including `backend/backend/custom/customApiRoutes.py`) and each feature name against `infra/common/customAppFeatures.ts`.
-   `vamscli/utils/custom_api_client.py` — `CustomAPIClientMixin`, which `APIClient` inherits; its methods get the core retry/backoff and typed errors and the MCP server reaches them as `CLIENT.api.<method>`. It must not import from `vamscli.commands`, and it takes `route_path` from `vamscli/utils/request_paths.py`, not from `api_client`, which imports the mixin at its top.
-   `vamscli/commands/custom/__init__.py` — `CUSTOM_COMMANDS`; `main.py` registers each entry on the root `cli` group after every core command, and raises at import on a name that is already registered, so a custom command never replaces a core one (`tests/test_custom_commands.py`).
-   `tools/VamsMCP/vams_mcp/custom_tools.py` — `register_custom_tools(mcp, client, config, tool_result)`, called once by `server.py` after the destructive block and after `register_addon_tools(...)`; gate write/destructive tools on `config.enable_writes` / `config.enable_destructive`. A custom tool with the name of a core or add-on tool is not registered: the MCP SDK keeps the first registration and logs `Tool already exists: <name>` (`tools/VamsMCP/tests/test_custom_tools.py` and `test_addon_tools.py`).

A `CustomAPIClientMixin` method with the name of an `APIClient` method is never called, because `APIClient` comes first in the MRO; `tests/test_custom_api_client.py` fails on such a name. Names prefixed `custom-` (commands) and `custom_` (tools) are recommended, not enforced. Add-on endpoint paths, feature-switch names and shared messages live in `vamscli/addon_constants.py` (the switches mirroring `infra/common/addonAppFeatures.ts`) and are re-exported from `constants.py`; the contract test checks core, add-on and custom constants against their route lists and enums in both directions. Walkthrough: `documentation/docusaurus-site/docs/developer/customizing-vams.md`.

#### **Add-on Commands and MCP Tools**

An add-on's commands, client methods and MCP tools use an add-on lane that mirrors the fork lane above. Upstream edits these files when it ships an add-on with commands or tools; a fork does not:

| What                                      | Add-on file                                                                                                                                    | Spliced in by                                                                                                                                        |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| Endpoint paths, switches, shared messages | `vamscli/addon_constants.py` (`API_*`, `FEATURE_*`, the messages the commands and MCP tools share)                                             | `constants.py` re-exports every name                                                                                                                 |
| API client methods                        | one mixin per add-on in `vamscli/utils/addon/<addon>_api_client.py`, aggregated by `vamscli/utils/addon_api_client.py` (`AddonAPIClientMixin`) | `class APIClient(AddonAPIClientMixin, CustomAPIClientMixin)`: a name resolves to the core method, then an add-on's, then a fork's                    |
| Exceptions                                | `vamscli/utils/addon/<addon>_exceptions.py`, `BusinessLogicError` subclasses                                                                   | imported by the add-on's commands and client mixin                                                                                                   |
| Command groups                            | `vamscli/commands/addon/<group>.py`, listed in `commands/addon/__init__.py` (`ADDON_COMMANDS`)                                                 | `main.py` registers them after every core command and before `CUSTOM_COMMANDS`, and raises at import on a name that is already registered            |
| MCP tools                                 | one module per add-on in `tools/VamsMCP/vams_mcp/addon_tools/`, listed in `ADDON_TOOL_MODULES` (`addon_tools/__init__.py`)                     | `server.py` calls `register_addon_tools(mcp, CLIENT, CONFIG, tool_result)` once, after the destructive block and before `register_custom_tools(...)` |

-   `commands/addon/__init__.py` imports each module whole (`from . import edh`), so `vamscli.commands.addon.edh` names the module that `generic_command_mocks('addon.edh')` patches rather than its command group.
-   A client mixin imports from `..exceptions` and `...addon_constants`, never from `vamscli.commands`; a helper that needs a function of `api_client.py` imports it inside the function, since `api_client.py` imports the mixin.
-   An add-on's top-level group is a `vamscli.utils.addon_group.AddonGroup` (`@click.group(cls=AddonGroup, feature_switch=FEATURE_<ADDON>)`): `vamscli --help` lists it only when the feature-switch snapshot of the invocation's profile (`--profile`, read off argv because Click handles `--help` first, else the active profile) carries the switch, a local read with no request. The group stays registered, so `vamscli <group> ...` runs and each command refuses with `@requires_feature`. A command of an optional add-on feature checks the add-on's switch first (`requires_edh_feature` in `edh.py`), so with the whole add-on off it names the add-on (`tests/addon/test_edh_help_listing.py`).
-   No add-on tool name appears in core MCP server code, lookup tables included (`infra/test/addon/addonCoreSeparation.test.ts`): an add-on module declares what the core needs, such as `OUTCOME_CHECKS` (the read tool that checks a timed-out non-read call), and `addon_tools/__init__.py` merges it in (`addon_outcome_checks()`).
-   An add-on tool module declares its add-on's switch in `FEATURE`; `register_addon_tools` registers the module only when the profile's snapshot at server start carries it, so a deployment without the add-on lists none of its tools (enabling it later takes `vamscli auth login` and a server restart). Tests reload the server through the `server_with_switches` fixture of `tools/VamsMCP/tests/conftest.py`.
-   An add-on tool module's `register(mcp, client, config, tool_result)` defines each tool with `@mcp.tool(title="...", annotations=<CONST>)` then `@tool_result`: the reads directly in its body, write tools under `if config.enable_writes:` and destructive tools under `if config.enable_destructive:`. It calls `client.api.<method>`, whose add-on methods live in the CLI's add-on mixin. The MCP SDK keeps the first registration of a name, so a core tool wins over an add-on tool and an add-on tool over a custom one. A feature-gated tool opens with the `client.require_feature(...)` pre-flight (Step 9).
-   Guards: `tests/test_addon_commands.py` (registration; a core name refused; a custom command named like an add-on command refused), `tests/test_addon_api_client.py` (MRO order; no add-on method shadowed by a core one or shared with another add-on mixin or `CustomAPIClientMixin`), `tests/test_constants_contract.py` (add-on paths against `backend/backend/common/addonApiRoutes.py`, switches against `infra/common/addonAppFeatures.ts`), `tests/test_api_client_global_error_guards.py`, which parses every class in `APIClient.__mro__`, and, in `tools/VamsMCP`, `tests/test_addon_tools.py`: the hook's placement and, for every module, each tool directly in `register` or directly under one of its two gates, the decorator order, a title and its tier's annotation constant, and the pre-flight as its first statement, no mutating `client.api` method, raw verb or `client.post_json` in the read section, every `client.api.<method>` present on `APIClient`, no name a core tool or another add-on uses, and the module listed in `ADDON_TOOL_MODULES`. These layout guards are durable; do not mark them temporary.

##### **EDH Workstations**

-   `edh` (`commands/addon/edh.py`) has the `workstation`, `catalog`, `admin` (`images`, `ami-recipe`, `instances`, `capacity`, `capacity-reservation`, `health`, `settings`) and `container` sub-groups. Every command stacks `@requires_feature(FEATURE_EDH_WORKSTATIONS, ...)` after `@requires_setup_and_auth` (`container` uses `FEATURE_EDH_CONTAINERS`, `admin ami-recipe` uses `FEATURE_EDH_AMI_RECIPES`); the switch is a login-time snapshot. The three refusal sentences (`EDH_*_DISABLED_MESSAGE` in `addon_constants.py`) are the ones the MCP server's EDH pre-flight reports.
-   `EdhAPIClientMixin` (`utils/addon/edh_api_client.py`): every method passes `raise_http_errors=True`, because with the default `_make_request` converts a 404/400/5xx into a generic `APIError` before the method's own handler runs. `_edh_error` maps a 403 the methods read themselves to `PermissionDeniedError("Access forbidden. " + message)` and a 401 to `AuthenticationError`, and `_edh_session_id` checks a workstation id (one path segment, the service's `id_pattern`) before any request. The list routes return every row in one `{"Items": [...]}` page, so the commands take no paging options and the MCP tools use neither `paginate()` nor `unwrap_message()`.
-   `utils/addon/edh_exceptions.py` holds the `EdhError` family; the class names are the `error_type` that `--json-output` and the MCP tools report. `EdhOutcomeUnknownError` carries `json_fields` `{"outcomeUnknown": True}` and `EdhStartInProgressError` `{"startInProgress": True}` on the class, the flags the API's own error body sets, which `@tool_result` passes through.
-   Start, stall and stop: `edh workstation start --wait` polls for up to `START_WAIT_TIMEOUT_SECONDS` (600) and exits 1 with `EdhStartStalledError` (`{"waitOutcome": "stalled"}`) as soon as it reads a start the sweep recorded `START_STALLED`. `list` and `get` print `STALLED` for `START_STALLED` and for `LAUNCH_STALLED` (a new launch EDH has not placed after 3 hours; `get` adds the `edh workstation delete` line, its way out), and a stall outranks `DESKTOP_ERROR`; the service never writes `LAUNCH_STALLED` with `DESKTOP_ERROR`, since EDH's `error` on a launch that never ran makes it `ORPHANED`. `EdhDesktopErrorError` (`{"code": "DESKTOP_ERROR"}`) is the `409` of a connect, desktop sign-in or start of a workstation that has run which EDH reports in error. `edh workstation stop` asks unless `--yes` is passed (`--json-output` without `--yes` exits 1 with one `Confirmation required` object), and the MCP tool `stop_edh_workstation(session_id, confirm=False)` sends nothing until `confirm=True`; the API refuses a stop of a `LAUNCH_STALLED` launch with a `409` naming Delete. The full rules: `tools/VamsCLI/CLAUDE.md` ("Add-on Commands"), `tools/VamsMCP/CLAUDE.md` ("Add-on Tools") and their mirror in `.kiro/steering/ADDON_EDH_WORKSTATIONS.md`.
-   `edh workstation connect` prints only the DCV host in CLI mode; the `connectionUrl`, which carries a session auth token, is returned only with `--json-output`. `--show-sign-in` adds the desktop sign-in under `signIn` (a Windows user name and password, a directory account's user name, or for Linux that no password is needed), which no MCP tool reads.
-   `addon_tools/edh.py` holds 18 read, 17 write and 8 destructive tools, pre-flighting `FEATURE_EDH_CONTAINERS` (container tools), `FEATURE_EDH_AMI_RECIPES` (AMI recipe tools) or `FEATURE_EDH_WORKSTATIONS` (the rest). The nine compute tools (`create_edh_workstation`, `renew_edh_workstation`, `start_edh_workstation`, `stop_edh_workstation`, `stop_edh_admin_instance`, `submit_edh_container_job`, `start_edh_ami_recipe_build`, `deactivate_edh_admin_instance`, `kill_edh_container_job`) stay out of `autoApprove`. `get_edh_workstation_connect` changes no stored data but issues the DCV `connectionUrl`, so it is the one read placed in the write tier (behind `VAMS_ENABLE_WRITES`) and never enters `autoApprove`. No tool calls `get_edh_workstation_os_sign_in`.
-   Tests: `tests/addon/test_edh.py` and `tests/addon/test_edh_client.py` (CLI), `tests/addon/test_edh_tools.py` (MCP). The command details and the add-on's other components: `.kiro/steering/ADDON_EDH_WORKSTATIONS.md`; option semantics, output and error texts: `documentation/docusaurus-site/docs/developer/addon/edh-workstations/cli-commands.md` and `cli-troubleshooting.md`.

#### **Compliance Client and Command Details**

Mirrors the compliance entries of `tools/VamsCLI/CLAUDE.md` "Command Groups"; the command list itself is under "Command Groups" above.

-   Every compliance call goes through `APIClient._compliance_request` with an endpoint built by `route_path`, like every other core method: each id is one path segment and reaches the API as typed, a deleted database's `<databaseId>#deleted` included (the client encodes the `#`, and any `/`, `?` or `%`, in a path value, so `%23` typed is sent as the literal characters `%23`), and a `/` in an id never addresses another route. A new compliance client method calls `_compliance_request`, not `get`/`post` directly (D134). The MCP compliance tools reach the API only through these methods.
-   A database `compliance bind` or `unbind` answers 202 and is applied in the background: the command prints the change's `apply` (`format_binding_change`), and `--wait` follows it with the binding read (`COMPLIANCE_BINDING_APPLY_POLL_DELAYS`, `--wait-timeout`, default `DEFAULT_COMPLIANCE_BINDING_WAIT_TIMEOUT`). It exits 1 unless the change was applied: a read that names another change, or none, is the change replaced (`replacedBy`, never a timeout), and a read that answers the database not found after the change was accepted is the change failing (`COMPLIANCE_BINDING_APPLY_DATABASE_DELETED_REASON`, D171).
-   `compliance bind` prints `✓ Nothing changed.` when the API answers `changed: false`. `compliance state` prints an `Awaiting Re-evaluation:` line for a quarantined record a binding change reached (`awaitingReevaluationSince` / `awaitingReevaluationSchema`), or whose evaluation waits for its pipeline rules (`awaitingReevaluationReason` `evaluationPending`, with its own wording).
-   `compliance schema create|update` surfaces the pipeline-rule run-rights refusal as the existing `PermissionDeniedError` (`Access forbidden. Not authorized to run the workflow of pipeline rule rules[<n>]`): `_make_request` raises on 403 before any command-level mapping, so do not add one.
-   Paging: `cascade list` (`cascades`), `bindings` (`assetOverrides`), `state -d` (`assets`), `quarantine list` (`quarantinedAssets`), `evaluations` and `audit` (`entries`) page on `maxItems` + `startingToken` with a `NextToken`, exposed as `--max-items` (an IntRange to the route cap) and `--starting-token`. The caps are `MAX_COMPLIANCE_LISTING_PAGE_SIZE` (200) for `cascade list` and `click.IntRange(1, MAX_COMPLIANCE_AUDIT_PAGE_SIZE)` (200, the route's cap) for `audit`. `cascade create --no-approval` and `approve` return 202 with `state` `executing`; poll `cascade get` until `completed` or `aborted` (`abortReason`).

##### **Asset Data Catalog**

-   `data-catalog` (`commands/addon/data_catalog.py`) has `status`, `schema`, `reprocess` and the `query` sub-group (`start`, `status`, `cancel`, `results`, `resolve`). Every command stacks `@requires_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)` after `@requires_setup_and_auth`; the switch is a login-time snapshot. `schema` and `query start` take the asset route with `-a` and the database route without it. `query start --wait` polls 1, 2, 4, 8 s, then every 10 s (`_poll_delays`), up to `--timeout` (900 s); a FAILED or CANCELLED query and a timed-out wait exit 1, and a timed-out query is left running.
-   `DataCatalogAPIClientMixin` (`utils/addon/data_catalog_api_client.py`) passes `raise_http_errors=True`, builds every path with `route_path`, and maps a non-2xx response by the body's `code` (`_api_error_code`) through `DATA_CATALOG_ERROR_CLASSES`; the add-on's two 429 refusal texts are in `ADDON_BUSINESS_REFUSAL_429_MESSAGES` (`addon_constants.py`), so a query refused for the concurrency limit or the scan budget is sent once and reaches that mapping.
-   The exceptions (`utils/addon/data_catalog_exceptions.py`) carry `json_fields` `{"code"}`, plus `retryAfterSeconds` on the two 429 classes; the class names are the `error_type` that `--json-output` and the MCP tools report.
-   The `--where` shorthand compiles to the query DSL locally, and no command sends SQL; `--json-output` prints the body unchanged, and no code path converts a result number (`float`, `parse_float`), so large integers keep every digit.
-   MCP: `vams_mcp/addon_tools/data_catalog.py` holds the add-on's tools (reads, and the compute tools `reprocess_asset_data_catalog` and `cancel_data_catalog_query` under `enable_writes`) in the `data-catalog` tool set. `query_asset_data_catalog` and `query_database_data_catalog` are billed reads kept out of `autoApprove`; the results tool pages by `rows` and the resolve tool by `files`.
-   Tests: `tests/addon/test_data_catalog.py`, `test_data_catalog_client.py` and `test_data_catalog_help_listing.py` in the CLI, and `tools/VamsMCP/tests/addon/test_data_catalog_tools.py` for the MCP tools.

### **Command Implementation Standards**

#### **Standard 3: Command File Organization**

```python
# ✅ CORRECT - One command group per file
# commands/assets.py
@click.group()
def assets():
    """Asset management commands."""
    pass

@assets.command()
@requires_setup_and_auth
def list_assets():
    """List user assets."""
    pass
```

#### **Standard 4: Required Decorators and Imports**

```python
# ✅ CORRECT - Always import decorators from utils.decorators
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context

# ✅ CORRECT - Always use @requires_setup_and_auth for API commands
@auth.command()
@click.option('-u', '--username', required=True)
@click.pass_context
@requires_setup_and_auth
def login(ctx: click.Context, username: str):
    """Authenticate with VAMS."""
    # Use the imported helper function
    profile_manager = get_profile_manager_from_context(ctx)
    pass

# ❌ INCORRECT - Don't create new decorator functions in command files
def requires_setup_and_auth(func):  # VIOLATION - use existing decorator
    pass

# ❌ INCORRECT - Don't create new helper functions in command files
def get_profile_manager_from_context(ctx):  # VIOLATION - use existing helper
    pass

# ❌ INCORRECT - Don't fall back to the default profile when resolving which profile to use
profile_manager = ProfileManager(DEFAULT_PROFILE_NAME)  # VIOLATION - ignores `profile switch`
```

### Profile Resolution

An explicit `--profile` wins; otherwise the profile recorded in `active_profile.json` by
`vamscli profile switch` is used; the default profile applies only when no marker exists.
`read_active_profile_name()` (module level in `utils/profile.py`) performs that lookup.

Never resolve a profile by falling back to `DEFAULT_PROFILE_NAME`, and never give the global
`--profile` option a Click `default=`. A Click default makes Click pass that name even when the flag
is absent, so the callback cannot tell "omitted" from "explicitly asked for the default profile" —
`profile switch` then silently becomes a no-op and every command runs against whatever deployment the
default profile points at, while still reporting success. A bare `ProfileManager()` or
`APIClient(url)` has the same effect. Guarded by `tests/test_active_profile_resolution.py`.

`APIClient(base_url, bearer_token=token)` (#1338) is the one client that reads no profile: a process
that serves several users (a remote MCP server) builds one per request from the caller's own token,
held in memory on that instance, never saved and never refreshed (a 401 or authorizer deny is raised
after one send). CLI commands never use it. Guarded by `tests/test_api_client_injected_token.py`.

A hint printed to the user names a command Click accepts. `--profile`, `--verbose` and `--version`
are root-group options and go **before** the subcommand (`vamscli --profile <name> setup <url>`);
token-override guidance names `auth set-override -u <user-id> --token-stdin` or
`auth login --user-id <user-id> --token-override-stdin` — there is no root `--token-override`.
`tests/test_setup_check.py` scans the CLI, MCP and connector sources for any `vamscli --<opt>` that
is not a root option. The setup gate (`check_setup_required` in `main.py`) reads the invoked
top-level command off `sys.argv`, skipping root options and the value of `--profile`, and exempts
`setup`, `version` and the `profile` group — the commands its own hint sends the user to. A new
command that must run before setup is added to `_SETUP_EXEMPT_COMMANDS`.

```python
# ✅ CORRECT
from ..utils.profile import read_active_profile_name
profile_manager = ProfileManager(read_active_profile_name())

# ✅ CORRECT - Include comprehensive help
@click.command()
def my_command():
    """
    Brief description of what the command does.

    Longer description with details about the command's functionality.

    Examples:
        vamscli my-command --option value
        vamscli my-command --help
    """
    pass
```

### Credential Input

The OS process table publishes every argument of a running process — `/proc/<pid>/cmdline` and
`ps -ef` on Linux, Task Manager's command-line column on Windows — to any other local account,
including one with no VAMS entitlement. A command that accepts a password, token, or API key as an
**option value only** therefore has no safe non-interactive form, and the CLI's two external
connectors are non-interactive by construction.

`auth login` pairs each credential option with a stdin flag: `-p/--password` with `--password-stdin`,
`--token-override` with `--token-override-stdin`. Follow that shape for any new credential input:

-   Read the secret with `read_secret_from_stdin()` (`commands/auth.py`). It reads `sys.stdin.buffer`
    and decodes UTF-8, because the writer is usually another process and a text-mode read would use
    the console code page, which differs on the two ends. Only CR and LF are stripped, so a
    credential ending in a space survives.
-   Reject the stdin flag combined with its option form, and reject an empty payload — an empty pipe
    otherwise authenticates with an empty secret, or saves an override token that 401s on every call.
-   **Keep the option form working**; existing scripts and integrations depend on it. Say in its
    `help` text that it is discouraged and why, and document the stdin form as the recommended one in
    `documentation/docusaurus-site/docs/cli/commands/setup-and-auth.md`.

Guarded by `tests/test_auth_secret_not_in_argv.py`.

### **Error Handling Standards**

#### **Standard 5: Custom Exception Hierarchy**

```python
# ✅ CORRECT - Create specific exceptions
class AssetNotFoundError(VamsCLIError):
    """Raised when an asset is not found."""
    pass

# ✅ CORRECT - Use specific exceptions
if not asset_exists:
    raise AssetNotFoundError(f"Asset '{asset_id}' not found")
```

#### **Standard 6: User-Friendly Error Messages**

```python
# ✅ CORRECT - Clear, actionable error messages with JSON output support
from ..utils.json_output import output_error

@command.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
def my_command(json_output: bool):
    try:
        result = api_client.get_asset(asset_id)
    except AssetNotFoundError as e:
        output_error(
            e,
            json_output,
            error_type="Asset Error",
            helpful_message="Use 'vamscli assets list' to see available assets."
        )
        raise click.ClickException(str(e))

# Note: For styled output, use click.secho instead of click.echo(click.style(...))
# ✅ CORRECT - Using click.secho
click.secho("✓ Success!", fg='green', bold=True)
click.secho("⚠️  Warning!", fg='yellow', bold=True)
click.secho("✗ Error!", fg='red', bold=True, err=True)

# ❌ INCORRECT - Don't use click.echo with click.style
click.echo(click.style("✓ Success!", fg='green', bold=True))  # Use click.secho instead
```

### **Testing Standards**

#### **Standard 7: Comprehensive Test Coverage**

```python
# ✅ CORRECT - Test class organization
class TestAssetCommands:
    """Test asset management commands."""

    def test_list_assets_success(self):
        """Test successful asset listing."""
        runner = CliRunner()
        result = runner.invoke(cli, ['assets', 'list'])
        assert result.exit_code == 0

    def test_list_assets_no_auth(self):
        """Test asset listing without authentication."""
        runner = CliRunner()
        result = runner.invoke(cli, ['assets', 'list'])
        assert result.exit_code == 1
        assert 'Authentication required' in result.output
```

#### **Output Encoding Is Set by the CLI, and a Fixture Must Not Paper Over It**

The CLI prints Unicode status indicators (`✓`, `✗`, `●`) throughout its human-readable output, and
`main._use_utf8_output()` reconfigures `sys.stdout`/`sys.stderr` to UTF-8 with `errors="replace"` at the
entry point. Without that, Python takes the encoding from the locale whenever stdout is not a console —
`cp1252` on a default Windows install — and every redirect or pipe raised `UnicodeEncodeError`.

Two testing consequences:

-   **`CliRunner` cannot observe this class of defect.** It replaces `sys.stdout` with an in-memory
    buffer that has no code page, so encoding behaviour must be exercised by spawning
    `python -m vamscli.main` as a subprocess (which brings its own config-home requirement, because the
    setup gate is live outside pytest).
-   **Never set `PYTHONIOENCODING=utf-8` in a fixture to make glyphs encode.** Doing so fixes the symptom
    for the suite and leaves the defect in production — which is exactly how it survived a full release.
    A test covering output encoding forces a legacy code page instead, and carries a positive control
    asserting a non-`cp1252` character really reaches stdout so it cannot pass vacuously. See
    `tools/VamsCLI/tests/test_output_encoding.py`.

Mirrors `tools/VamsCLI/CLAUDE.md` Rule 9.

## 📝 **Development Templates**

### **New Command Template**

```python
"""[Command group] commands for VamsCLI."""

import click

from ..utils.api_client import APIClient
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context
from ..utils.json_output import output_status, output_result, output_error
from ..utils.exceptions import [SpecificBusinessLogicError]


@click.group()
def [command_group]():
    """[Command group description]."""
    pass


@[command_group].command()
@click.option('-u', '--user-id', help='User ID if required')
@click.option('--option-name', help='Option description')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def [command_name](ctx: click.Context, user_id: str, option_name: str, json_output: bool):
    """
    Brief command description.

    Detailed description of what the command does and how to use it.

    Examples:
        vamscli [command_group] [command_name] --option-name value
        vamscli [command_group] [command_name] --option-name value --json-output
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Status messages only in CLI mode
        output_status("Processing request...", json_output)

        # Focus on business logic only
        result = api_client.[api_method]()

        # Output result (JSON or CLI formatted)
        output_result(
            result,
            json_output,
            success_message="✓ Operation successful!",
            cli_formatter=lambda r: f"Details: {r}"
        )

        return result

    except [SpecificBusinessLogicError] as e:
        # Only handle command-specific business logic errors
        output_error(
            e,
            json_output,
            error_type="[Error Type]",
            helpful_message="Use 'vamscli [related-command]' for more information."
        )
        raise click.ClickException(str(e))
```

### **New API Method Template**

```python
def [api_method_name](self, [parameters]) -> [ReturnType]:
    """
    [Method description].

    Args:
        [parameter]: [Description]

    Returns:
        [Description of return value]

    Raises:
        [SpecificError]: [When this error occurs]
        APIError: [When API calls fail]
    """
    try:
        endpoint = f"{[API_CONSTANT]}/{[parameter]}"
        response = self.[http_method](endpoint, include_auth=True)

        return response.json()

    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 404:
            raise [SpecificError](f"[Resource] not found: {[parameter]}")
        elif e.response.status_code == 401:
            # _make_request raises a 403 itself as RequestBlockedError, PermissionDeniedError,
            # TokenExpiredError or, for an unrouted path, APIError, so only a 401 reaches this
            # handler as an HTTPError
            raise AuthenticationError(f"Authentication failed: {e}")
        else:
            raise APIError(f"[API operation] failed: {e}")

    except GlobalInfrastructureError:
        raise

    except Exception as e:
        raise APIError(f"Failed to [operation]: {e}")
```

### **Test Template**

```python
"""Test [command group] functionality."""

import json
import pytest
import click
from unittest.mock import Mock, patch
from click.testing import CliRunner

from vamscli.main import cli
from vamscli.utils.exceptions import (
    [SpecificError], AuthenticationError, APIError
)


# File-level fixtures for command-group-specific testing patterns
@pytest.fixture
def command_group_command_mocks(generic_command_mocks):
    """Provide command-group-specific command mocks.

    This fixture uses the global generic_command_mocks factory to create
    mocks specifically configured for command-group command testing.

    Returns:
        context manager: Context manager that yields mocks dictionary
    """
    return generic_command_mocks('command_module')


@pytest.fixture
def command_group_no_setup_mocks(no_setup_command_mocks):
    """Provide command-group command mocks for no-setup scenarios.

    Returns:
        context manager: Context manager that yields mocks dictionary
    """
    return no_setup_command_mocks('command_module')


class Test[CommandGroup]Command:
    """Test [command group] [command] command."""

    def test_[command]_help(self, cli_runner):
        """Test [command] command help."""
        result = cli_runner.invoke(cli, ['[command-group]', '[command]', '--help'])
        assert result.exit_code == 0
        assert '[Expected help text]' in result.output
        assert '--option' in result.output

    def test_[command]_success(self, cli_runner, command_group_command_mocks):
        """Test successful [command] execution."""
        with command_group_command_mocks as mocks:
            mocks['api_client'].api_method.return_value = {
                'success': True,
                'message': 'Operation completed successfully'
            }

            result = cli_runner.invoke(cli, [
                '[command-group]', '[command]',
                '--option', 'value'
            ])

            assert result.exit_code == 0
            assert '✓ [Expected success message]' in result.output

            # Verify API call
            mocks['api_client'].api_method.assert_called_once()

    def test_[command]_no_setup(self, cli_runner, command_group_no_setup_mocks):
        """Test [command] without setup."""
        with command_group_no_setup_mocks as mocks:
            result = cli_runner.invoke(cli, [
                '[command-group]', '[command]',
                '--option', 'value'
            ])

            assert result.exit_code == 1
            assert 'Configuration not found' in result.output
            assert 'vamscli setup' in result.output

    def test_[command]_error_handling(self, cli_runner, command_group_command_mocks):
        """Test [command] error handling."""
        with command_group_command_mocks as mocks:
            mocks['api_client'].api_method.side_effect = [SpecificError]("Specific error occurred")

            result = cli_runner.invoke(cli, [
                '[command-group]', '[command]',
                '--option', 'value'
            ])

            assert result.exit_code == 1
            assert '✗ [Error Type]' in result.output
            assert 'Specific error occurred' in result.output


class Test[CommandGroup]UtilityFunctions:
    """Test [command group] utility functions."""

    def test_utility_function(self):
        """Test utility function."""
        from vamscli.commands.[command_module] import utility_function

        result = utility_function(['input', 'data'])
        assert result == ['expected', 'output']


if __name__ == '__main__':
    pytest.main([__file__])
```

## 🚨 **Mandatory Rules**

### **Rule 1: API Endpoints MUST be in Constants**

```python
# ✅ ALWAYS DO THIS - Add to constants.py
API_DATABASE_ASSETS = "/database/{databaseId}/assets"
API_UPLOADS = "/uploads"
API_UPLOAD_STATUS = "/uploads/{uploadId}"

# ❌ NEVER DO THIS - Hardcoded endpoints
def list_database_assets(self, database_id):
    return self.get(f"/database/{database_id}/assets")  # VIOLATION
```

An add-on's paths go in `vamscli/addon_constants.py` and, in a fork, the fork's in `vamscli/custom_constants.py`; the contract test below checks both the same way.

**Every `API_*` path constant must also name a route the backend actually registers.** `constants.py` is the authority a new consumer trusts, so a path the backend never declared is a trap that fails only at runtime against a live deployment: API Gateway rejects an unmatched path before any handler runs, so neither import nor build catches it, and API Gateway answers `403 Missing Authentication Token`, which the CLI reports as `No deployed API route matches <METHOD> <path>` rather than a permission failure. `tests/test_constants_contract.py` cross-checks every constant against the `ApiRoute` declarations in `backend/backend/common/apiRoutes.py` (and `common/addonApiRoutes.py` and `custom/customApiRoutes.py` for the lane constants).

Two such constants shipped in this release — one formatted by a live `APIClient` method (so the request really was rejected), and one imported but never formatted (dead, but reading like working code). A third case is a dead _name_ rather than a dead _path_: two constants holding the same registered path, one unused, differing by a single character. That one passes the cross-check by construction, so it stays a review concern rather than a mechanical one.

A constant used as a path **prefix** — concatenated at the call site rather than formatted, as `API_LOGIN_PROFILE` is above — needs an entry in `_PREFIX_ONLY_CONSTANTS` naming why. Prefer a format-string constant matching a registered route: the exemption list is the one place this check can be widened, so each entry has to earn its place.

### **Rule 2: Commands MUST Use @requires_setup_and_auth**

```python
# ✅ CORRECT - API commands must have decorator
@assets.command()
@requires_setup_and_auth
def list_assets():
    """List user assets."""
    pass

# ❌ INCORRECT - Missing decorator for API command
@assets.command()
def list_assets():  # VIOLATION - needs @requires_setup_and_auth
    pass
```

### **Rule 3: Authentication/Setup Checks MUST be Included**

```python
# ✅ CORRECT - Always check setup
def my_command():
    profile_manager = ProfileManager()

    if not profile_manager.has_config():
        raise click.ClickException(
            "Configuration not found. Please run 'vamscli setup <api-gateway-url>' first."
        )
```

### **Rule 4: Error Handling MUST be Comprehensive**

```python
# ✅ CORRECT - Handle specific errors with JSON output support
from ..utils.json_output import output_error

@command.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
def my_command(json_output: bool):
    try:
        result = api_client.get_asset(asset_id)
    except AssetNotFoundError as e:
        output_error(e, json_output, error_type="Asset Error")
        raise click.ClickException(str(e))
    except AuthenticationError as e:
        output_error(e, json_output, error_type="Auth Error")
        raise click.ClickException(str(e))
    except Exception as e:
        output_error(e, json_output, error_type="Unexpected Error")
        raise click.ClickException(str(e))
```

### **Rule 5: Tests MUST be Written**

```python
# ✅ CORRECT - Test both success and failure
def test_command_success(self):
    """Test successful command execution."""
    # Test implementation

def test_command_no_setup(self):
    """Test command without setup."""
    # Test implementation

def test_command_auth_failure(self):
    """Test command with authentication failure."""
    # Test implementation
```

### **Rule 6: Profile Support MUST be Implemented for New Commands**

All new commands that require API access or configuration MUST support the profile system:

#### **Profile Integration Requirements:**

-   [ ] **Add @click.pass_context**: All profile-aware commands need context access
-   [ ] **Use get_profile_manager_from_context()**: Get ProfileManager from context
-   [ ] **Update Error Messages**: Include profile name in error messages
-   [ ] **Test Profile Integration**: Test commands with different profiles

#### **Profile-Aware Command Pattern:**

```python
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context
from ..utils.json_output import output_status, output_result, output_error

@command_group.command()
@click.option('--required-param', required=True, help='Required parameter')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def new_command(ctx: click.Context, required_param: str, json_output: bool):
    """Command description with profile support."""
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Status messages only in CLI mode
        output_status("Processing request...", json_output)

        # Focus on business logic only
        result = api_client.some_operation(required_param)

        # Output result (JSON or CLI formatted)
        output_result(result, json_output, success_message="✓ Operation successful!")

    except SomeBusinessLogicError as e:
        # Only handle command-specific business logic errors
        output_error(e, json_output, error_type="Business Logic Error")
        raise click.ClickException(str(e))
```

#### **Profile System Architecture:**

```
~/.config/vamscli/
├── profiles/
│   ├── default/           # Default profile name
│   ├── production/        # Production environment profile (example)
│   └── staging/          # Staging environment profile (example)
└── active_profile.json   # Tracks current active profile
```

### **Rule 7: Documentation MUST be Updated Across All Files**

When making changes, update the appropriate documentation files:

#### **Documentation File Mapping:**

All CLI documentation lives in the Docusaurus documentation site at `documentation/docusaurus-site/docs/cli/`.

**Docusaurus documentation site** (`documentation/docusaurus-site/docs/cli/`) is the single source of truth for all CLI documentation:

-   **Command changes** → Update the relevant page in `documentation/docusaurus-site/docs/cli/commands/`
-   **New command group** → Create new page in `cli/commands/`, update `cli/command-reference.md`, and add to `sidebars.ts`
-   **Add-on command group** → The add-on's own CLI commands and troubleshooting pages under `documentation/docusaurus-site/docs/developer/addon/<addon>/` (see the `DOCUMENTATION_WORKFLOW.md` "New or reclassified add-on" row)
-   **Installation/auth changes** → Update `cli/getting-started.md` and `cli/installation.md`
-   **Automation patterns** → Update `cli/automation.md`
-   **Troubleshooting changes** → Update the relevant page in `documentation/docusaurus-site/docs/cli/troubleshooting/` (CLI troubleshooting lives under the CLI section, not the top-level `troubleshooting/`)
-   **API changes** → Update relevant `documentation/docusaurus-site/docs/api/` page and `documentation/VAMS_API.yaml`
-   **Permission changes** → Update `documentation/docusaurus-site/docs/concepts/permissions-model.md`

**Docusaurus documentation style**: Use `:::note`/`:::warning` admonitions, escape `\{curly braces\}` outside code blocks, `bash` language tags on code blocks. See `documentation/CLAUDE.md` for the full documentation style guide.

> **Note:** The legacy in-repo docs under `tools/VamsCLI/docs/` are deprecated and retained only temporarily for migration validation. Do not add new content there. `tools/VamsCLI/README.md` keeps basic installation and quick start, then points to the official documentation site.

#### **Documentation Update Checklist:**

-   [ ] **Update Docusaurus CLI docs**: Add/modify in `documentation/docusaurus-site/docs/cli/commands/`
-   [ ] **Update CLI command reference index**: Update `documentation/docusaurus-site/docs/cli/command-reference.md` if new command group
-   [ ] **Update main README**: Update `tools/VamsCLI/README.md` if needed
-   [ ] **Update sidebars.ts**: If new pages were added to Docusaurus CLI section
-   [ ] **Build verification**: Run `cd documentation/docusaurus-site && npm run build` to verify
-   [ ] **Cross-Reference Check**: Verify all internal documentation links work
-   [ ] **Accuracy Check**: Ensure all documented features actually exist in code
-   [ ] **External Tool Integrations**: Connector **code** validation is a propagation step, not a documentation step — see [Step 9](#step-9-mcp-and-connector-propagation). Here, only confirm that any connector-facing documentation (each connector's own `README.md` / `CHANGELOG.md`) reflects a changed command surface.

#### **Documentation Structure (Docusaurus — single source of truth):**

```
documentation/docusaurus-site/docs/cli/
├── getting-started.md             # Install, first-time setup, authentication overview
├── installation.md                # Install methods, profiles, configuration storage
├── command-reference.md           # Index of all command groups
├── automation.md                  # JSON output, pagination, scripting, CI/CD
├── development.md                  # CLI contributor guide (code quality, testing, release)
├── commands/                      # Per-command-group reference pages
│   ├── setup-and-auth.md          # setup, auth, features, profile
│   ├── database.md                # database commands
│   ├── assets.md                  # assets, asset-version, asset-links, export
│   ├── files.md                   # file management commands
│   ├── tags.md                    # tag, tag-type commands
│   ├── metadata.md                # metadata + metadata-schema commands
│   ├── search.md                  # search commands
│   ├── workflows.md               # workflow commands
│   ├── permissions.md             # role, constraint, user-role commands
│   ├── users-and-keys.md          # user cognito + api-key commands
│   ├── compliance.md              # compliance schema, bind, evaluate, quarantine, cascade, audit commands
│   └── industry.md                # industry (BOM, PLM, spatial GLB) commands
└── troubleshooting/               # CLI-specific troubleshooting (under the CLI section)
    ├── setup-auth.md, assets-files.md, database-tags.md, search.md,
    ├── permissions.md, users.md, industry.md, network-config.md, general.md
```

Register any new page in `documentation/docusaurus-site/sidebars.ts` under the **CLI Reference** category (command pages under **Command Details**, troubleshooting under the **Troubleshooting** sub-category).

#### **Documentation Update Process:**

1. **Identify Command Group**: Determine which command group your changes affect
2. **Update Command Documentation**: Add/modify the appropriate `cli/commands/` page
3. **Update Troubleshooting**: Add error scenarios to the appropriate `cli/troubleshooting/` page
4. **Update sidebars.ts**: If a new page was added
5. **Build verification**: Run `cd documentation/docusaurus-site && npm run build` to verify links and MDX
6. **Accuracy Check**: Ensure all documented features actually exist in code

#### **When to Update CLI_DEVELOPMENT_WORKFLOW.md:**

-   Adding new mandatory rules for all commands
-   Changing system-wide patterns or standards
-   Adding new architectural requirements
-   Modifying core development processes
-   Adding new quality assurance requirements
-   Changing testing standards or patterns
-   Adding new security or compliance requirements

### **Rule 8: All CLI Documentation Lives in the Docusaurus Site**

The official Docusaurus documentation site (`documentation/docusaurus-site/docs/cli/`) is the single source of truth for CLI documentation. The legacy in-repo docs under `tools/VamsCLI/docs/` are deprecated — do not add or update content there.

#### **Documentation Update Guidelines:**

-   **Command changes** → Update the relevant page in `documentation/docusaurus-site/docs/cli/commands/`
-   **Troubleshooting changes** → Update the relevant page in `documentation/docusaurus-site/docs/cli/troubleshooting/`
-   **Installation/setup process** → Update `cli/getting-started.md` and `cli/installation.md`
-   **Authentication system** → Update `cli/commands/setup-and-auth.md` (and `cli/getting-started.md` for the overview)
-   **Automation/scripting** → Update `cli/automation.md`
-   **CLI development process** → Update `documentation/docusaurus-site/docs/cli/development.md` (CLI-specific contributor guide); update `documentation/docusaurus-site/docs/developer/setup.md` only for changes to the full-stack/local-development setup
-   **Basic install / quick start** → Update `tools/VamsCLI/README.md` (which then points to the official site)
-   **System-wide rule changes** → Update `CLI_DEVELOPMENT_WORKFLOW.md` (this file) and the mirrored `tools/VamsCLI/CLAUDE.md`
-   **MCP propagation rule changes** → This file is the Kiro counterpart for **both** `tools/VamsCLI/CLAUDE.md` and `tools/VamsMCP/CLAUDE.md`. A change to the Backend → CLI → MCP chain must land in root `CLAUDE.md` Pattern 7, both of those `CLAUDE.md` files, and the Step 9 checklist in this document — synchronization is bidirectional, so a rule authored here must be carried back into the `CLAUDE.md` files (root `CLAUDE.md` Rule 11)

#### **Documentation Organization:**

-   **Command Documentation** (`cli/commands/`): One page per command group
-   **Troubleshooting Documentation** (`cli/troubleshooting/`): One page per problem domain, registered under the CLI Reference → Troubleshooting sidebar sub-category
-   **Top-level CLI pages** (`cli/`): Getting started, installation, command reference, and automation

### **Rule 9: Decorators MUST be Imported from utils.decorators**

All command files MUST use existing decorators and helper functions from the utils.decorators module:

#### **Decorator Import Requirements:**

-   [ ] **Import from utils.decorators**: Always import `requires_api_access` and `get_profile_manager_from_context`
-   [ ] **Never Create New Decorators**: Don't duplicate decorator functionality in command files
-   [ ] **Use Existing Helpers**: Use existing helper functions for common operations

#### **Correct Decorator Usage:**

```python
# ✅ CORRECT - Import existing decorators
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context

@command_group.command()
@click.pass_context
@requires_setup_and_auth
def my_command(ctx: click.Context):
    """Command with proper decorator usage."""
    profile_manager = get_profile_manager_from_context(ctx)
    # Command implementation...

# ❌ INCORRECT - Don't create new decorators in command files
def requires_setup_and_auth(func):  # VIOLATION
    """Don't do this - use existing decorator."""
    pass

# ❌ INCORRECT - Don't create new helper functions in command files
def get_profile_manager_from_context(ctx):  # VIOLATION
    """Don't do this - use existing helper."""
    pass
```

### **Rule 10: Test Mocking MUST Follow Established Patterns**

All tests MUST properly mock ProfileManager instances to avoid setup check failures:

#### **Test Mocking Requirements:**

-   [ ] **Use Fixtures First**: Prefer global fixtures from `conftest.py` for ProfileManager/APIClient mocking
-   [ ] **Use Patches When Needed**: Use `@patch` decorators for specific scenarios not covered by fixtures
-   [ ] **Mock Main ProfileManager**: Always mock `vamscli.main.ProfileManager` for ALL CLI tests
-   [ ] **Mock Decorator ProfileManager**: Mock `vamscli.utils.decorators.ProfileManager` for API command tests
-   [ ] **Patch a client's construction boundary, not the attribute afterwards**: a test building a `CognitoAuthenticator` patches `vamscli.auth.cognito.boto3.client` **around** the constructor rather than assigning over `.client` after it returns. The client is built in `__init__`, so a later assignment leaves a real one already constructed and makes the test depend on ambient AWS configuration. `tests/test_auth_password.py::_make_authenticator` is the reference shape, and `tests/conftest.py::isolate_aws_credentials` sets dummy credentials suite-wide as a second line of defence.

#### **The `cognito-idp` client is UNSIGNED, and must stay that way**

`CognitoAuthenticator` builds its `cognito-idp` client with `signature_version=UNSIGNED`. Every operation the login and password flows reach — `initiate_auth`, `respond_to_auth_challenge`, `forgot_password`, `confirm_forgot_password`, `change_password` — is an unauthenticated Cognito user-pool API that takes no SigV4 signature, and botocore skips credential resolution entirely for an unsigned client.

A **signed** client walks the AWS credential chain inside `create_client`, so a configured-but-failing provider (an expired SSO session, a `credential_process` helper that now exits non-zero) aborts `vamscli auth login` with a raw `CredentialRetrievalError` before any Cognito call — the CLI's front door blocked by an AWS configuration it does not use. A machine with **no** AWS configuration at all resolves to `None` and proceeds, which is why CI never sees it and why the failure only reaches developers and operators. Pinned by `tests/test_auth_cognito_unsigned.py`.

Note the interaction with the mocking rule above, because it decides what a test can prove: once the client is unsigned, asserting that credentials are never _resolved_ is vacuous — an unsigned client never resolves them either way. Assert over `botocore.session.Session.create_client`, which boto3 calls for signed and unsigned clients alike, so the assertion measures whether a real client was built at all.

-   [ ] **Mock Command ProfileManager**: Mock command-specific ProfileManager imports when needed
-   [ ] **Comprehensive Mocking**: Ensure all ProfileManager instances are mocked in tests

#### **Test Mocking Patterns:**

##### **Preferred Pattern - Using Fixtures:**

```python
# ✅ PREFERRED - Use global fixtures for standard scenarios
def test_command_success(self, cli_runner, generic_command_mocks):
    """Test successful command execution."""
    with generic_command_mocks('command_module') as mocks:
        mocks['api_client'].api_method.return_value = {'Items': []}
        result = cli_runner.invoke(cli, ['command-group', 'command'])
        assert result.exit_code == 0

# ✅ PREFERRED - Use no-setup fixtures for setup validation tests
def test_command_no_setup(self, cli_runner, no_setup_command_mocks):
    """Test command without setup."""
    with no_setup_command_mocks('command_module') as mocks:
        result = cli_runner.invoke(cli, ['command-group', 'command'])
        assert result.exit_code == 1
        assert 'Configuration not found' in result.output

# ✅ PREFERRED - Use basic fixtures for simple tests
def test_command_help(self, cli_runner):
    """Test command help."""
    result = cli_runner.invoke(cli, ['command-group', 'command', '--help'])
    assert result.exit_code == 0
    assert 'Expected help text' in result.output
```

##### **Alternative Pattern - Using Patches When Fixtures Don't Apply:**

```python
# ✅ ACCEPTABLE - Use patches for complex scenarios not covered by fixtures
@patch('vamscli.main.ProfileManager')
@patch('vamscli.utils.decorators.get_profile_manager_from_context')
@patch('vamscli.commands.database.get_profile_manager_from_context')
@patch('vamscli.utils.decorators.APIClient')
@patch('vamscli.commands.database.APIClient')
@patch('vamscli.commands.database.prompt_bucket_selection')
def test_create_with_bucket_prompt(self, mock_prompt, mock_cmd_api_client, mock_dec_api_client, mock_cmd_get_profile_manager, mock_dec_get_profile_manager, mock_main_profile_manager):
    """Test database creation with bucket selection prompt."""
    # Setup mocks for profile manager
    mock_profile_manager = Mock()
    mock_profile_manager.has_config.return_value = True
    mock_profile_manager.load_config.return_value = {'api_gateway_url': 'https://api.example.com'}
    mock_profile_manager.profile_name = 'default'
    mock_dec_get_profile_manager.return_value = mock_profile_manager
    mock_cmd_get_profile_manager.return_value = mock_profile_manager
    mock_main_profile_manager.return_value = mock_profile_manager

    # Mock APIClient instances
    mock_dec_client = Mock()
    mock_dec_client.check_api_availability.return_value = {'available': True}
    mock_dec_api_client.return_value = mock_dec_client

    mock_cmd_client = Mock()
    mock_cmd_api_client.return_value = mock_cmd_client
    mock_cmd_client.check_api_availability.return_value = {'available': True}
    mock_cmd_client.create_database.return_value = {'success': True}

    # Additional specific mocking
    mock_prompt.return_value = 'selected-bucket-uuid'

    # Test implementation...

# ✅ ACCEPTABLE - Use patches for simple parameter validation tests
@patch('vamscli.main.ProfileManager')
def test_commands_require_parameters(self, mock_main_profile_manager):
    """Test that commands require parameters where appropriate."""
    mock_profile_manager = Mock()
    mock_profile_manager.has_config.return_value = True
    mock_main_profile_manager.return_value = mock_profile_manager

    runner = CliRunner()
    result = runner.invoke(cli, ['command-group', 'command'])
    assert result.exit_code == 2  # Click parameter error
    assert 'Missing option' in result.output or 'required' in result.output.lower()

# ❌ INCORRECT - Don't use patches when fixtures are available
@patch('vamscli.main.ProfileManager')
@patch('vamscli.utils.decorators.get_profile_manager_from_context')
@patch('vamscli.commands.database.get_profile_manager_from_context')
@patch('vamscli.utils.decorators.APIClient')
@patch('vamscli.commands.database.APIClient')
def test_simple_list_command(self, ...):  # VIOLATION - use fixtures instead
    # 15+ lines of standard mock setup that fixtures already provide
```

#### **When to Use Fixtures vs Patches:**

##### **Use Fixtures When:**

-   Testing standard command success/failure scenarios
-   Testing no-setup scenarios
-   Testing basic CLI functionality
-   The test follows common ProfileManager/APIClient patterns

##### **Use Patches When:**

-   Testing complex scenarios requiring additional mocks (e.g., `click.prompt`, `builtins.open`)
-   Testing parameter validation that doesn't require full command execution
-   Testing specific edge cases that need custom mock configurations
-   The test requires mocking modules/functions not covered by fixtures

#### **Test Mocking Guidelines:**

-   **Help Tests**: Use `cli_runner` fixture for simple help tests
-   **Command Tests**: Use `generic_command_mocks` fixture for standard API command tests
-   **No-Setup Tests**: Use `no_setup_command_mocks` fixture for setup validation tests
-   **Complex Tests**: Use `@patch` decorators when additional mocking is needed beyond fixtures
-   **Integration Tests**: Use fixtures combined with patches as needed

#### **Critical Test Mocking Rule:**

**ALWAYS ensure `vamscli.main.ProfileManager` is mocked for ANY test that invokes CLI commands**, either through fixtures or explicit patches, because the main CLI has setup checks that will fail without proper mocking.

#### **Why This Mocking is Required:**

1. **Setup Check**: The main CLI has a setup check that validates configuration exists
2. **API Availability Check**: The `@requires_api_access` decorator checks API availability
3. **Profile Management**: Commands use profile managers for configuration and authentication
4. **Test Isolation**: Proper mocking ensures tests don't depend on external systems

### **Rule 11: CLI_DEVELOPMENT_WORKFLOW.md MUST be Updated for System-Wide Changes**

This workflow document itself MUST be updated whenever system-wide standards, implementations, or requirements change:

#### **System-Wide Changes Requiring Workflow Updates:**

-   [ ] **New Mandatory Rules**: Adding rules that all future commands must follow
-   [ ] **Architecture Changes**: Modifications to core system architecture or patterns
-   [ ] **Standard Implementation Changes**: Updates to how common patterns should be implemented
-   [ ] **New Quality Requirements**: Additional quality assurance or testing standards
-   [ ] **Security Standard Changes**: Updates to security patterns or requirements
-   [ ] **New Development Tools**: Addition of new required development tools or processes
-   [ ] **Template Updates**: Changes to command, API method, or test templates
-   [ ] **Exception Handling Changes**: Updates to error handling patterns or standards
-   [ ] **Documentation Standard Changes**: Modifications to documentation requirements or structure

#### **Workflow Update Process:**

1. **Identify Impact**: Determine which existing and future implementations are affected
2. **Update Rules**: Add or modify rules in this document
3. **Update Templates**: Modify code templates to reflect new standards
4. **Update Checklists**: Add new items to quality assurance checklists
5. **Update Examples**: Provide examples of new patterns or standards
6. **Communicate Changes**: Ensure all developers are aware of new requirements
7. **Validate Existing Code**: Review existing code against new standards if needed

#### **Examples of System-Wide Changes:**

-   **Profile System Addition**: Required all commands to support profiles (Rule 6)
-   **Decorator Standardization**: Required all commands to use existing decorators (Rule 9)
-   **Test Mocking Standards**: Required comprehensive ProfileManager mocking (Rule 10)
-   **New Decorator Requirements**: If a new decorator becomes mandatory for all commands
-   **Authentication Pattern Changes**: If the authentication validation pattern changes
-   **Error Handling Standards**: If new error handling patterns are required
-   **Testing Framework Changes**: If testing patterns or requirements change
-   **Documentation Structure Changes**: If the documentation file structure changes

#### **Cross-Steering File Synchronization:**

When updating this workflow document, also update the corresponding files:

1. Update `.kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md`
2. Update **all** affected CLAUDE.md files (root, web/, backend/, infra/, tools/VamsCLI/, tools/VamsMCP/, documentation/)
3. If the change affects other components, also update the relevant workflow files (`BACKEND_CDK_DEVELOPMENT_WORKFLOW.md`, `CDK_DEVELOPMENT_WORKFLOW.md`, `WEB_DEVELOPMENT_WORKFLOW.md`, `WEB_FRONTEND.md`, `DOCUMENTATION_WORKFLOW.md`), and the add-on's `ADDON_<ADDON>.md` file when the change touches an add-on
4. Update any Claude Code skills in `.claude/commands/` that scaffold or reference the changed rule, pattern, checklist, or file path (see root `CLAUDE.md` Rule 12 for the skill-to-steering mapping)

#### **Workflow Maintenance Responsibility:**

-   **Lead Developers**: Responsible for identifying when workflow updates are needed
-   **All Contributors**: Must follow the current workflow and suggest improvements
-   **Code Reviewers**: Must ensure new code follows the established workflow
-   **Documentation Maintainers**: Must keep workflow documentation current and accurate

This ensures that the development workflow remains current and that all developers follow the same standards and patterns.

### **Rule 12: Feature Switch Constants MUST be Defined in Constants File**

When referencing feature switches in commands or logic, these MUST be defined as constants:

#### **Feature Switch Requirements:**

-   [ ] **Add Feature Constants**: Add all feature switch names to `constants.py` (an add-on's in `addon_constants.py`; in a fork: `FEATURE_CUSTOM_*` in `custom_constants.py`)
-   [ ] **Import Feature Constants**: Import constants in command files
-   [ ] **Use @requires_feature Decorator**: For commands that require specific features, passing a `FEATURE_*` constant (never a string literal). `vamscli features example-govcloud` and `vamscli features example-location` (`commands/features.py`) are the reference uses. The `user cognito` commands carry no feature gate: a deployment with Cognito disabled answers them with a `400`, which `APIClient` reports as `Cognito not enabled: ...` (`_is_cognito_unavailable` in `utils/api_client.py`)
-   [ ] **Manual Feature Checks**: Use `is_feature_enabled()` for conditional logic
-   [ ] **Test Feature Dependencies**: Test commands with and without required features

#### **Feature Switch Implementation Pattern:**

```python
# ✅ CORRECT - Add to constants.py
FEATURE_GOVCLOUD = "GOVCLOUD"
FEATURE_LOCATIONSERVICES = "LOCATIONSERVICES"
FEATURE_AUTHPROVIDER_COGNITO = "AUTHPROVIDER_COGNITO"

# ✅ CORRECT - Feature-dependent command
from ..utils.decorators import requires_feature
from ..constants import FEATURE_GOVCLOUD

@command_group.command()
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_GOVCLOUD, "GovCloud features are not enabled for this environment.")
def govcloud_command(ctx: click.Context):
    """Command that requires GovCloud feature."""
    pass

# ✅ CORRECT - Conditional feature logic
from ..utils.features import is_feature_enabled
from ..utils.json_output import output_info
from ..constants import FEATURE_LOCATIONSERVICES

@command_group.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def location_aware_command(ctx: click.Context, json_output: bool):
    """Command with location-aware functionality."""
    profile_manager = get_profile_manager_from_context(ctx)

    if is_feature_enabled(FEATURE_LOCATIONSERVICES, profile_manager):
        # Location services available
        output_info("Location services enabled - using enhanced features", json_output)
    else:
        # Fallback behavior
        output_info("Location services disabled - using basic features", json_output)

# ❌ INCORRECT - Don't hardcode feature names
@requires_feature("GOVCLOUD")  # VIOLATION - use FEATURE_GOVCLOUD constant
def bad_command():
    pass

if profile_manager.has_feature_switch("LOCATIONSERVICES"):  # VIOLATION - use constant
    pass
```

#### **Feature Switch Authentication Integration:**

Feature switches are automatically fetched and stored during authentication:

-   `vamscli auth login` - Fetches feature switches after successful Cognito authentication
-   `vamscli auth set-override` - Fetches feature switches after successful token validation
-   Feature switches are stored in the authentication profile JSON file
-   Use `vamscli auth status` to view current feature switches
-   Use `vamscli features list` to list all enabled features

#### **Authentication Profile Structure with Feature Switches:**

```json
{
    "access_token": "...",
    "user_id": "user@example.com",
    "expires_at": 1234567890,
    "feature_switches": {
        "raw": "GOVCLOUD,LOCATIONSERVICES,AUTHPROVIDER_COGNITO",
        "enabled": ["GOVCLOUD", "LOCATIONSERVICES", "AUTHPROVIDER_COGNITO"],
        "fetched_at": "2024-01-01T12:00:00Z"
    }
}
```

#### **Available Feature Switch Constants:**

Available constants are in `infra/common/vamsAppFeatures.ts`; the add-on switches are in `infra/common/addonAppFeatures.ts`, mirrored in `vamscli/addon_constants.py`

#### **Feature Switch Development Workflow Location:**

This workflow document is located at `.kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md` and should be referenced for all VamsCLI development tasks.

### **Rule 13: CLI Integration Testing MUST Use Main CLI Entry Point**

All CLI command tests MUST use the main CLI entry point to ensure proper integration and avoid namespace collisions:

#### **CLI Integration Requirements:**

-   [ ] **Import Main CLI**: Always import `cli` from `vamscli.main`
-   [ ] **Use CLI Entry Point**: Invoke commands through `cli_runner.invoke(cli, ['command-group', 'command'])`
-   [ ] **Avoid Direct Command Imports**: Don't import and invoke command groups directly
-   [ ] **Handle Namespace Collisions**: Be aware of Python built-in function shadowing

#### **CLI Integration Patterns:**

```python
# ✅ CORRECT - Use main CLI entry point
from vamscli.main import cli

def test_command_success(self, cli_runner, command_mocks):
    """Test successful command execution."""
    with command_mocks as mocks:
        result = cli_runner.invoke(cli, ['command-group', 'command', '--param', 'value'])
        assert result.exit_code == 0

# ❌ INCORRECT - Don't import command groups directly
from vamscli.commands.command_group import command_group

def test_command_success(self, cli_runner, command_mocks):
    """Test command execution - WRONG APPROACH."""
    with command_mocks as mocks:
        result = cli_runner.invoke(command_group, ['command', '--param', 'value'])  # VIOLATION
        assert result.exit_code == 0
```

#### **Namespace Collision Prevention:**

When implementing commands, be careful of Python built-in function shadowing:

```python
# ✅ CORRECT - Avoid namespace collisions
def create_command():
    # Use explicit reference to built-in list function
    tags_list = __builtins__['list'](tags)
    # OR import at module level to avoid collision
    from builtins import list as builtin_list
    tags_list = builtin_list(tags)

# ❌ INCORRECT - Can cause namespace collision
def create_command():
    tags_list = list(tags)  # May conflict if 'list' command exists in same module
```

#### **CLI Integration Benefits:**

-   **Proper Routing**: Ensures commands are routed correctly through the main CLI
-   **Setup Validation**: Leverages the main CLI's setup and validation logic
-   **Global Options**: Properly handles global CLI options and context
-   **Error Handling**: Uses the main CLI's error handling and exception management
-   **Integration Testing**: Tests the actual user experience through the main entry point

### **Rule 14: Exception Handling MUST Follow New Architecture**

All VamsCLI commands MUST follow the new exception handling architecture that separates global infrastructure concerns from command-specific business logic:

#### **Exception Handling Requirements:**

-   [ ] **Use Proper Decorator**: Use `@requires_setup_and_auth` for new commands (or `@requires_api_access` for backward compatibility)
-   [ ] **Remove Duplicated Setup Checks**: Don't duplicate setup/config validation in commands
-   [ ] **Handle Only Business Logic Exceptions**: Commands should only catch domain-specific errors
-   [ ] **Let Global Exceptions Bubble Up**: Allow infrastructure exceptions to be handled by main.py
-   [ ] **Follow Exception Hierarchy**: Use appropriate base classes (GlobalInfrastructureError vs BusinessLogicError)

#### **New Exception Handling Pattern:**

```python
# ✅ CORRECT - New streamlined pattern with JSON output support
from ..utils.json_output import output_status, output_result, output_error

@assets.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth  # Handles all global validations
def create(ctx: click.Context, json_output: bool, ...):
    """Create an asset."""
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Status messages only in CLI mode
        output_status("Creating asset...", json_output)

        # Focus on business logic only
        result = api_client.create_asset(data)

        # Output result (JSON or CLI formatted)
        output_result(result, json_output, success_message="✓ Asset created!")

    except AssetAlreadyExistsError as e:
        # Only handle command-specific business logic errors
        output_error(
            e,
            json_output,
            error_type="Asset Already Exists",
            helpful_message="Use 'vamscli assets get' to view the existing asset."
        )
        raise click.ClickException(str(e))

# ❌ INCORRECT - Old duplicated pattern
@assets.command()
@click.pass_context
@requires_api_access
def create(ctx: click.Context, ...):
    """Create an asset."""
    profile_manager = get_profile_manager_from_context(ctx)

    # VIOLATION - Duplicated setup check (handled by decorator now)
    if not profile_manager.has_config():
        profile_name = profile_manager.profile_name
        raise click.ClickException(f"Configuration not found...")

    try:
        # Business logic
        result = api_client.create_asset(data)

    except AssetAlreadyExistsError as e:
        # VIOLATION - Using click.echo instead of output_error
        click.echo(f"✗ Asset Already Exists: {e}")
        raise click.ClickException(str(e))
    except AuthenticationError as e:
        # VIOLATION - Global error handling in command (should be in main.py)
        click.echo(f"✗ Authentication Error: {e}")
        click.echo("Please run 'vamscli auth login' to re-authenticate.")
        raise click.ClickException(str(e))
```

#### **Exception Classification Guidelines:**

##### **Global Infrastructure Exceptions (handled by `utils/global_exceptions.py`):**

-   `SetupRequiredError`, `AuthenticationError`, `APIUnavailableError`
-   `ProfileError`, `InvalidProfileNameError`, `ConfigurationError`, `OverrideTokenError`
-   `TokenExpiredError`, `PermissionDeniedError`, `RequestBlockedError`
-   `RetryExhaustedError`, `RateLimitExceededError`, `VersionMismatchError`

**An `api_client` method that maps its own status codes passes `raise_http_errors=True`.** A method that catches `requests.exceptions.HTTPError` and raises its own error for a `400`, `404` or `503` passes `raise_http_errors=True` to `post()` / `get()`. Without it the request wrapper turns every non-2xx into its generic error first, and the method's own branches never run. Its tests replace only `session.request`, so the call goes through the wrapper; a test that mocks `post()` cannot catch the gap (`search_nlp`, `search_query`, `search_simple`; mirrors `tools/VamsCLI/CLAUDE.md` "Key behaviors"). `tests/test_api_client_status_mapping.py` is the ratchet: it parses `api_client.py` and fails for any method with an `except requests.exceptions.HTTPError` arm that sends a request without `raise_http_errors=True`, or that keeps a `401`/`403` arm (the request wrapper raises `AuthenticationError` and `PermissionDeniedError` before any arm runs). Such a method ends its arm with `raise _generic_api_error(e, "Failed to ...: ")`, so a status it does not map reads, and is scrubbed, as it does for a method that does not opt in; never `str(e)`, which carries the request URL. Every typed error raised in such an arm goes through `_json_as_api_error(e, TypedError(...))`: the class stays typed for the commands' `except` clauses, but its `--json-output` and MCP `error_type` stays `APIError` (owner decision 45; read it with `error_type_name`, never `type(e).__name__`), and a 404 appends the server's message to the CLI's wording. A command catches the typed errors of the methods it calls (the same test audits it), and `utils/global_exceptions.py` reports any `BusinessLogicError` a command missed as "Error" with `error_type` set, not "Unexpected error".

**HTTP 429 and token refresh.** A 429 whose body is a known business refusal (`_BUSINESS_REFUSAL_429_MESSAGES`: the per-user active zip download cap, plus each add-on's own from `ADDON_BUSINESS_REFUSAL_429_MESSAGES` in `addon_constants.py`, such as the EDH quota refusal, raised as `EdhQuotaExceededError`; `api_client.py` names no add-on) is not throttling and goes straight to the caller's status mapping. Refresh is single-flight across threads (`_TOKEN_REFRESH_LOCK`, not reentrant); a request the refresh makes itself is answered without a further refresh (`_REFRESH_IN_PROGRESS`), so a 401 or an authorizer 403 on it ends the refresh instead of leaving the thread waiting on its own lock (`tests/test_token_refresh_reentry.py`).

**HTTP 403 classification.** `_classify_403(response)` (module level in `api_client.py`, never raises) names the party that answered from the response alone, and `_make_request` raises before the `raise_http_errors` re-raise. A 403 from another host that a followed redirect reached (`_redirected_host`: a non-empty `response.history` and a final host other than the request's, such as the presigned Amazon S3 URL of a staged `assets export` payload) is not classified: it is `APIError` (`_REDIRECT_TARGET_REFUSED_MESSAGE`) naming that host, never the URL, after one send. Any other status from such a host is `APIError` (`_REDIRECT_TARGET_FAILED_MESSAGE`) naming the host and status, a transport failure there names the host and the failure type (`_raise_if_redirect_target_unreachable`), and the fallback text of every other transport error passes through `scrub_text`. Only the authorizer's deny can be cured by a fresh token, so only it and an unclassified (`unknown`) 403, which may be one, are refreshed and resent:

| Kind (first match)                                                       | Raised                                                                                                                                                                                                                                                                                 |
| ------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `waf`: JSON `blockedBy == "waf"`, or CloudFront's "request blocked" text | `RequestBlockedError(confirmed=True)`, with or without auth; one send                                                                                                                                                                                                                  |
| `waf_or_stage`: the body is exactly `{"message": "Forbidden"}`           | With auth, `RequestBlockedError(confirmed=False)`, one send; without auth, `APIError` + `_STAGE_HINT` naming both causes (the original `HTTPError` with `raise_http_errors=True`)                                                                                                      |
| `no_route`: `Missing Authentication Token`, or its `x-amzn-ErrorType`    | `APIError` naming the method and URL path, never the body; one send                                                                                                                                                                                                                    |
| `resource_policy`: `execute-api:invoke` in `Message` or `message`, auth  | `PermissionDeniedError(_RESOURCE_POLICY_MESSAGE)`; one send                                                                                                                                                                                                                            |
| `handler`: any other lowercase `message`, with auth                      | `PermissionDeniedError.for_code(code)("Access forbidden. " + message, code=code)`: the subclass whose `forbidden_code` is the body's `code` (an add-on may define one in its exceptions module; it stays a permission denial), else `PermissionDeniedError`, with `code` set; one send |
| `authorizer`, `unknown`, with auth                                       | The override-token checks, then a Cognito refresh up to `MAX_AUTH_RETRIES`; a failed refresh is `TokenExpiredError` or `PermissionDeniedError` as before, and a deny that outlasts the retries `PermissionDeniedError(_AUTHORIZER_DENIED_MESSAGE)`                                     |

`RequestBlockedError` carries `json_fields` `{"blockedBy": "waf" | "waf-or-stage", "requestId"?}` (the marker body's request ID, else the first non-blank `x-amz-apigw-id`, `x-amz-cf-id` or `x-amzn-RequestId` header: the IDs the regional web ACL log, the CloudFront web ACL log and the API Gateway access log record), never clears stored credentials (`call_login_profile` re-raises global errors), and is printed under `Request Blocked`, ahead of the `AuthenticationError` branch, with `WAF_ADMIN_HINT` (`WAF_OR_STAGE_ADMIN_HINT`, which also names the stage-path check, when `confirmed` is false) and the request ID. Its texts carry no sign-in wording (`auth login`, `401`, `token has expired`, `Authentication failed`), which the IsaacSim connector would class as a credential failure; `tests/test_api_403_classification.py::TestBlockWording` holds them to that. `check_api_availability` raises `RequestBlockedError` for the marker, `APIUnavailableError` naming both causes for a bare `Forbidden`, and `PermissionDeniedError(_VERSION_CHECK_DENIED_MESSAGE)` for an authorizer deny (the request carries no token, so the message names the source IP restriction). `requires_api_access` re-raises all three, so a blocked or refused version check stops `auth login`, `auth change-password` and `auth forgot-password` before any Cognito call; `setup` refuses a URL whose stage probe the web ACL blocked.

Before anything is sent, `_make_request` refuses an endpoint whose path has an empty, `.` or `..` segment (raw or percent-encoded), a control character (raw or percent-encoded), or a raw `?` or `#` with `InvalidRequestPathError`, an `APIError`: the URL join drops or resolves such a segment and changes a path that contains a control character, and a `?` or `#` ends the path, so a path value carrying one would address another route. Query parameters go in `params=`. Endpoints are built with `route_path(API_X, name=value)`, never `API_X.format(...)`, which percent-encodes a `/`, `?`, `#` or `%` in each value (`tests/test_api_request_path.py`, which exempts the EDH client, which encodes its own paths; VamsMCP's `tests/test_path_value_encoding.py` holds `vams_mcp` to the same rule). `route_path` lives in `utils/request_paths.py`, which imports nothing from the package, so an add-on or fork mixin imports it at module level; `api_client` re-exports it.

A global error's `--json-output` document (`_global_error_data`) is `{"error": "<Heading>: <message>", "error_type", ...json_fields, "additional_info"?}` on stdout; in text mode its `✗ <Heading>: <message>` line goes to stderr and its `additional_info` lines to stdout. Both exit 1.

Every broad handler that raises in an `APIClient` method -- a bare `except`, or one naming `Exception`, `BaseException` or `VamsCLIError` -- is preceded by `except GlobalInfrastructureError: raise` in the same `try`, and a handler naming `GlobalInfrastructureError` or a subclass re-raises with a bare `raise`; a handler that swallows the error or returns a value is exempt. The ratchet `tests/test_api_client_global_error_guards.py` fails otherwise, for every class in `APIClient.__mro__`. This keeps a web ACL block, a permission denial or an expired token typed through every `APIClient` method; `utils/upload_manager.py`, `utils/download_manager.py` and a few command wrappers still record one per file, upload sequence or item, with its message but without its heading or `json_fields`.

##### **Command-Specific Business Logic Exceptions (handled in commands):**

-   `AssetNotFoundError`, `AssetAlreadyExistsError`, `DatabaseNotFoundError`
-   `TagNotFoundError`, `FileUploadError`, `SearchQueryError`
-   An add-on's `BusinessLogicError` subclasses, in `utils/addon/<addon>_exceptions.py`
-   Any domain-specific validation or operation errors

#### **Benefits of New Architecture:**

-   **90% Reduction in Code Duplication**: Common patterns handled once in decorators/main.py
-   **Clear Separation of Concerns**: Global vs. command-specific error handling
-   **Consistent User Experience**: Standardized error messages and handling
-   **Maintainability**: Changes to global patterns require updates in one place
-   **Testability**: Easier to test exception handling in isolation

### **Rule 15: Tests MUST Use Pytest Fixtures for Common Patterns**

All VamsCLI tests MUST use pytest fixtures to reduce code duplication for ProfileManager and APIClient mocking:

A caveat is for core logic unit tests or unit tests where the existing fixtures don't apply based on what is being tested.

#### **Fixture Location Priority:**

-   [ ] **Check Global Fixtures First**: Look for existing fixtures in `tools/VamsCLI/tests/conftest.py` (the global fixtures; there is no project-level `conftest.py` and no `fixtures.py` module)
-   [ ] **Use Existing Global Fixtures**: If ProfileManager/APIClient fixtures exist globally, use them
-   [ ] **Check File-Level Fixtures**: Look for existing fixtures within the specific test file
-   [ ] **Create New Fixtures**: If no suitable fixtures exist, create them following the established patterns

#### **Fixture Implementation Priority:**

1. **Use Global Fixtures**: Always prefer existing global fixtures from `conftest.py`
2. **Use File-Level Fixtures**: Use existing fixtures within the test file
3. **Create File-Level Fixtures**: Create new fixtures in the test file if none exist
4. **Consider Global Promotion**: If fixtures are used across multiple files, consider moving to `conftest.py`

#### **Available Global Fixtures:**

The following fixtures are available in `tools/VamsCLI/tests/conftest.py`:

-   `isolate_logging_globals` (autouse): Restores `vamscli.utils.logging._verbose_mode` and `._logger` after every test
-   `mock_logging` (autouse): Prevents log-directory and log-file creation during tests
-   `cli_runner`: Pre-configured CliRunner instance
-   `mock_profile_manager`: Standard ProfileManager mock with valid configuration
-   `mock_api_client`: Standard APIClient mock with API availability
-   `no_setup_profile_manager`: ProfileManager mock for no-setup scenarios
-   `generic_command_mocks`: Factory for creating comprehensive command mocks
-   `no_setup_command_mocks`: Factory for creating no-setup command mocks

#### **Patching a Command's asyncio.run**

Commands call `asyncio.run(some_coro())`. Python evaluates the argument before the call, so the coroutine object is always constructed — and a plain `MagicMock` then discards it un-awaited. Python emits "coroutine ... was never awaited" when that object is garbage collected, which happens inside whatever unrelated test is running at the time.

Patch with the `CoroutineClosingMock` class from `tests/conftest.py`, which closes any coroutine argument and otherwise behaves as a normal `MagicMock`:

```python
@patch('vamscli.commands.assets.asyncio.run', new_callable=CoroutineClosingMock)
def test_download(self, mock_asyncio_run, cli_runner, assets_command_mocks):
    mock_asyncio_run.return_value = {...}
```

`new_callable=` rather than `side_effect=` is deliberate: a `side_effect` that returns a value makes a later `mock.return_value = ...` silently ineffective. Do **not** use `AsyncMock` — it returns a coroutine instead of the canned value and leaks two coroutines rather than one.

#### **Logging State Must Not Leak Between Tests**

`vamscli.utils.logging` keeps `_verbose_mode` and `_logger` as module globals, and `main.py` binds `initialize_logging` at import time — so `mock_logging`'s patch of the module attribute does not intercept the call the CLI group makes. Every `cli_runner.invoke` runs the real initializer and writes those globals for the remainder of the session.

A leaked `_verbose_mode = True` is not cosmetic: in verbose mode every `log_*` call also writes to stderr, `CliRunner` merges stderr into `result.output`, and any later test doing `json.loads(result.output)` fails on text wrapped around its JSON document — in a test that never touched logging. The autouse `isolate_logging_globals` fixture restores both globals, and `tests/test_logging_isolation.py` guards it in ordered `test_a_` / `test_b_` pairs (the setter half doubles as the positive control).

`_is_verbose_mode()` reads only the `_verbose_mode` module global, which `initialize_logging()` sets from click's parsed `--verbose` (registered in `main.py`). It must stay that way. While it also matched the literal `--verbose` anywhere in `sys.argv`, the suite's outcome depended on how pytest was invoked: pytest's own flag enabled stderr logging session-wide and broke ~113 tests that parse `result.output` as JSON, and no fixture could prevent it because the helper is consulted per call rather than per test. `tests/conftest.py` compensated by stripping the argument out of `sys.argv` at import — a process global no test owns. The same sniff also fired on an option VALUE, so `vamscli search assets -q "--verbose"` turned on full request/response logging. Both are pinned by `tests/test_logging_isolation.py::test_verbosity_does_not_depend_on_process_argv` and `tests/test_logging.py::TestVerboseMode`.

#### **Fixture Usage Patterns:**

```python
# ✅ CORRECT - Use global fixtures for clean, maintainable tests
def test_command_success(self, cli_runner, generic_command_mocks):
    """Test successful command execution."""
    with generic_command_mocks('command_module') as mocks:
        mocks['api_client'].api_method.return_value = {'Items': []}
        result = cli_runner.invoke(cli, ['command-group', 'command'])
        assert result.exit_code == 0

# ✅ CORRECT - Use no-setup fixtures for setup validation tests
def test_command_no_setup(self, cli_runner, no_setup_command_mocks):
    """Test command without setup."""
    with no_setup_command_mocks('command_module') as mocks:
        result = cli_runner.invoke(cli, ['command-group', 'command'])
        assert result.exit_code == 1
        assert 'Configuration not found' in result.output

# ✅ CORRECT - Create file-level fixtures for command-specific patterns
@pytest.fixture
def command_group_command_mocks(generic_command_mocks):
    """Provide command-group-specific command mocks."""
    return generic_command_mocks('command_module')

def test_command_specific(self, cli_runner, command_group_command_mocks):
    """Test command-specific functionality."""
    with command_group_command_mocks as mocks:
        mocks['api_client'].api_method.return_value = {'success': True}
        result = cli_runner.invoke(cli, ['command-group', 'command', '--param', 'value'])
        assert result.exit_code == 0

# ❌ INCORRECT - Don't duplicate mock setup in every test
@patch('vamscli.main.ProfileManager')
@patch('vamscli.utils.decorators.APIClient')
def test_command_success(self, ...):  # VIOLATION - use fixtures instead
    # 15+ lines of repetitive mock setup code
```

#### **Fixture Benefits:**

-   **Reduce Code Duplication**: Eliminate repetitive ProfileManager and APIClient mock setup
-   **Improve Maintainability**: Single source of truth for mock configurations
-   **Enhance Readability**: Focus test methods on actual test logic rather than setup
-   **Standardize Patterns**: Consistent mock behavior across all tests
-   **Faster Development**: Pre-configured fixtures speed up test writing

#### **Global Fixture File Management:**

-   **`tools/VamsCLI/tests/conftest.py`**: Primary location for shared fixtures used across multiple test files
-   **Individual test files**: File-specific fixtures that are only used within that test file
-   **Fixture Documentation**: Document fixture purpose and usage in docstrings

### **Rule 16: Commands MUST Return Their Result Data**

All VamsCLI commands MUST explicitly return their result data after calling `output_result()`:

#### **Return Statement Requirements:**

-   [ ] **Always Return Result**: Add `return result` after `output_result()` call
-   [ ] **Enable Programmatic Use**: Allows commands to be invoked via `ctx.invoke()`
-   [ ] **Cross-Platform Consistency**: Prevents Click Sentinel object issues
-   [ ] **Standard Pattern**: Follows established VamsCLI command architecture

#### **Why This Is Critical:**

When commands are invoked programmatically using `ctx.invoke()`, Click needs an explicit return value to pass back to the caller. Without it, `ctx.invoke()` returns a Click `Sentinel` object instead of the actual result dictionary, causing errors like:

```
✗ Unexpected error: the JSON object must be str, bytes or bytearray, not Sentinel
```

This issue appears intermittently across different machines due to variations in Click/Python versions.

#### **Correct Return Pattern:**

```python
# ✅ CORRECT - Always return result after output_result()
@command.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def my_command(ctx: click.Context, json_output: bool):
    """Command that can be used both via CLI and programmatically."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        result = api_client.some_operation()

        output_result(
            result,
            json_output,
            success_message="✓ Operation successful!",
            cli_formatter=format_output
        )

        return result  # ✅ CRITICAL: Always return for programmatic use

    except SomeBusinessLogicError as e:
        output_error(e, json_output, error_type="Error")
        raise click.ClickException(str(e))

# ❌ INCORRECT - Missing return statement
@command.command()
def bad_command(ctx, json_output):
    """Command without return - causes Sentinel object issues."""
    result = api_client.some_operation()

    output_result(result, json_output, success_message="✓ Success!")
    # VIOLATION: No return statement - ctx.invoke() will return Sentinel
```

#### **Programmatic Command Invocation:**

Commands with explicit return statements can be safely invoked programmatically:

```python
# ✅ CORRECT - Programmatic invocation works reliably
@command.command()
def wrapper_command(ctx):
    """Command that invokes other commands."""
    # This works because export_command returns its result
    export_result = ctx.invoke(
        export_command,
        database_id='my-db',
        asset_id='my-asset',
        json_output=True
    )

    # export_result is a dict, not a Sentinel object
    assets = export_result.get('assets', [])
    # ... process data ...
```

#### **Benefits of Explicit Returns:**

1. **Programmatic Reusability**: Commands can be invoked by other commands
2. **Cross-Platform Reliability**: Works consistently across all Python/Click versions
3. **No Sentinel Objects**: Eliminates intermittent JSON parsing errors
4. **Clean Architecture**: Commands return data, callers decide how to use it
5. **Testing**: Easier to test command return values directly

### **Rule 17: JSON Output MUST Be Pure**

All commands with `--json-output` parameter MUST output ONLY valid JSON with no additional messages:

#### **JSON Output Requirements:**

-   [ ] **No Status Messages**: Suppress all status messages when `--json-output` is enabled
-   [ ] **No CLI Formatting**: No colored text, emojis, or CLI-specific formatting in JSON mode
-   [ ] **Pure JSON Only**: Only `json.dumps()` output should be sent to stdout
-   [ ] **JSON Error Format**: Errors must be JSON-formatted when `--json-output` is enabled
-   [ ] **No Interactive Prompts**: Never use `click.confirm()`, `click.prompt()`, or any interactive input in JSON mode
-   [ ] **Use JSON Utilities**: Use `vamscli.utils.json_output` helper functions

#### **Correct JSON Output Pattern:**

```python
from ..utils.json_output import output_status, output_result, output_error

@command_group.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def my_command(ctx: click.Context, json_output: bool):
    """Command with proper JSON output handling."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Status messages only in CLI mode
        output_status("Processing request...", json_output)

        # Business logic
        result = api_client.some_operation()

        # Output result (JSON or CLI formatted)
        output_result(
            result,
            json_output,
            success_message="✓ Operation successful!",
            cli_formatter=lambda r: format_cli_output(r)
        )

        return result

    except SomeBusinessLogicError as e:
        # Error output (JSON or CLI formatted)
        output_error(
            e,
            json_output,
            error_type="Business Logic Error",
            helpful_message="Use 'vamscli related-command' for more info."
        )
        raise click.ClickException(str(e))
```

#### **Correct Confirmation Handling Pattern (for commands with --confirm flag):**

```python
@command_group.command()
@click.option('--confirm', is_flag=True, help='Confirm deletion')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def delete(ctx: click.Context, confirm: bool, json_output: bool):
    """Delete a resource (requires confirmation)."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Require confirmation for deletion
        if not confirm:
            if json_output:
                # For JSON output, return error in JSON format
                error_result = {
                    "error": "Confirmation required",
                    "message": "Deletion requires the --confirm flag",
                    "resourceId": resource_id
                }
                output_result(error_result, json_output=True)
                raise click.ClickException("Confirmation required for deletion")
            else:
                # For CLI output, show helpful message
                click.secho("⚠️  Deletion requires explicit confirmation!", fg='yellow', bold=True)
                click.echo("Use --confirm flag to proceed with deletion.")
                raise click.ClickException("Confirmation required for deletion")

        # Additional confirmation prompt for safety (skip in JSON mode). Use the shared helper
        # (from ..utils.confirmation import confirm_destructive_action): it asks only when stdin is
        # an interactive terminal, so a script or CI job with --confirm proceeds instead of reading
        # end of input and aborting. Never call click.confirm() directly after a --confirm gate.
        if not json_output:
            click.secho(f"⚠️  You are about to delete '{resource_id}'", fg='red', bold=True)
            click.echo("This action cannot be undone!")

            if not confirm_destructive_action():
                click.echo("Deletion cancelled.")
                return None

        output_status(f"Deleting '{resource_id}'...", json_output)

        # Perform deletion
        result = api_client.delete_resource(resource_id)

        output_result(
            result,
            json_output,
            success_message="✓ Resource deleted successfully!",
            cli_formatter=lambda r: f"Resource: {resource_id}"
        )

        return result

    except ResourceNotFoundError as e:
        output_error(e, json_output, error_type="Resource Not Found")
        raise click.ClickException(str(e))
```

#### **Correct Interactive Prompt Pattern (for delete commands without --confirm flag):**

```python
@command_group.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def delete(ctx: click.Context, json_output: bool):
    """Delete a resource (interactive confirmation)."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Confirmation prompt for safety (skip in JSON mode)
        if not json_output:
            click.secho(f"⚠️  You are about to delete '{resource_id}'", fg='yellow', bold=True)
            click.echo("This will remove the resource and all associated data.")

            if not click.confirm("Are you sure you want to proceed?"):
                click.echo("Deletion cancelled.")
                return None

        output_status(f"Deleting '{resource_id}'...", json_output)

        # Perform deletion
        result = api_client.delete_resource(resource_id)

        output_result(
            result,
            json_output,
            success_message="✓ Resource deleted successfully!",
            cli_formatter=lambda r: f"Resource: {resource_id}"
        )

        return result

    except ResourceNotFoundError as e:
        output_error(e, json_output, error_type="Resource Not Found")
        raise click.ClickException(str(e))
```

#### **Anti-Patterns to Avoid:**

```python
# ❌ INCORRECT - Status message pollutes JSON output
@command.command()
@click.option('--json-output', is_flag=True)
def bad_command(json_output: bool):
    click.echo("Processing...")  # VIOLATION - always outputs
    result = api_call()
    if json_output:
        click.echo(json.dumps(result, indent=2))

# ❌ INCORRECT - Error message pollutes JSON output
@command.command()
@click.option('--json-output', is_flag=True)
def bad_error_handling(json_output: bool):
    try:
        result = api_call()
        if json_output:
            click.echo(json.dumps(result, indent=2))
    except Exception as e:
        click.echo(f"Error: {e}")  # VIOLATION - not JSON formatted
        raise

# ❌ INCORRECT - Mixed output in JSON mode
@command.command()
@click.option('--json-output', is_flag=True)
def bad_mixed_output(json_output: bool):
    result = api_call()
    if json_output:
        click.echo("Success!")  # VIOLATION - text before JSON
        click.echo(json.dumps(result, indent=2))

# ❌ INCORRECT - Interactive prompt in JSON mode
@command.command()
@click.option('--json-output', is_flag=True)
def bad_interactive_prompt(json_output: bool):
    # VIOLATION - click.confirm() runs even in JSON mode
    if not click.confirm("Are you sure?"):
        return
    result = api_call()
    if json_output:
        click.echo(json.dumps(result, indent=2))

# ❌ INCORRECT - Missing JSON error for confirmation
@command.command()
@click.option('--confirm', is_flag=True)
@click.option('--json-output', is_flag=True)
def bad_confirm_handling(confirm: bool, json_output: bool):
    if not confirm:
        # VIOLATION - No JSON error format
        click.echo("Use --confirm flag")
        raise click.ClickException("Confirmation required")

    # VIOLATION - click.confirm() runs even when --confirm is provided with --json-output
    if not click.confirm("Are you sure?"):
        return

    result = api_call()
    if json_output:
        click.echo(json.dumps(result, indent=2))
```

#### **JSON Output Testing Requirements:**

```python
# ✅ CORRECT - Test JSON output purity
def test_command_json_output_pure(self, cli_runner, command_mocks):
    """Test that JSON output contains ONLY valid JSON."""
    with command_mocks as mocks:
        mocks['api_client'].api_method.return_value = {'success': True}

        result = cli_runner.invoke(cli, [
            'command-group', 'command',
            '--param', 'value',
            '--json-output'
        ])

        assert result.exit_code == 0

        # Verify output is pure JSON (no extra text)
        try:
            parsed = json.loads(result.output)
            assert isinstance(parsed, dict)
            assert parsed.get('success') == True
        except json.JSONDecodeError:
            pytest.fail(f"Output is not valid JSON: {result.output}")

def test_command_json_error_format(self, cli_runner, command_mocks):
    """Test that errors are JSON-formatted in JSON mode."""
    with command_mocks as mocks:
        mocks['api_client'].api_method.side_effect = SomeError("Test error")

        result = cli_runner.invoke(cli, [
            'command-group', 'command',
            '--param', 'value',
            '--json-output'
        ])

        assert result.exit_code == 1

        # Verify error output is pure JSON
        try:
            parsed = json.loads(result.output)
            assert 'error' in parsed
            assert parsed['error'] == "Test error"
        except json.JSONDecodeError:
            pytest.fail(f"Error output is not valid JSON: {result.output}")
```

#### **Why JSON Output Purity Matters:**

1. **Downstream Parsing**: Applications parsing CLI output expect pure JSON
2. **Automation**: Scripts and CI/CD pipelines rely on machine-readable output
3. **API Integration**: JSON output enables CLI-to-API bridging
4. **Error Handling**: Consistent error format enables programmatic error handling
5. **Testing**: Pure JSON output is easier to validate and test

#### **JSON Output Utility Functions:**

The `vamscli.utils.json_output` module provides:

-   `output_result()`: Output results in JSON or CLI format
-   `output_error()`: Output errors in JSON or CLI format
-   `output_status()`: Output status messages (CLI only)
-   `output_warning()`: Output warning messages (CLI only)
-   `output_info()`: Output informational messages (CLI only)

These utilities ensure consistent JSON output handling across all commands.

### **Rule 18: Never Log a Whole Request or Response Payload Unredacted**

The CLI writes to a rotating log file (`get_config_dir()/logs/vamscli.log`, up to 6 files) at DEBUG level regardless of whether `--verbose` is set. Anything written there **outlives the command** and, on a shared host or build agent, is readable by other local users. Several API payloads carry live credentials:

| Payload                                       | Credential                                                         |
| --------------------------------------------- | ------------------------------------------------------------------ |
| `auth login` response                         | Amazon Cognito access, refresh, and id tokens                      |
| `auth login` / `auth change-password` request | The plaintext password                                             |
| `api-key create` response                     | The one-time plaintext `vams_…` API key                            |
| Any download response                         | Presigned Amazon S3 URLs (a bearer credential in the query string) |

**Every log call that receives a whole request or response payload MUST route it through the redactor in `utils/logging.py`:**

```python
from .logging import redact_to_text    # returns a redacted string
from .logging import redact_sensitive  # returns a redacted copy of the object

logger.debug(f"Response body: {redact_to_text(response_data)}")
```

The three existing sinks are wired: `output_result` (`utils/json_output.py`), `log_api_request`, and `log_api_response` (`utils/logging.py`). **Adding a fourth sink means adding the redactor call** — there is no automatic interception, because the payload reaches the logger as an already-formatted string.

**How the redactor decides:**

-   **By key name** — a key whose normalized form (separators stripped, lowercased) contains `password`, `passwd`, `secret`, `token`, `credential`, `apikey`, `authorization`, `signature`, `privatekey`, `cookie`, or `connectionurl` is replaced. Applied recursively through dicts and sequences.
-   **By descriptive suffix (an exception)** — a key that also _ends_ in `id`, `name`, `arn`, `type`, `count`, `expiry`, `expiration`, `enabled`, or `status` names a credential rather than carrying one, so `apiKeyId`, `tokenType`, and `credentialsSecretArn` survive. `apiKeyHash` and `passwordHash` deliberately do **not** survive.
-   **By value shape** — `vams_…` keys, JWTs, `Bearer …`, and presigned-URL `X-Amz-Signature` / `X-Amz-Security-Token` parameters are scrubbed even when the key name gives no hint, covering a payload already rendered to a string.

**Two properties that must not be broken** (both pinned by `tests/test_log_redaction.py`):

1. **Redaction applies to the log file and the `--verbose` echo — never to command output or `--json-output`.** A newly created API key is displayed exactly once and cannot be retrieved again, so leaking redaction into the output path would make `api-key create` useless. `redact_sensitive` returns a **copy** and never mutates its input.
2. **Non-secret keys must survive.** This CLI logs S3 object keys constantly (`s3Key`, `objectKey`, `keyName`, `bucketExistingKey`). Over-redaction destroys the diagnostic value the log exists for, which is why the key-fragment list spells out credential names rather than matching a bare `key`.

**The `--verbose` echo masks credentials and shows everything else.** Every line `utils/logging.py` writes to the console goes through `_echo`, which applies `mask_console_text`: credential shapes (`vams_…` keys, JWTs, `Bearer …`) become `***REDACTED***`, and so do the values of `X-Amz-Signature` and `X-Amz-Security-Token` in a query string (plain or percent-encoded), a header or a mapping entry, with the parameter names kept. Request and response bodies first pass through `_console_view`, the log file's key-name redaction, so a credential-named field (`password`, `apiKey`, `idToken`, `connectionUrl`, …) keeps its name and shows a masked value. The verbose and `--debug` tracebacks of `@handle_global_exceptions()` pass through `mask_console_text` too. A new console write in `utils/logging.py` calls `_echo`, not `click.echo`; pinned by `tests/test_log_redaction.py::TestVerboseEchoMasksPresignedUrlSecrets` (which also scans the module for a write that bypasses it) and `tests/test_verbose_echo_credentials.py`. <!-- pragma: allowlist secret -->

> **One predicate, every per-key filter:** `redact_mapping_for_log()` wraps `_is_sensitive_key`, and `log_command_start`, `log_api_request`'s header filter, `log_config_info`, `log_config_diagnostic` and `log_auth_diagnostic` all use it. A new per-key log filter must call it rather than keep its own list. Each of those sites previously matched with `key.lower() in ['password', 'token', 'secret', 'key']`, which missed every parameter name the CLI actually declares -- `new_password`, `old_password`, `token_override`, `access_token` -- while the redaction visibly fired for `password` on the same line. Pinned by `tests/test_log_redaction.py::TestPerKeyLogFiltersShareOnePredicate`, which asserts both directions (the secrets are masked, and `starting_token` / `tokenType` / `apiKeyId` survive).

## 📚 **Detailed Implementation Guide**

### **Adding New API Endpoints**

#### **Step 1: Add to Constants**

```python
# constants.py
API_NEW_ENDPOINT = "/api/new/endpoint"
API_ANOTHER_ENDPOINT = "/api/another/endpoint"
```

#### **Step 2: Import in API Client**

```python
# utils/api_client.py
from ..constants import API_VERSION, API_NEW_ENDPOINT, API_ANOTHER_ENDPOINT
```

#### **Step 3: Implement API Method**

```python
# utils/api_client.py
def call_new_endpoint(self, param: str) -> Dict[str, Any]:
    """
    Call new API endpoint.

    Args:
        param: Parameter description

    Returns:
        API response data

    Raises:
        SpecificError: When specific condition occurs
        APIError: When API call fails
    """
    try:
        endpoint = f"{API_NEW_ENDPOINT}/{_path_segment(param)}"
        response = self.get(endpoint, include_auth=True)
        return response.json()

    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 404:
            raise SpecificError(f"Resource not found: {param}")
        elif e.response.status_code == 401:
            # _make_request raises the typed 403s itself
            raise AuthenticationError(f"Authentication failed: {e}")
        else:
            raise APIError(f"API call failed: {e}")

    except GlobalInfrastructureError:
        raise

    except Exception as e:
        raise APIError(f"Failed to call endpoint: {e}")
```

### **Adding New Commands**

#### **Step 1: Create Command File (if new group)**

```python
# commands/new_group.py
"""New command group for VamsCLI."""

import click

from ..utils.profile import ProfileManager
from ..utils.api_client import APIClient
from ..utils.exceptions import SpecificError, APIUnavailableError


def requires_api_access(func):
    """Decorator to check API availability before command execution."""
    # Copy from existing implementation
    pass


@click.group()
def new_group():
    """New command group description."""
    pass
```

#### **Step 2: Implement Commands**

```python
from ..utils.json_output import output_status, output_result, output_error

@new_group.command()
@click.option('-u', '--user-id', help='User ID if required')
@click.option('--param', required=True, help='Required parameter')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def new_command(ctx: click.Context, user_id: str, param: str, json_output: bool):
    """
    Brief command description.

    Detailed description with usage information.

    Examples:
        vamscli new-group new-command --param value
        vamscli new-group new-command -u user@example.com --param value --json-output
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Status messages only in CLI mode
        output_status("Processing request...", json_output)

        # Focus on business logic only
        result = api_client.call_new_endpoint(param)

        # Output result (JSON or CLI formatted)
        output_result(result, json_output, success_message="✓ Operation successful!")

    except SpecificBusinessLogicError as e:
        # Only handle command-specific business logic errors
        output_error(
            e,
            json_output,
            error_type="Specific Error",
            helpful_message="Use 'vamscli [related-command]' for more information."
        )
        raise click.ClickException(str(e))
```

#### **Step 3: Register Command in Main**

```python
# main.py
from .commands.new_group import new_group

# Add to CLI group
cli.add_command(new_group)
```

#### **Step 4: Update Imports**

```python
# commands/__init__.py
from .new_group import new_group
__all__ = ['setup', 'auth', 'new_group']
```

### **Adding New Exceptions**

#### **Step 1: Add to Exceptions File**

```python
# utils/exceptions.py
class NewSpecificError(VamsCLIError):
    """Raised when new specific condition occurs."""
    pass
```

An exception whose `--json-output` error should carry a machine-readable field beside `error` and `error_type` declares it in the dict `json_fields`, which `output_error` merges without replacing those two: `RequestBlockedError` sets `{"blockedBy": "waf" | "waf-or-stage", "requestId"?}` on the instance, and an add-on's exceptions set theirs on the class (see [Add-on Commands and MCP Tools](#add-on-commands-and-mcp-tools)). `json_fields` is merged only when it is a dict, whether it is set on the class or on the instance; any other value is left out and the error is reported without it (`tests/test_json_output_error_fields.py`). The global handler merges the same `json_fields`, by the same rule, into a global error's document when it is called with `exc=e`. A capability refusal keeps its `code`: `_with_capability_code` in `utils/api_client.py` (the 400 branches of `create_asset`, `update_asset`, `create_database` and `update_database`) appends the body's `code` in brackets to the message and sets `json_fields["code"]` when it is one of `CAPABILITY_ERROR_CODES` in `constants.py`; any other body is left as it was. The capability options of `assets create|update` and `database create|update` are repeatable, a given option overrides the same key in `--json-input`, and a conflicting pair is refused with a usage error (exit 2): the database commands check it before the command's `try`, the assets commands inside it, where `click.BadParameter` is not caught. The older database flag pairs are raised inside the `try` and exit 1. Under `--json-output` the usage error is the `UsageError` JSON document `main()` writes. `commands/assets.py` and `commands/database.py` define a command named `list`, so do not call `isinstance(x, list)` there.

#### **Step 2: Update Utils Init**

```python
# utils/__init__.py
from .exceptions import (
    # ... existing exceptions
    NewSpecificError
)

__all__ = [
    # ... existing exports
    'NewSpecificError'
]
```

#### **Step 3: Update the Global Exception Handler (global errors only)**

A `GlobalInfrastructureError` subclass gets a branch in `utils/global_exceptions.py`, ahead of any branch for a class it subclasses. `exc=e` puts its class name in `error_type` and merges its `json_fields` into the `--json-output` document:

```python
# utils/global_exceptions.py, inside handle_global_exceptions()
elif isinstance(e, NewGlobalError):
    _handle_global_error("New Error", str(e), "What the user can do next.", exc=e)
```

### **Key Constants Reference**

#### **Upload/Download Limits**

| Constant                      | Value  | Purpose                                         |
| ----------------------------- | ------ | ----------------------------------------------- |
| `DEFAULT_CHUNK_SIZE_SMALL`    | 150 MB | Small file chunk size                           |
| `DEFAULT_CHUNK_SIZE_LARGE`    | 1 GB   | Large file chunk size                           |
| `MAX_FILE_SIZE_SMALL_CHUNKS`  | 15 GB  | Threshold for large chunks                      |
| `MAX_SEQUENCE_SIZE`           | 3 GB   | Max sequence size                               |
| `MAX_PREVIEW_FILE_SIZE`       | 5 MiB  | Preview image limit (exactly 5 MiB is accepted) |
| `MAX_FILES_PER_REQUEST`       | 50     | Files per upload request                        |
| `MAX_TOTAL_PARTS_PER_REQUEST` | 1000   | Client parts per request                        |
| `MAX_PARTS_PER_FILE`          | 1000   | Client parts per file                           |
| `MAX_PART_SIZE`               | 5 GB   | S3 part size limit                              |

#### **Retry Configuration**

| Constant                           | Default | Env Var Override               |
| ---------------------------------- | ------- | ------------------------------ |
| `DEFAULT_MAX_RETRY_ATTEMPTS`       | 5       | `VAMS_CLI_MAX_RETRY_ATTEMPTS`  |
| `DEFAULT_INITIAL_RETRY_DELAY`      | 1.0s    | `VAMS_CLI_INITIAL_RETRY_DELAY` |
| `DEFAULT_MAX_RETRY_DELAY`          | 60.0s   | `VAMS_CLI_MAX_RETRY_DELAY`     |
| `DEFAULT_RETRY_BACKOFF_MULTIPLIER` | 2.0     | -                              |
| `DEFAULT_RETRY_JITTER`             | 0.1     | -                              |

Source: `tools/VamsCLI/CLAUDE.md`, "Key Constants Reference" ("Upload/Download Limits", "Retry Configuration").

## ✅ **Quality Assurance Checklist**

### **Before Implementation**

-   [ ] Requirements clearly understood
-   [ ] Architecture impact assessed
-   [ ] API endpoints identified
-   [ ] Error scenarios planned
-   [ ] Test cases outlined

### **During Implementation**

-   [ ] API endpoints added to `constants.py`
-   [ ] Custom exceptions created in `utils/exceptions.py`
-   [ ] API methods added to `utils/api_client.py`
-   [ ] Commands implemented with proper decorators
-   [ ] Error handling comprehensive
-   [ ] Help text comprehensive with examples

### **After Implementation**

-   [ ] All tests written and passing
-   [ ] Code formatted with Black
-   [ ] Type checking passes with MyPy
-   [ ] Documentation updated (README.md)
-   [ ] CLI help tested manually
-   [ ] Error scenarios tested
-   [ ] Integration tested end-to-end

## 🎯 **Common Patterns**

### **New Streamlined Command Pattern with JSON Output**

```python
# ✅ NEW PATTERN - Using @requires_setup_and_auth decorator with JSON output support
from ..utils.json_output import output_status, output_result, output_error

@command_group.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth  # Handles all global validations automatically
def my_command(ctx: click.Context, json_output: bool, ...):
    """Command with streamlined exception handling and JSON output support."""
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    try:
        # Status messages only in CLI mode
        output_status("Processing request...", json_output)

        # Focus on business logic only
        result = api_client.api_method(parameters)

        # Output result (JSON or CLI formatted)
        output_result(
            result,
            json_output,
            success_message="✓ Success message",
            cli_formatter=lambda r: format_output(r)
        )

        return result

    except SpecificBusinessLogicError as e:
        # Only handle command-specific business logic errors
        output_error(
            e,
            json_output,
            error_type="Specific Error",
            helpful_message="Use 'vamscli [related-command]' for more information."
        )
        raise click.ClickException(str(e))
```

### **Legacy Authentication Validation Pattern (Deprecated)**

```python
# ❌ OLD PATTERN - Don't use this approach anymore
# For commands requiring authentication
profile_manager = ProfileManager()

if not profile_manager.has_config():
    raise click.ClickException("Configuration not found. Please run 'vamscli setup' first.")

if not profile_manager.has_auth_profile():
    raise click.ClickException("Not authenticated. Please run 'vamscli auth login' first.")
```

### **User Input Validation Pattern**

```python
# Validate user inputs
if not validate_input(user_input):
    raise click.BadParameter("Invalid input format. Expected: [format description]")

# Prompt for missing required inputs
if not required_param:
    required_param = click.prompt("Required parameter")
```

## 🔍 **Code Review Checklist**

### **Architecture Compliance**

-   [ ] API endpoints in constants.py
-   [ ] Proper file segregation
-   [ ] Consistent import patterns
-   [ ] Exception hierarchy followed

### **Functionality**

-   [ ] Authentication checks implemented
-   [ ] Setup validation included
-   [ ] Error handling comprehensive
-   [ ] User feedback clear and helpful

### **Code Quality**

-   [ ] Type hints included
-   [ ] Docstrings comprehensive
-   [ ] Variable names descriptive
-   [ ] Code formatted and linted

### **Testing**

-   [ ] Unit tests written
-   [ ] Integration tests included
-   [ ] Error scenarios tested
-   [ ] CLI interface tested

### **Documentation**

-   [ ] README.md updated
-   [ ] Help text comprehensive
-   [ ] Examples included
-   [ ] Installation guide updated if needed

## 🚀 **Release Checklist**

### **Pre-Release**

-   [ ] Version updated in `version.py`
-   [ ] All tests passing
-   [ ] Code quality checks passed
-   [ ] Documentation complete
-   [ ] Manual testing completed

### **Build & Distribution**

-   [ ] Clean build: `rm -rf build/ dist/ *.egg-info/`
-   [ ] Build wheel: `pip install build`, then `python -m build`
-   [ ] Test installation: `pip install dist/vamscli-*.whl`
-   [ ] Verify CLI functionality
-   [ ] Create distribution package

### **Post-Release**

-   [ ] Update changelog
-   [ ] Tag release in git
-   [ ] Update documentation
-   [ ] Notify users of new features

## 📖 **Best Practices Summary**

1. **Always** add API endpoints to `constants.py`
2. **Always** use `@requires_setup_and_auth` for new API commands (or `@requires_api_access` for backward compatibility)
3. **Always** let decorators handle setup and authentication validation
4. **Always** handle only business logic exceptions in commands
5. **Always** write tests for new functionality
6. **Always** update documentation
7. **Always** use type hints
8. **Always** include comprehensive help text
9. **Always** validate user inputs
10. **Always** provide clear error messages
11. **Always** follow the new exception handling architecture
12. **Always** let global exceptions bubble up to main.py
13. **Always** match the surrounding comment density and style — describe **what** code is, not why it was added; never reference "upgrades", "new in vX", or the prompting change request in source comments (changelog narration belongs in `CHANGELOG.md` and the docs revision history, not in code)
14. **Never** call `list()`, `get()` or `set()` in a module that defines a command of that name — use `builtin_list` (see below)

### **Builtins Shadowed by Command Names**

A Click command is bound to a module-scope name, so a command named `list` makes the module attribute
`list` a `click.Command` and shadows the builtin for that whole module. A `Command` is callable and its
`__call__` runs `main()`, so `list(x)` executes that CLI command as a nested program with `x` parsed as
its argv — it does not build a list, and it raises no `TypeError` to point at the call site.

```python
# In commands/assets.py, which defines `def list(...)` as `assets list`:
list([])            # runs `assets list` -> prints the asset listing, SystemExit(0)
list({'dup.txt'})   # runs `assets list dup.txt` -> "unexpected extra argument", SystemExit(2)
```

The empty-iterable case is the dangerous one: the command emits an unrelated asset listing instead of
its own result **and exits 0**, so it looks like a successful run of a different command.

Modules that define such a command must alias the builtin and use the alias:

```python
from builtins import list as builtin_list  # Avoid namespace collision with the 'list' command

unique = builtin_list(set(conflicts))
```

`commands/metadata.py` established the idiom and `commands/assets.py` follows it. Of the command names
this CLI uses, `list`, `get` and `set` are builtins. Prefer a comprehension or `[*a, *b]` where one
will do, since neither names the builtin. No linter catches this — the rebinding is valid Python and
the call type-checks — so treat a command whose output contains another command's output as this bug
until shown otherwise.

## 🧱 **Updating Python Dependencies (uv)**

`tools/VamsCLI/uv.lock` and `tools/VamsMCP/uv.lock` are development, CI and audit files. The published packages keep their ranged dependencies (`pyproject.toml` `[project] dependencies`, `setup.py` `install_requires`, the hand-written `requirements*.txt`) and their setuptools build, so installing either with pip never needs uv and is not pinned to the lock. Do not narrow a range or raise a lower bound to move a locked version; that changes what every user installs.

-   Run the uv version `[tool.uv] required-version` names: `uvx --from uv==0.13.8 uv ...`. The `vamscli-test` and `vamsmcp-test` CI jobs install from the lock (`uv sync --frozen --extra dev`), and the `python-dependency-audit` job checks both locks.
-   Move a locked package: `uv lock --upgrade-package <package>` (one flag per package), then re-export `requirements.lock`. VamsMCP's lock resolves VamsCLI's dependencies too, so a package both locks hold (the shared packages are at the same versions today) is moved in both in the same change; no test compares the two locks. A range edit goes into `pyproject.toml`, `setup.py` and `requirements.txt` together (`tests/test_packaging_manifests.py`), then `uv lock`.
-   `requirements.lock` is a hashed export of `uv.lock` (runtime dependencies plus the `build` group, which must equal `[build-system] requires`): `uv export --frozen --no-emit-project --no-dev --no-annotate --group build -o requirements.lock`. The EDH AMI recipes install it with `--require-hashes --only-binary :all:`; the audit regenerates it and fails when it is stale. Never edit it by hand.
-   The hand-written ranged files are listed under `rangedInputs` in `.github/python-lock-exemptions.json`, each with a reason; a new hand-written `requirements*.txt` beside a lock fails the CI test unless it is a uv export. The audit fails an entry that is stale, has no `uv.lock` beside it, names a package the lock does not hold, or is installed or copied by a Dockerfile, AMI recipe, workflow, script or CDK bundling command. Keep the list to the VamsCLI files. The audit also covers every group and extra of the lock, so the `dev` extras of both packages are checked.
-   VamsMCP's lock resolves `vamscli` from `../VamsCLI` (`[tool.uv.sources]`, editable), because vamscli is not on PyPI. VamsMCP lists it in its `cli` dependency group, which uv installs by default (`[tool.uv] default-groups`), not in `[project] dependencies`, so the built `vams-mcp` wheel does not require it; the audit leaves the local package out of the export it audits. Users install both packages from the wheels built from `tools/VamsCLI` and `tools/VamsMCP`, never by name. `tests/test_install_sources.py` reads every tracked text file and fails when one of the forms its docstring lists names `vamscli` or `vams-mcp` by name: install commands (as a line, a list or tuple of strings, the argument list of an in-process `pip.main` call, or an MCP host configuration in JSON, TOML or YAML, in an escaped JSON string or in an install link's `config` value), a pip `--group` install of a group that lists either package (directly or through `include-group`), requirements and conda environment files, PEP 723 inline script metadata, `pyproject.toml`, `setup.py` and `setup.cfg`, and those files shown in a fenced Markdown block. It is a text scan of those shapes and is not exhaustive: other spellings and other files can pass it, and the docstring's "Not checked" list names known gaps only, so new or changed install text still needs a human read. Never install VamsMCP's `cli` group with pip: pip does not read `[tool.uv.sources]`.

## 🛠️ **Development Commands**

```bash
# Setup development environment
cd tools/VamsCLI
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -e ".[dev]"

# Code quality checks
black vamscli/                    # Format code
mypy vamscli/                     # Type checking
pytest                            # Run tests
pytest --cov=vamscli             # Run tests with coverage

# Build and test
pip install build                 # The build frontend (not in the dev extra)
python -m build                   # Build wheel
pip install dist/vamscli-*.whl   # Test installation

# Manual testing
python -c "from vamscli.main import main; import sys; sys.argv = ['vamscli', '--help']; main()"
```

This workflow ensures that all VamsCLI development follows established patterns and maintains the high quality standards of the codebase.
