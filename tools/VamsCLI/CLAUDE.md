# CLAUDE.md - VamsCLI (tools/VamsCLI/)

> Steering document for Claude Code when working in the VamsCLI Python CLI tool.
> Auto-loaded when the working context is within `tools/VamsCLI/`.

---

## Project Overview

VamsCLI is a Python command-line interface built with the **Click** framework for interacting with the Visual Asset Management System (VAMS) deployed on AWS. It provides authentication, configuration management, multi-profile support, and full CRUD operations against the VAMS API Gateway.

-   **Entry point**: `vamscli/main.py`
-   **Version**: Defined in `vamscli/version.py` (`__version__` and `CLI_VERSION`)
-   **Minimum API version**: `2.7` (constant `MINIMUM_API_VERSION` in `constants.py`). `requires_setup_and_auth` refuses a command when the `api_version` stored in the profile config (written by `setup` and refreshed by `auth login` through `ProfileManager.record_api_version`) is older than it, raising `VersionMismatchError` with `api_version_too_old_message()`, whose advice names the profile; no request is sent, and a profile with no or an unreadable stored version is not blocked. Raise it whenever a route the CLI calls is removed or moved without an alias. `setup` and `auth login` are not gated: they use `check_version()` (a warning and a prompt that is skipped for `--json-output`, `--skip-version-check` and stdin credentials), and `check_api_availability()` reports `compatible` without refusing.

---

## Architecture

### Directory Structure

> **Maintenance note:** Update this tree when adding new command groups, utility modules, or auth providers. See root `CLAUDE.md` Rule 11.

```
tools/VamsCLI/
  vamscli/
    main.py                  # CLI entry point, @click.group, command registration (+ ADDON_COMMANDS, CUSTOM_COMMANDS)
    version.py               # __version__ and CLI_VERSION
    constants.py             # All API endpoints, limits, config constants (re-exports addon_constants)
    addon_constants.py       # Add-on API_* paths, FEATURE_* names (mirror infra/common/addonAppFeatures.ts) and shared messages
    custom_constants.py      # FORK EXTENSION POINT: a fork's API_* paths + FEATURE_CUSTOM_* (shipped empty)
    auth/
      base.py                # BaseAuthenticator abstract class
      cognito.py             # CognitoAuthenticator (SRP, USER_PASSWORD_AUTH)
    commands/
      setup.py               # Initial CLI configuration; validate_base_url accepts https, or http for a loopback host only (also used by vams-mcp setup-remote)
      auth.py                # Login, change-password, forgot-password, logout, status, refresh, set-override, routes (API route listing)
      apiKey.py              # API key management (admin: list/get/create/update/delete) + 'user' sub-group (self-service own keys)
      zip_download.py        # Download as Zip jobs (create, list, get, download, cancel, delete); the archive URL is streamed, never printed (`--verbose` shows it with its signature and token masked)
      assets.py              # Asset CRUD operations + lifecycle history lookup (history)
      assetsExport.py        # 'assets export' sub-command, registered on the assets group in assets.py
      asset_version.py       # Asset version management (list, get, create, update, archive, unarchive, revert)
      asset_links.py         # Asset relationship/link management
      file.py                # File management (upload, download, move, copy)
      profile.py             # Multi-profile management
      database.py            # Database CRUD operations
      bucket.py              # Asset bucket registrations (list, register, access-policy, validate, enable, delete)
      tag.py                 # Tag management
      tag_type.py            # Tag type management
      metadata.py            # Metadata operations (unified API)
      metadata_schema.py     # Metadata schema management (list, get, create, update, delete)
      comment.py             # Asset comments (list, get, add, update, delete)
      subscription.py        # Asset event subscriptions (list, create, update, delete, unsubscribe, check)
      features.py            # Feature switch inspection
      search.py              # Search (OpenSearch keyword commands + `search nlp` over POST /search/nlp, gated on VECTORSEARCH)
      sync.py                # Directory sync (sync file push/pull)
      pipeline.py            # Pipeline CRUD + template + tag-schema sub-groups
      workflow.py            # Workflow CRUD + trigger sub-group + asset-less execute + per-asset execution list
      execution.py           # Execution ops: list (global), details (nested group: whole view + metadata|files|results subcommands, each paged), logs, abort, rerun, permanent-delete
      user.py                # Cognito user management
      roleUserConstraints.py # Roles, constraints, user-role assignment
      compliance.py          # Compliance: schema sub-group, bind/unbind/bindings, evaluate/sweep/state/evaluations, quarantine + cascade sub-groups, audit
      audit.py               # Audit log search: groups, search, results, show, stop, export (not `compliance audit`)
      job.py                 # Jobs (core framework): kinds, list (--all-users), get, create (--param, --params-file), cancel, output-url
      addon/
        __init__.py          # Add-on lane: ADDON_COMMANDS, registered by main.py after the core commands
        edh.py               # EDH Workstations add-on: workstation, catalog, admin (images, ami-recipe, instances, settings, capacity-reservation), container (job) sub-groups
        data_catalog.py      # Asset Data Catalog add-on: status, schema, reprocess, query (start, status, cancel, results, resolve), job (outputs, promote; ROS 2 jobs start, list and cancel through `vamscli job`)
      custom/__init__.py     # FORK EXTENSION POINT: CUSTOM_COMMANDS, registered on the root group by main.py
      industry/
        industry.py          # Industry command group
        engineering/
          engineering.py     # Engineering sub-commands
          bom/               # Bill of Materials (Dynamic_BOM.py)
          plm/               # Product Lifecycle Management (plm.py)
        spatial/
          glb.py             # GLB file combination operations
    utils/
      api_client.py          # APIClient class (HTTP, retries, error mapping); inherits AddonAPIClientMixin, CustomAPIClientMixin
      addon_api_client.py    # Add-on lane: AddonAPIClientMixin, aggregating one mixin per add-on
      addon/
        edh_api_client.py    # EdhAPIClientMixin (EDH Workstations add-on methods)
        edh_exceptions.py    # EdhError family
        data_catalog_api_client.py  # DataCatalogAPIClientMixin (Asset Data Catalog add-on methods)
        data_catalog_exceptions.py  # DataCatalogAPIError family
      custom_api_client.py   # FORK EXTENSION POINT: CustomAPIClientMixin (shipped empty)
      request_paths.py       # route_path(): one path segment per value; imports nothing from the package
      profile.py             # ProfileManager (multi-profile, config dirs)
      exceptions.py          # Two-tier exception hierarchy (~140 classes)
      global_exceptions.py   # @handle_global_exceptions() decorator
      decorators.py          # @requires_setup_and_auth, @requires_feature
      json_output.py         # output_result(), output_error(), output_status()
      system_records.py      # is_system_record_refusal(): exact match of the API's system-record 400s
      confirmation.py        # confirm_destructive_action(): extra prompt only on an interactive terminal
      zip_downloads.py       # zip-download helpers: PATH@VERSIONID parsing, request body, --wait polling, local path, text output
      jobs.py                # job helpers: --param / --params-file building (no client size cap), text output
      audit_search.py        # audit helpers: filter body, time parsing, long-poll loop, paging, export chunks, text output
      logging.py             # Rotating file logger, verbose mode
      retry_config.py        # Retry settings with env var overrides
      features.py            # Feature switch utilities
      upload_manager.py      # Multi-part upload orchestration
      download_manager.py    # Parallel download orchestration (atomic writes, size verify, mtime preservation; confined_local_path keeps each file under the download directory; saves the stored bytes, never decoding a Content-Encoding: tests/test_download_content_encoding.py; check_no_file_folder_collision refuses a download holding a file and a folder of one name before anything is written, in assets download, assets export --download-files (default layout) and sync file pull (dry runs included), with a per-command hint, one command per line (hint_lines), every value in it passed through shell_quote, which prints a value holding a control character in $'...' form; a hint names no asset whose id holds a raw C0 control character or DEL (cli_cannot_name_asset, api_client.has_control_character), and prints a local path that starts with - as ./ (path_argument): tests/test_download_file_folder_collision.py, tests/test_export_sync_file_folder_collision.py, tests/test_file_folder_hint_control_characters.py)
      file_processor.py      # File validation and processing
      sync_engine.py         # Sync plan computation (local/remote diff)
      vamsignore.py          # .vamsignore gitignore-style pattern matching
      glb_combiner.py        # GLB binary file combination
  tests/
    conftest.py              # Shared fixtures (mock_logging, cli_runner, generic_command_mocks)
    test_*.py                # One file per command group or behavior area
    industry/                # Engineering BOM and PLM command tests (engineering/bom/, engineering/plm/)
    addon/                   # Add-on command and client tests (test_edh.py, test_edh_client.py, test_edh_capacity_reservations.py, test_edh_start_status.py, test_edh_workstation_image.py, test_data_catalog.py, test_data_catalog_client.py, test_data_catalog_help_listing.py, test_data_catalog_ros2.py)
  requirements.txt           # Runtime dependencies (ranged, hand-written); matches pyproject.toml and setup.py (tests/test_packaging_manifests.py)
  requirements-dev.txt       # Dev extra (ranged, hand-written)
  requirements-build.txt     # The [build-system] requires of pyproject.toml (ranged, hand-written)
  uv.lock                    # uv's resolution of the ranges, for development, CI and the audit; never used when pip installs the package
  requirements.lock          # Hashed `uv export` of uv.lock (runtime + `build` group), which the EDH Linux AMI recipes install;
                             #   regenerate with the command in its header (infra/test/addon/edh/edhAmiRecipeLocks.test.ts)
```

### Command Groups (`setup`, the core groups, and add-on groups)

The core groups are registered in `main.py` via `cli.add_command()`:

```
setup, auth, assets, asset-version, asset-links, file, profile, database,
bucket, tag, tag-type, metadata, metadata-schema, comment, subscription, features,
search, sync, workflow, pipeline, execution, industry, user, role, api-key,
zip-download, compliance, audit, job
```

The add-on groups are registered from `commands/addon/` (`ADDON_COMMANDS`): `edh` (EDH Workstations), `data-catalog` (Asset Data Catalog). See [Add-on Commands](#add-on-commands).

Sync has a nested sub-command group:

-   `sync file push` / `sync file pull` -- directory synchronization with an asset (S3-sync-style size+mtime diff, `.vamsignore` support, archive/permanent-delete safeguards)

Pipeline / workflow / execution cover the overhauled pipeline/workflow/execution APIs:

-   `pipeline create|get|list|update|delete|unarchive`, `pipeline template create|get|list|update|delete`, `pipeline tag-schema get|set`
-   `workflow create|get|list|update|delete|unarchive`, `workflow trigger list|get|set|delete`, `workflow execute` (asset-less multi-file), `workflow list-executions` (per-asset history)
-   `execution list` (global, permission-filtered, filterable; each row carries `outputTypes`, the File/Metadata/Result subset the run produced), `execution details` (a nested group via `DetailsGroup`: `execution details <id>` is the whole detail view unchanged, and `execution details metadata|files|results <id>` page one part of it past the bound the whole view applies — `metadata` renamed from the shipped flat `details-metadata`, a BREAKING change; `files` pages the input/output file collections; `results` pages the concatenated result text (`--auto-paginate`, the default with `--output/-o FILE`, concatenates every page; `--starting-token` resumes)), `execution logs`, `execution abort` (single or `--group-id`; `--json-output` carries every top-level sibling of the handler's `message` — `warnings`, `notAbortable` — through `_payload_with_warnings`, so a field added upstream reaches scripts, the MCP server and the connectors without a CLI change), `execution rerun`, `execution permanent-delete`

Execution input file keys: `inputAssetFileKey` is the file's full bucket key and does not always start with `/{assetId}`. Text output shows the path in the asset through `utils/asset_paths.py` (`AssetPathResolver`, one `get_asset` per asset per command, mirrors backend `relative_path_in`), falling back to `(stored key: ...)`. `--json-output` stays the raw API response, with no lookup. `backend/tests/common/test_assetPathCopies.py` holds `path_in_asset` and the Isaac Sim connector's copy to the backend on every row of `web/src/common/assetPathCases.testdata.json`; a rule change adds a row there.

Comment and subscription cover the comments and subscriptions APIs:

-   `comment list|get|add|update|delete` -- every command takes `-d/--database-id` and `-a/--asset-id` (two databases may hold assets with the same asset ID). `list` takes `-v/--asset-version-id` as a query filter; `add` sends the version in the body and reports the `commentId` the API generates; `get`, `update` and `delete` address a comment by its own `-c/--comment-id`
-   `subscription create|update|delete|unsubscribe|check` -- each takes a required `-d/--database-id`, sent as `databaseId` in the body
-   `subscription list|create|update|delete|unsubscribe|check` -- every command acts only for the signed-in user: `create` and `unsubscribe` take only the caller's own user ID (`unsubscribe` removes only that entry, through its own route), `list` and `check` show only the caller, and the API refuses `update` and `delete` with 403 for every caller

Zip-download covers the Download as Zip (prepared downloads) API:

-   `zip-download create|list|get|download|cancel|delete` -- `list --all-users` (with `-d`/`-a`) lists every user's jobs for the asset through the all-users route (`API_ZIP_DOWNLOADS_ASSET_ALL_USERS`); `create` takes `--file PATH[@VERSIONID]`, `--folder`, `--whole-asset`, `--asset-version-id`/`--asset-version-alias`, `--format`, `--compression`, `--name`, `--wait [--timeout]` and `--download-to`; `download` streams a finished archive from its presigned URL to `-o` (the URL is never printed as command output, the log file redacts it, and the `--verbose` echo masks its `X-Amz-Signature` and `X-Amz-Security-Token`); `cancel` and `delete` share one DELETE route that cancels an active job and deletes a finished one, so the `APIClient` methods read the job first and refuse the other state (`ZipDownloadStateError`). Every method raises `ZipDownloadDisabledError` ("Zip downloads are not available for this deployment") from the profile's feature switches (`FEATURE_ZIPDOWNLOADS` absent from a read switch set) before any request, and from the API's 404 body when the switches were never read

Jobs covers the core Jobs API (`/jobs`, no feature switch, so no `requires_feature` and no switch precheck):

-   `job kinds|list|get|create|cancel|output-url` -- `kinds` reads `GET /jobs/kinds`; `list` reads `GET /jobs` (`--kind`, `--state`, `-d` alone or `-d` with `-a`, `--page-size` 1-100, `--starting-token`), and with `--all-users` (needs `-d`, optionally `-a`; an `-a` without `-d` is refused before any request) `GET /jobs/all-users`; `get -j` reads one of the caller's own jobs (text output lists each output id); `create --kind` takes `--params-file` (a JSON object) and repeatable `--param KEY=VALUE` (read as JSON when valid, else text; a `--param` overrides the file; no client size cap: the API names the kind's limit); `cancel -j --confirm` posts to the cancel route; `output-url JOB_ID OUTPUT_ID` posts to `/jobs/{jobId}/outputs/{outputId}/url` and prints the answer (`url`, `expiresInSeconds`; the link is a bearer credential; its own errors: 404 `JobNotFoundError` "Job output not found", 400 `InvalidJobRequestError`, 409 a plain `APIError`, never a cancel refusal). Errors: 400 `InvalidJobRequestError`, 404 `Job kind not found` `JobKindNotFoundError`, any other 404 `JobNotFoundError` (unknown, malformed, another user's job and a hidden kind answer the same, so the CLI never says whose job it is), 409 `JobNotCancellableError`, 429 `JobLimitError`. `Too many open jobs of this kind` is in `_BUSINESS_REFUSAL_429_MESSAGES`, so it skips the throttling backoff. All calls go through `APIClient._job_request`. The CLI never derives a permission: `capabilities.canCancel` is printed as the API returned it (`Can cancel: yes|no`), a 403 is the usual `PermissionDeniedError`, and `--all-users` lists what the API returned. The zip aliases and the catalog kinds move onto these routes in their own changes.

Job errors are mapped by route in `_job_http_error`: a `409` or a kind's own `404` on create is `InvalidJobRequestError` (a request refusal), `409` on cancel is `JobNotCancellableError`, `429` and `503` are `JobLimitError`. A body `code` and `retryAfterSeconds` (or a Retry-After header) go into the message and into the JSON error fields. A `429` on a `/jobs` route that carries a `code` is a refusal, not throttling, so the create is sent once.

Compliance covers the schema registry, bindings, evaluation, quarantine, cascades and the audit trail:

-   `compliance schema list|get|create|update|delete` -- `list` pages on `--max-items`/`--starting-token` (`MAX_COMPLIANCE_LISTING_PAGE_SIZE`, 200; a page leaves out schemas the caller may not read, so it may be empty while a token remains), and `--auto-paginate` (not with `--starting-token`) follows the token to the end in `_read_every_schema_page`, which stops only on an absent token, a token handed back, or `MAX_SCHEMA_LISTING_PAGES`; `create`/`update` take `--schema-file` (a JSON file path or the body inline), and the API refuses a database scope (`update -d`, or `create` of an existing name with `-d`) while the schema is bound in another database (`GLOBAL` is not refused for it); `delete` requires `--confirm` and the API refuses a schema that is still bound
-   `compliance bind|unbind|bindings` -- `-d` binds a database, `-d -a` binds one asset as an override; `--auto-eval/--no-auto-eval` (omitted: the API keeps an existing binding's setting, a new binding turns it on) is rejected with `-a` because the asset route does not read it. A database bind or unbind answers 202 and is applied in the background: the command prints the change's `apply` (`format_binding_change`), `--wait` follows it with the binding read (`COMPLIANCE_BINDING_APPLY_POLL_DELAYS`, `--wait-timeout`, default `DEFAULT_COMPLIANCE_BINDING_WAIT_TIMEOUT`) and exits 1 unless it was applied (a read that names another change, or none, is the change replaced: reported with `replacedBy`, never as a timeout) (a binding read that answers the database not found after the change was accepted is the change failing, reported with `COMPLIANCE_BINDING_APPLY_DATABASE_DELETED_REASON`, D171); `--wait` is rejected with `-a`; `compliance bindings` prints the last change
-   `compliance bind` prints `✓ Nothing changed.` when the API answers `changed: false` (the schema already bound with the same automatic-evaluation setting); `compliance state` prints an `Awaiting Re-evaluation:` line for a quarantined record a binding change reached (`awaitingReevaluationSince` / `awaitingReevaluationSchema`), or whose evaluation waits for its pipeline rules (`awaitingReevaluationReason` `evaluationPending`, its own wording). `compliance schema create|update` surfaces the pipeline-rule run-rights refusal as the existing `PermissionDeniedError` (`Access forbidden. Not authorized to run the workflow of pipeline rule rules[<n>]`): `_make_request` raises on 403 before any command-level mapping, so do not add one. A deleted database's history is read by passing `<databaseId>#deleted` as typed; the client encodes the `#` (and any `/`, `?` or `%`) in a path value, so `%23` typed is sent as the literal characters `%23`.
-   `assets capabilities` -- lists the `assetCapabilities` of `GET /secure-config` (the list the web reads; `available` is the API's answer, nothing is derived in the CLI); `--json-output` prints `{"assetCapabilities": [...]}`. The `list` command in `assets.py` shadows the builtin, so the module aliases it once (`builtin_list`) and uses that name.
-   `compliance evaluate|sweep|state|evaluations` -- `sweep -n` sweeps a schema, `sweep -d` evaluates one database's tracked assets (`POST /compliance/evaluate/{databaseId}`), exactly one of the two; `state -d` is the database overview (paged on `--max-items`/`--starting-token`; `summary`/`totalAssets` cover the full set, `assets` is one page; the options are rejected with `-a`), `state -d -a` one asset's record; `evaluations` pages on `--max-items`/`--starting-token` (the route reads its page size from `maxItems`); `sweep` reports `skipped` (bound assets the caller may not evaluate), `superseded` (assets whose evaluation a newer one had already started; marked in the list, not an error) and `assetsRemaining` (the assets the last call read and did not reach; it can be 0 while a `NextToken` remains); `_follow_sweep` continues while a `NextToken` is present, adds up each call's counts (`_SWEEP_SUMMED_COUNTS`; a call counts only the rows it read), and stops early only on `--no-follow` or a call that hands back the token it was sent; `evaluate -n` naming a schema other than the asset's bound one is a dry run (`dryRun: true`, no `evaluationId`, nothing recorded, pipeline rules counted in `pipelineRulesNotRun`), and `format_evaluation` opens with a `Dry Run: yes` line and prints no evaluation id for it
-   `compliance schema list|get` print `Format:` from the record's top-level `schemaFormat` (`legacy` rows cannot be bound, updated or evaluated); `compliance evaluate` prints `schemaVersion`, `exceptionApplied`, `hasRuleErrors` and marks `status: error` rule results with `!`; `compliance evaluate` prints `pipelineRulesWaiting` and `compliance evaluations` a `Waiting: <rule>` line for each pipeline rule of a pending evaluation whose `pipelineExecutions` entry is `waiting`/`launching` (it waits for a running execution of its workflow; no execution is named); `compliance schema create|update` print each entry of the answer's `warnings` (pipeline rules sharing a workflow) as `Warning:`; `compliance state` prints `lastEvaluationStatus` and the overview's `error` overlay bucket
-   `compliance quarantine list|release|exception|revoke-exception` -- `list` pages on `--max-items`/`--starting-token` (an authorization-filtered page may be empty while a token remains); `exception` moves the asset to the `exception` state (scoped to the bound schema's name + version); `revoke-exception` (DELETE on the exception route, no reason) returns it to its last verdict's state
-   `compliance cascade list|get|create|approve|reject` -- `list` pages on `--max-items`/`--starting-token` (`MAX_COMPLIANCE_LISTING_PAGE_SIZE`, 200); `create --no-approval` and `approve` return 202 with `state` `executing` and no result; the CLI prints a hint to poll `cascade get` until `completed` or `aborted` (`abortReason`)
-   `compliance audit [-d -a] [--event-type] [--start-date] [--end-date] [--max-items|--limit] [--starting-token]` -- pages on `--max-items` (`--limit` is an alias; `click.IntRange(1, MAX_COMPLIANCE_AUDIT_PAGE_SIZE)`, 200, the route's cap) and `--starting-token`, printing the `NextToken` hint; `-d -a` alone reads the asset's own history, and with `--event-type` or `--text` as well the command reads the global listing filtered to that asset, because the per-asset route has no such filters

Every compliance call goes through `APIClient._compliance_request` with an endpoint built by `route_path`, like every other core method: each id is one path segment and reaches the API as typed, a deleted database's `<id>#deleted` included, and a `/` in an id never addresses another route. A new compliance client method calls `_compliance_request`, not `get`/`post` directly (D134). The MCP compliance tools reach the API only through these methods.

`schema list` (`schemas`), `cascade list` (`cascades`), `bindings` (`assetOverrides`), `state -d` (`assets`), `quarantine list` (`quarantinedAssets`), `evaluations` and `audit` (`entries`) all page on `maxItems` + `startingToken` with a `NextToken`; the CLI exposes them as `--max-items` (IntRange to the route cap) and `--starting-token`.

Search has a repeatable `--capability <id>` on `search assets` and `search simple` (#3001): it sends `assetCapabilities` (any-of) to `POST /search` and `POST /search/simple`. `_validate_capability_ids` checks the id shape, repeats and the 32-id limit before the request; whether an id is known is the server's decision (an unknown id is its generic `400`, which the existing `InvalidSearchParametersError` branch prints). The list is indexed on assets only, so `search files` has no such option and `search simple --entity-types file --capability` returns nothing. The table and CSV formatters print every `_source` key, so a `list_assetcapabilities` column appears for assets that carry capabilities; `--json-output` is unchanged. No connector parses `search` output (checked for IsaacSim and ArcGIS Pro), and the MCP tools call `APIClient.search_query` and `search_simple` directly, so no version roll is needed.

Audit covers the audit log search API (`/audit/*`). Every `audit` command is gated by `@requires_feature(FEATURE_AUDITLOGSEARCH, AUDIT_SEARCH_DISABLED_MESSAGE)` (the `AUDITLOGSEARCH` switch in the deployment feature list, present unless `app.auditLogging.search.enabled` is false; off in the EU Sovereign template): without it the command prints "Audit Log Search is not enabled on this deployment" and makes no API call. Present in the list = enabled; the feature is new in 2.7.0, so no older deployment has routes without the key:

-   `audit groups|search|results|show|stop|export` -- `groups` lists the log groups the caller may search with the deployment's limits; `search` starts a search (`APIClient.start_audit_query`), waits with the server long poll (`wait_for_audit_query`: sequential polls of `wait=20`, honours `pollAfterMs`, retries a dropped poll `AUDIT_NETWORK_RETRIES` times, gives up after `--timeout` with `AuditSearchTimeoutError` carrying the handle) and reads up to `--max-rows` rows; `--no-wait` prints the handle; `results --handle` reads one page (`--page-token`) or `--all` up to `--max-rows`; `show --handle --record-id` pages the search until it finds the `recordId` (there is no single-record route); `stop` is not destructive and takes no `--confirm`; `export --format csv|ndjson` joins the API's chunks in order and writes them verbatim, to `-o FILE` (written beside the target and moved into place, refuses an existing file without `--overwrite`) or standard output. The API's `warnings` (for example `recheckTimeBudget`, set on a page or export chunk whose server-side recheck ran out of time, so rows may be missing) reach every output: `audit_search.merge_warnings` keeps the start answer's and every page's or chunk's entries once (`collect_rows`, `search`, `export`), the text views print each as `Warning:`, an export to standard output prints them on standard error after the text, and `--json-output` carries them as `warnings`. Every `audit` command returns its result (Rule 16). Filters are repeatable options built by `utils/audit_search.build_filters`; `--contains` (3 to 64 characters of `[A-Za-z0-9 ._:@+/-]`, at most 3) and the 20-value cap are checked before any request and a refused term is never echoed. `includeProbes` is always sent (false unless `--include-probes`). Time options take `24h`/`7d`, `now`, ISO 8601 or epoch seconds.
-   The CLI never counts, hides or infers rows: it prints `rowCount` and rows as the API returned them, never a count of records the caller may not see, and a stopped (`Cancelled`) search shows no rows. The generic 403 (route, or any unknown, undeployed or not-allowed group) is the usual `PermissionDeniedError`; the one 404 is `AuditQueryNotFoundError` whichever of unknown, expired, someone else's or no-longer-allowed it was; a 400 is `InvalidAuditRequestError` carrying the server's generic text. A deployment without the routes (the gateway's `Missing Authentication Token` 403) is `AuditSearchNotSupportedError`. Every call goes through `APIClient._audit_request`. `vamscli compliance audit` is the compliance evaluation trail and is unrelated; the two commands' help text cross-references each other.
-   Audit content stays out of the CLI log file: `redact_sensitive` (`utils/logging.py`, `_summarize_audit_payload`) replaces a start body's `contains` terms and `users`/`entityIds`/`apiKeyIds` values, a page's `Items`, an export chunk's `content` and a shown row's detail with counts, lengths and the row identity (pinned by `tests/test_audit_api_client.py::TestLogFileKeepsAuditContentOut`). The values typed for `--contains`, `--user`, `--entity-id` and `--api-key-id` are kept out of the `Command arguments` log line and the `--verbose` argument echo by `LogMaskedOption` (the `--verbose` request and response echo goes through `_console_view`, which masks credentials and applies the same audit summary, and is never written to the log file) (`utils/logging.py`): mark any option whose value says what or who is being looked for with `cls=LogMaskedOption` and `log_command_start` logs only a count and a length (`tests/test_audit_log_masking.py`, which reads the real log file). `--contains` limits come from `audit groups` (`audit_search.get_contains_limits`, cached per deployment and profile for 5 minutes; defaults 3 terms and 64 characters when unavailable); the MCP audit tools call the same helper.

Bucket covers the asset bucket registrations (`GET /buckets`, and the run-time registration routes `POST /buckets/register`, `GET/PUT/DELETE /buckets/{bucketId}`, `POST /buckets/{bucketId}/validate`, `GET /buckets/{bucketId}/accessPolicy`):

-   `bucket list|get|register|update|enable|disable|validate|delete|access-policy` -- `list` reads `GET /buckets` on every deployment (`--show-inactive` sends `showInactive`, `BUCKET_QUERY_SHOW_INACTIVE`, and `showDisconnected` too, `listing_params`, so a deployment before 2.8.0, which reads only `showDisconnected`, still lists the disconnected rows) with the paging and text view `database list-buckets` uses (`utils/bucket_registrations.py`: `collect_bucket_listing`, `format_bucket_listing`; `database list-buckets` keeps its lines, `bucket list` adds the run-time fields with `detailed=True`). Every other command carries `@requires_feature(FEATURE_RUNTIMEBUCKETS, runtime_buckets_off_message)`: `requires_feature` also takes a function of the profile manager, and the message tells the cases apart by the sign-in's record (`ProfileManager.reports_runtime_bucket_registration()`, whether `/secure-config` answered `runtimeBucketRegions`, `SECURE_CONFIG_RUNTIME_BUCKET_REGIONS`): `RUNTIME_BUCKETS_DISABLED_MESSAGE` (the setting is off), `RUNTIME_BUCKETS_UNSUPPORTED_MESSAGE` (a VAMS version before 2.8.0) or `RUNTIME_BUCKETS_DISABLED_OR_UNSUPPORTED_MESSAGE` (a profile signed in by a CLI that did not record it). The text views print the Bucket Management labels (`CHECK_LABELS`, `run` and `start` included), one time format, the history line (`history_line`, a port of the web page's rule, held to the backend's `tests/fixtures/bucketHistoryLines.json`), a check whose result is `notRun` (or `fail` with `BUCKET_CHECK_NOT_RUN_REASON`, a server before `notRun`) as not run with a `Summary:` line that names the failed checks, a `To pass:` line under a failed or warned check from `BUCKET_CHECK_TO_PASS` (`constants.py`, the web report's `CHECK_HELP` `toPass` texts; `backend/tests/handlers/buckets/test_cli_check_texts.py` holds one to every check id the backend defines and each to the web's), `Tag Synced Objects: No` only for an answered `false`, and `KMS Key: not reported` when the answer has no `bucketKmsKeyArn`; `register` prints its next steps as CLI commands (`--json-output` keeps the API's `nextSteps`). `enable`/`disable` send only `status` through `update_bucket`; `update` sends only the options given (`--remove-bucket-kms-key` sends `bucketKmsKeyArn: ""`) and refuses an empty change. `validate --wait` prints a progress line per read and reads the registration (`wait_for_bucket_validation`, every `BUCKET_VALIDATION_POLL_INTERVAL_SECONDS`, `--timeout` up to `MAX_BUCKET_VALIDATION_WAIT_TIMEOUT`) until its run ends: `failed` raises `BucketValidationFailedError` (its `json_fields` carry the checks), a newer run `BucketRegistrationConflictError`, the timeout `BucketValidationTimeoutError`; each exits 1. `delete` needs `--confirm` (`confirm_destructive_action`) and prints the API's `action` (`removed` or `disconnected`). `access-policy` prints each generated document in full (`format_bucket_access_policy`: bucket policy with its size and the 20 KB limit, key-policy statements, the EventBridge entry, the CORS rule, their steps and the notes); `--json-output` is the answer unchanged.
-   The client methods (`get_bucket`, `register_bucket`, `update_bucket`, `validate_bucket`, `delete_bucket`, `get_bucket_access_policy`) map the API's 400, 404 and 409 through `_bucket_registration_error` to `InvalidBucketRegistrationError`, `BucketRegistrationNotFoundError` (only on a route that names a registration; the API answers the same `Bucket not found` for one the role may not read) and `BucketRegistrationConflictError`, each with the API's fixed reason. A 403 is `PermissionDeniedError` from `_make_request`; a route the deployment answers as missing (`RouteNotDeployedError`: the switch was turned off after sign-in) is `BucketRegistrationUnavailableError` with `RUNTIME_BUCKETS_UNAVAILABLE_MESSAGE` (sign in again). `enable` and `delete` add a next step to three fixed 409 reasons, matched in lower case on `BUCKET_NOT_VALIDATED_FRAGMENT` (validate first), `BUCKET_ENABLE_VALIDATION_RUNNING_FRAGMENT` (follow the running validation with `bucket get`, then enable again) and `BUCKET_DELETE_ACTIVE_FRAGMENT` (disable first); `backend/tests/handlers/buckets/test_cli_refusal_fragments.py` holds each to the backend's message, and `tests/bucket_refusals.py` is the only copy of the API texts the CLI test fake answers. The CLI derives no permission: every state it prints is the API's.

Industry has nested sub-command groups:

-   `industry engineering bom <command>`
-   `industry engineering plm <command>`
-   `industry spatial glb <command>`

---

## Critical Rules

### 1. Exception Hierarchy - Two Tiers

The exception system in `utils/exceptions.py` has a strict two-tier design:

```
VamsCLIError (base)
  GlobalInfrastructureError    --> handled by @handle_global_exceptions() in main.py
    SetupRequiredError
    AuthenticationError
    APIUnavailableError
    ProfileError
    InvalidProfileNameError
    ConfigurationError
    OverrideTokenError
    TokenExpiredError
    PermissionDeniedError
    RequestBlockedError
    VersionMismatchError
    RetryExhaustedError
    RateLimitExceededError
  BusinessLogicError           --> handled by individual commands
    APIError (+ InvalidRequestPathError)
    AssetError (+ 5 subclasses)
    DatabaseError (+ 5 subclasses)
    FileError (+ 14 subclasses)
    SyncError (+ 5 subclasses)
    TagError (+ 7 subclasses)
    AssetVersionError (+ 5 subclasses, includes AssetVersionArchiveError)
    AssetLinkError (+ 7 subclasses)
    CommentError (+ 2 subclasses)
    SubscriptionError (+ 3 subclasses)
    ZipDownloadError (+ 10 subclasses)
    MetadataSchemaError (+ 3 subclasses)
    SearchError (+ 5 subclasses)
    WorkflowError (+ 4 subclasses)
    CognitoUserError (+ 4 subclasses)
    RoleError (+ 4 subclasses)
    ConstraintError (+ 5 subclasses)
    UserRoleError (+ 4 subclasses)
    AuditSearchError (+ 5 subclasses)
    ComplianceError (+ 3 subclasses: ComplianceSchemaNotFoundError, ComplianceCascadeNotFoundError, InvalidComplianceDataError)
    BucketRegistrationError (+ subclasses: BucketRegistrationNotFoundError, InvalidBucketRegistrationError, BucketRegistrationConflictError, BucketValidationFailedError, BucketValidationTimeoutError, BucketRegistrationUnavailableError)
    EdhError (+ 19 subclasses; add-on, in utils/addon/edh_exceptions.py)
    ProfileAlreadyExistsError
```

**Rules**:

1. Global infrastructure exceptions are **never** caught in commands -- they propagate to the global handler
2. Business logic exceptions are **always** caught and handled within the command that raises them
3. New exception classes must inherit from the correct tier
4. Every domain area has a base class (e.g., `AssetError`) and specific subclasses

### 2. Command Structure Pattern

Every command follows this exact pattern (full skeleton in [Templates](#templates)):

```python
@domain.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def list(ctx: click.Context, json_output: bool):
    """List all items."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    output_status("Retrieving items...", json_output)
    try:
        result = api_client.some_method()
        output_result(result, json_output, success_message="Items retrieved successfully")
    except DomainSpecificException as e:
        output_error(e, json_output, error_type="Domain Error")
        raise click.ClickException(str(e))
```

**Rules**:

1. Always use `@click.pass_context` before `@requires_setup_and_auth`
2. Always accept `json_output: bool` parameter on commands that produce output
3. Always use `get_profile_manager_from_context(ctx)` -- never construct `ProfileManager()` directly in commands
4. Always use `output_status()`, `output_result()`, `output_error()` from `json_output.py`
5. Never print directly with `print()` or bare `click.echo()` in commands that support `--json-output`
6. Comment `# Setup/auth already validated by decorator` at top of command body
7. Catch only `BusinessLogicError` subclasses in commands; never catch `GlobalInfrastructureError`
8. A destructive command refuses to run without `--confirm`. Its extra "Are you sure you want to proceed?" question (text mode only; `--json-output` never asks) goes through `confirm_destructive_action()` in `utils/confirmation.py`, which asks only when stdin is an interactive terminal and otherwise treats the required `--confirm` as the confirmation. Never call `click.confirm` after a `--confirm` gate: with no terminal on stdin (a script, a pipe, CI, a connector) it reads end of input and aborts with `Operation cancelled by user.`, so `--confirm` alone could never complete the command. `CliRunner`'s stdin is not a terminal, so a test of the prompt itself takes the `interactive_stdin` fixture; `tests/test_destructive_confirmation.py` covers every site.
9. A `helpful_message` must fit every error its `except` clause catches. Where the API can also answer with a system-record refusal (a 400 on a system pipeline or workflow, which names what stays editable), pass `None` when `is_system_record_refusal(e)` (`utils/system_records.py`) is true, as `pipeline create` and `pipeline template create` do. Where a hint fits only one of the API's 400s, show it only for that 400 and pass `None` otherwise, as `workflow trigger set` does for its trigger-type hint (only after the API's `Unsupported trigger type` 400).

### 3. API Client Patterns

The `APIClient` class in `utils/api_client.py`:

```python
api_client = APIClient(config['api_gateway_url'], profile_manager)
```

**Key behaviors**:

-   Wraps `requests.Session` with `DEFAULT_TIMEOUT = 30`
-   Sets headers: `Content-Type: application/json`, `User-Agent: vamscli/{version}`
-   Bearer token from `ProfileManager.load_auth_profile()`
-   Pre-flight token validation for override tokens (checks expiry before request)
-   Refuses an endpoint whose path has an empty, `.` or `..` segment (raw or percent-encoded), a control character (raw or percent-encoded), or a raw `?` or `#` with `InvalidRequestPathError` before anything is sent: the URL join drops or resolves such a segment and changes a path that contains a control character, and a `?` or `#` ends the path, so a path value carrying one would address another route. Query parameters go in `params=` (`tests/test_api_request_path.py`)
-   Endpoints are built with `route_path(API_X, name=value)`, never `API_X.format(...)`: it percent-encodes a `/`, `?`, `#` or `%` in each value so the value stays in its own segment and the API, which decodes each path value once, reads it as given; every other character is left to requests. It lives in `utils/request_paths.py`, which imports nothing from the package, so the add-on and fork mixins import it at module level (`api_client` re-exports it). A ratchet test fails on a new `API_*.format(` call outside the EDH client, which encodes an image, recipe, version or job id with `_edh_path_value` and refuses a workstation or capacity-reservation id that is not one valid segment (`_edh_session_id`, `_edh_capacity_reservation_id`) before any request; VamsMCP's `tests/test_path_value_encoding.py` holds `vams_mcp` to the same rule
-   HTTP 429: Exponential backoff with jitter, respects `Retry-After` header. A 429 whose body is a known business refusal (`_BUSINESS_REFUSAL_429_MESSAGES`: the per-user active zip download cap, plus each add-on's own from `ADDON_BUSINESS_REFUSAL_429_MESSAGES` in `addon_constants.py`, such as the EDH quota refusal, which `_edh_error` raises as `EdhQuotaExceededError`; `api_client.py` names no add-on) is not throttling and goes straight to the caller's status mapping, since backing off cannot clear it
-   HTTP 401: Auto-refresh token (Cognito only), fails immediately for override tokens (`OverrideTokenError`); a 401 that persists through `MAX_AUTH_RETRIES` refreshes raises `AuthenticationError`, also with `raise_http_errors=True`. From v2.7.0 the authorizer answers a credential it does not accept (expired or invalid token; unknown, disabled or expired API key) with 401 (#1212)
-   HTTP 403: Classified by the party that answered it (see the table below); only the authorizer's deny and an unclassified (`unknown`) 403 are refreshed and resent (kept for APIs older than v2.7.0, which answered a rejected token with the authorizer's 403)
-   Refresh is single-flight across threads (`_TOKEN_REFRESH_LOCK`, which is not reentrant). A request the refresh makes itself (the login-profile and feature-switch reads after a re-authentication with saved credentials) is answered without a further refresh (`_REFRESH_IN_PROGRESS`), so a 401 or an authorizer 403 on it ends the refresh instead of leaving the thread waiting on its own lock (`tests/test_token_refresh_reentry.py`)
-   HTTP status to exception mapping in response handlers:
    -   `404` --> `NotFoundError` variants
    -   `409` --> `AlreadyExistsError` variants
    -   `403` --> `RequestBlockedError`, `PermissionDeniedError`, `TokenExpiredError` or `APIError`, raised by `_make_request` itself
    -   `429` --> `RateLimitExceededError` / `RetryExhaustedError`
-   A method that maps its own status codes (catches `requests.exceptions.HTTPError` and raises its own error for a `400`, `404` or `503`) passes `raise_http_errors=True` to `post()` / `get()`. Without it the request wrapper turns every non-2xx into its generic error first, and the method's own branches never run. Its tests replace only `session.request`, so the call goes through the wrapper; a test that mocks `post()` cannot catch the gap (`search_nlp`, `search_query`, `search_simple`). `tests/test_api_client_status_mapping.py` is the ratchet: it parses `api_client.py` and fails for any method with an `except requests.exceptions.HTTPError` arm that sends a request without `raise_http_errors=True`, or that keeps a `401`/`403` arm (the request wrapper raises `AuthenticationError` and `PermissionDeniedError` before any arm runs). Such a method ends its arm with `raise _generic_api_error(e, "Failed to ...: ")`, so a status it does not map reads, and is scrubbed, as it does for a method that does not opt in; never `str(e)`, which carries the request URL. Every typed error raised in such an arm goes through `_json_as_api_error(e, TypedError(...))`: the class stays typed for the commands' `except` clauses, but its `--json-output` and MCP `error_type` stays `APIError` (owner decision 45; read it with `error_type_name`, never `type(e).__name__`), and a 404 appends the server's message to the CLI's wording. A command catches the typed errors of the methods it calls (the same test audits it), and `utils/global_exceptions.py` reports any `BusinessLogicError` a command missed as "Error" with `error_type` set, not "Unexpected error".

**HTTP 403 classification.** `_classify_403(response)` (module level in `api_client.py`, never raises) names the party that answered from the response alone, and `_make_request` raises before the `raise_http_errors` re-raise. A 403 from another host that a followed redirect reached (`_redirected_host`: a non-empty `response.history` and a final host other than the request's, such as the presigned Amazon S3 URL of a staged `assets export` payload) is not classified: it is `APIError` (`_REDIRECT_TARGET_REFUSED_MESSAGE`) naming that host, never the URL, after one send. Any other status from such a host is `APIError` (`_REDIRECT_TARGET_FAILED_MESSAGE`) naming the host and status, a transport failure there names the host and the failure type (`_raise_if_redirect_target_unreachable`), and the fallback text of every other transport error passes through `scrub_text`. Only the authorizer's deny can be cured by a fresh token, so only it and an unclassified (`unknown`) 403, which may be one, are refreshed and resent:

| Kind (first match)                                                       | Raised                                                                                                                                                                                                                                                                                 |
| ------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `waf`: JSON `blockedBy == "waf"`, or CloudFront's "request blocked" text | `RequestBlockedError(confirmed=True)`, with or without auth; one send                                                                                                                                                                                                                  |
| `waf_or_stage`: the body is exactly `{"message": "Forbidden"}`           | With auth, `RequestBlockedError(confirmed=False)`, one send; without auth, `APIError` + `_STAGE_HINT` naming both causes (the original `HTTPError` with `raise_http_errors=True`)                                                                                                      |
| `no_route`: `Missing Authentication Token`, or its `x-amzn-ErrorType`    | `RouteNotDeployedError` (an `APIError`) naming the method and URL path, never the body; one send. A caller that must tell a final answer from a transient one catches it (`get_upload_status` maps it to `UploadStatusNotFoundError`)                                                  |
| `resource_policy`: `execute-api:invoke` in `Message` or `message`, auth  | `PermissionDeniedError(_RESOURCE_POLICY_MESSAGE)`; one send                                                                                                                                                                                                                            |
| `handler`: any other lowercase `message`, with auth                      | `PermissionDeniedError.for_code(code)("Access forbidden. " + message, code=code)`: the subclass whose `forbidden_code` is the body's `code` (an add-on may define one in its exceptions module; it stays a permission denial), else `PermissionDeniedError`, with `code` set; one send |
| `authorizer`, `unknown`, with auth                                       | The override-token checks, then a Cognito refresh up to `MAX_AUTH_RETRIES`; a failed refresh is `TokenExpiredError` or `PermissionDeniedError` as before, and a deny that outlasts the retries `PermissionDeniedError(_AUTHORIZER_DENIED_MESSAGE)`                                     |

`RequestBlockedError` carries `json_fields` `{"blockedBy": "waf" | "waf-or-stage", "requestId"?}` (the marker body's request ID, else the first non-blank `x-amz-apigw-id`, `x-amz-cf-id` or `x-amzn-RequestId` header: the IDs the regional web ACL log, the CloudFront web ACL log and the API Gateway access log record), never clears stored credentials (`call_login_profile` re-raises global errors), and is printed under `Request Blocked`, ahead of the `AuthenticationError` branch, with `WAF_ADMIN_HINT` (`WAF_OR_STAGE_ADMIN_HINT`, which also names the stage-path check, when `confirmed` is false) and the request ID. Its texts carry no sign-in wording (`auth login`, `401`, `token has expired`, `Authentication failed`), which the IsaacSim connector would class as a credential failure; `tests/test_api_403_classification.py::TestBlockWording` holds them to that. `check_api_availability` raises `RequestBlockedError` for the marker, `APIUnavailableError` naming both causes for a bare `Forbidden`, and `PermissionDeniedError(_VERSION_CHECK_DENIED_MESSAGE)` for an authorizer deny (the request carries no token, so the message names the source IP restriction). `requires_api_access` re-raises all three, so a blocked or refused version check stops `auth login`, `auth change-password` and `auth forgot-password` before any Cognito call; `setup` refuses a URL whose stage probe the web ACL blocked.

**Injected per-call token (#1338).** `APIClient(base_url, bearer_token=token)` is for a process that serves several users (a remote MCP server builds one client per request from the caller's token). The token is held on that instance only and sent as `Authorization: Bearer <token>`; with no `profile_manager` given, `profile_manager` is `None` and no profile (not even the active-profile file) is read or written. A 401 raises `AuthenticationError(_INJECTED_TOKEN_REJECTED_MESSAGE)` and an authorizer deny `PermissionDeniedError(_INJECTED_TOKEN_DENIED_MESSAGE)` after one send, without a refresh (`_try_refresh_token` returns `False`); handler, resource-policy and web ACL 403s are classified as usual; `call_login_profile` deletes nothing. A token with whitespace (including a `Bearer ` prefix) or a control character raises `ValueError` without echoing it. The request log still records the call with the `Authorization` header redacted. Tests: `tests/test_api_client_injected_token.py`. No CLI flag sets it; `auth login --token-override-stdin` is unchanged.

**Rules**:

1. Always pass `profile_manager` to `APIClient` constructor (a CLI command never passes `bearer_token`; see below)
2. Never make raw `requests` calls -- always go through `APIClient`
3. API endpoint constants are in `constants.py` as format strings (e.g., `API_DATABASE_ASSETS = "/database/{databaseId}/assets"`)
4. New API methods go in `api_client.py` (an add-on's in its mixin under `utils/addon/`), not in command files
5. In an `APIClient` method, every broad handler that raises -- a bare `except`, or one naming `Exception`, `BaseException` or `VamsCLIError` -- is preceded by `except GlobalInfrastructureError: raise` in the same `try`, and a handler naming `GlobalInfrastructureError` or a subclass re-raises with a bare `raise`; a handler that swallows the error or returns a value is exempt. The ratchet `tests/test_api_client_global_error_guards.py` fails otherwise. This keeps a web ACL block, a permission denial or an expired token typed through every `APIClient` method; `utils/upload_manager.py`, `utils/download_manager.py` and a few command wrappers still record one per file, upload sequence or item, with its message but without its heading or `json_fields`

### 4. JSON Output Contract

All commands must support `--json-output` for machine-readable output:

```python
# Use output helpers from utils/json_output.py
output_status("Processing...", json_output)    # Suppressed in JSON mode
output_result(data, json_output)               # Pure JSON in JSON mode
output_error(exception, json_output)           # JSON error + sys.exit(1) in JSON mode
output_warning("Caution!", json_output)        # Suppressed in JSON mode
output_info("Hint text", json_output)          # Suppressed in JSON mode
```

**Rules**:

1. In JSON mode, `output_error()` calls `sys.exit(1)` -- the `raise click.ClickException()` after it only runs in CLI mode
2. Never use `click.echo()` directly in commands that support `--json-output` -- it would pollute JSON output
3. Status/warning/info messages are suppressed when `json_output=True`
4. CLI mode uses colored output via `click.secho()` with `fg='green'`, `fg='red'`, etc.
5. The JSON error object is `{"error", "error_type"}` plus the exception's `json_fields`, merged without replacing those two and only when it is a dict, whether it is set on the class or on the instance (any other value is left out) -- `RequestBlockedError` carries `{"blockedBy": "waf" | "waf-or-stage", "requestId"?}` on the instance, and an add-on's exceptions set theirs on the class ([Add-on Commands](#add-on-commands)); `tests/test_json_output_error_fields.py` holds `output_error` to that. A global error's document (`_global_error_data` in `utils/global_exceptions.py`) is `{"error": "<Heading>: <message>", "error_type", ...json_fields, "additional_info"?}`, also on stdout; in text mode its `✗ <Heading>: <message>` line goes to stderr and its `additional_info` lines to stdout. Both exit 1. A capability refusal keeps its `code`: `_with_capability_code` in `utils/api_client.py` (the 400 branches of `create_asset`, `update_asset`, `create_database` and `update_database`) appends the body's `code` in brackets to the message and sets `json_fields["code"]` when it is one of `CAPABILITY_ERROR_CODES` in `constants.py`; any other body is left as it was. The capability options of `assets create|update` and `database create|update` are repeatable, a given option overrides the same key in `--json-input`, and a conflicting pair is refused with a usage error (exit 2): the database commands check it before the command's `try`, the assets commands inside it, where `click.BadParameter` is not caught. The older database flag pairs are raised inside the `try` and exit 1. Under `--json-output` the usage error is the `UsageError` JSON document `main()` writes. `commands/assets.py` and `commands/database.py` define a command named `list`, so do not call `isinstance(x, list)` there.
6. A command that runs another command (`industry spatial glbassetcombine` runs `assets export`, `assets create` and `file upload`; `industry engineering bom bomassemble` runs `glbassetcombine`, `assets create` and `file upload`) calls it through `invoke_nested_command(ctx, json_output, command, **params)`, never by swapping `sys.stdout` by hand. It runs the command with `json_output=True` and its stdout captured, restores stdout on every path, and passes a nested `output_error()` failure on as one error document (JSON mode) or a `✗` line on stderr (CLI mode) with the nested exit code. Its keyword-only `error_fields` adds fields to that document: once `--asset-create-name` has created the asset, both commands add `createdAssetId` to any later error, so a caller does not retry and create a second asset. A caller that can go on without the nested result passes the keyword-only `raise_on_error=True` instead: the failure is raised as `NestedCommandError` (the nested error document's message and `error_type`) before anything is printed, and the caller handles it; `bomassemble` does so for `glbassetcombine`, leaving the part out and listing it under `skipped_parts` (#2915). A nested `file upload` returns its result with `overall_success: false` instead of exiting 1 (`invoked_from_another_command`), so both commands pass each upload's result to `raise_if_upload_failed()` (`commands/industry/spatial/glb.py`), which raises `FileUploadError` naming the files that were not stored (#1349, #1359)
7. **A command that ends non-zero without raising exits with `sys.exit(n)`, never `ctx.exit(n)`.** `main()` runs the CLI with `standalone_mode=False`, under which Click turns `ctx.exit(n)` into a return value that the entry point drops, so the installed CLI exits 0 while `CliRunner` (standalone) sees `n`. `compliance bind|unbind --wait` exited 0 on a timeout, failure or stop this way (D167, #335). Test such an exit through `main()`, as `TestTheWaitsExitStatusThroughTheEntryPoint` in `tests/test_compliance_commands.py` does.
8. **State fields the API returns are shown in the text formatter and passed through unchanged in JSON.** `bucketStatus` (asset and database) and `status` (bucket) print as a `Bucket Status` / `Status` line only when the registration is not `active`; `database get` and `database list` print `Base Assets Prefix` and `Bucket Layout` (`bucketLayout`, answered from 2.8.0; no line without it) under the bucket name; `--json-output` prints the response as received. `database list-buckets --show-disconnected` sends the `showDisconnected` query parameter (`BUCKET_QUERY_SHOW_DISCONNECTED`). `database list-buckets --show-inactive` and `bucket list --show-inactive` send `showInactive` (`BUCKET_QUERY_SHOW_INACTIVE`), which also lists `pending` and `disabled` run-time registrations. `assetLocation` has two meanings: in asset JSON `assetLocation.Key` is a key from the bucket root; in `sync file` results and `--asset-location` options it is a folder inside the asset, which `sync` results also carry as `assetPath`. `tests/test_cli_gaps_2371.py` fails when a click `--option` or a command is named on no docs-site page that names its command path, so a new option needs its row in `documentation/docusaurus-site/docs/`.

### 5. Decorator Usage

Three decorators in `utils/decorators.py` and `utils/global_exceptions.py`:

| Decorator                         | Purpose                                  | Use When                                                                                            |
| --------------------------------- | ---------------------------------------- | --------------------------------------------------------------------------------------------------- |
| `@requires_setup_and_auth`        | Validates setup, checks API, logs timing | All authenticated commands (default)                                                                |
| `@requires_feature(feature_name)` | Gates behind feature switches            | Commands that run only when a feature switch is enabled (e.g., `vamscli features example-govcloud`) |
| `@handle_global_exceptions()`     | Top-level infrastructure error handler   | Only on `cli()` group and `main()` in main.py                                                       |

**Decorator stacking order** (bottom of stack executes first):

```python
@domain.command()
@click.option(...)
@click.pass_context
@requires_setup_and_auth       # Validates setup/auth before command runs
def my_command(ctx, ...):
```

For feature-gated commands, pass the switch as a `FEATURE_*` constant from `constants.py`:

```python
from ..constants import FEATURE_GOVCLOUD

@domain.command()
@click.option(...)
@click.pass_context
@requires_setup_and_auth
@requires_feature(FEATURE_GOVCLOUD, "GovCloud features are not enabled for this environment.")
def my_feature_command(ctx, ...):
```

**Rules**:

1. `@handle_global_exceptions()` is ONLY applied at the top level (`cli()` and `main()`)
2. `@requires_setup_and_auth` goes on every command that needs API access
3. `@requires_feature()` goes AFTER `@requires_setup_and_auth` in the stack (closer to function)
4. Never add `@requires_api_access` to new commands -- it is legacy, use `@requires_setup_and_auth`
5. `@requires_feature()` takes a `FEATURE_*` constant from `constants.py`, never a string literal; `vamscli features example-govcloud` and `vamscli features example-location` (`commands/features.py`) are the reference uses. The `user cognito` commands carry no feature gate: a deployment with Cognito disabled answers them with a `400`, which `APIClient` reports as `Cognito not enabled: ...` (`_is_cognito_unavailable` in `utils/api_client.py`)

### 6. Profile Management

`ProfileManager` in `utils/profile.py` manages multi-profile configuration:

-   Platform-specific config directories:
    -   Windows: `%APPDATA%/vamscli/`
    -   macOS: `~/Library/Application Support/vamscli/`
    -   Linux: `~/.config/vamscli/`
-   Files per profile: `config.json`, `auth_profile.json`, `credentials.json`
-   Active profile tracked in `active_profile.json`
-   Profile name validation: 3-50 chars, `[a-zA-Z0-9_-]`, reserved names: `help`, `version`, `list`

**Profile resolution order**: an explicit `--profile` wins; otherwise the profile recorded in
`active_profile.json` by `profile switch` is used; only when no marker exists does the default profile
apply. `read_active_profile_name()` (module level in `utils/profile.py`) performs that lookup — it is
module level because a caller has to resolve the name _before_ it can construct a `ProfileManager`,
and it is best-effort (any read failure degrades to the default) because it runs on every invocation.

**Rules**:

1. Always obtain `ProfileManager` via `get_profile_manager_from_context(ctx)` in commands
2. Never hardcode profile paths -- use `ProfileManager` methods
3. The default profile name is `"default"` (constant `DEFAULT_PROFILE_NAME`), and it is a **last**
   resort, not the no-flag default. Never fall back to it directly when resolving which profile to
   use — call `read_active_profile_name()`. Never give the global `--profile` option a Click
   `default=`, either: a default makes Click pass that name even when the flag is absent, so the
   callback cannot distinguish "omitted" from "explicitly asked for the default profile", and
   `profile switch` silently becomes a no-op for every command. Guarded by
   `tests/test_active_profile_resolution.py`.
4. A bare `ProfileManager()` / `APIClient(url)` targets the **default** profile. Pass the resolved
   profile (`ProfileManager(read_active_profile_name())`) when no manager is supplied.
5. **A hint names a command Click accepts.** `--profile`, `--verbose` and `--version` are
   root-group options and go **before** the subcommand: `vamscli --profile <name> setup <url>`;
   placed after the subcommand, Click rejects them with "No such option". Token-override guidance names
   `auth set-override -u <user-id> --token-stdin` or
   `auth login --user-id <user-id> --token-override-stdin`; there is no root `--token-override`.
   `tests/test_setup_check.py` scans the CLI, MCP and connector sources for any
   `vamscli --<opt>` that is not a root option.
6. **The setup gate exempts the recovery commands.** `check_setup_required` (`main.py`) reads the
   invoked top-level command off `sys.argv` (skipping root options and the value of `--profile`)
   and lets `setup`, `version` and the `profile` group run without a configured profile — those
   are the commands its own hint sends the user to. Any new command that must work before setup
   is added to `_SETUP_EXEMPT_COMMANDS`, not special-cased in the callback.

### 7. Constants and Endpoints

All API endpoints live in `constants.py` as format strings:

```python
API_DATABASE_ASSETS = "/database/{databaseId}/assets"
API_DOWNLOAD_ASSET = "/database/{databaseId}/assets/{assetId}/download"
API_ASSET_VERSION_BY_ID = "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}"
API_ASSET_VERSION_ARCHIVE = "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/archive"
API_ASSET_VERSION_UNARCHIVE = "/database/{databaseId}/assets/{assetId}/assetversions/{assetVersionId}/unarchive"
```

**Rules**:

1. New endpoints go in `constants.py` (an add-on's in `addon_constants.py`; in a fork: `custom_constants.py`), never hardcoded in commands or api_client
2. Upload/download limits are constants, not magic numbers
3. Feature switch names are constants (e.g., `FEATURE_GOVCLOUD = "GOVCLOUD"`; in a fork, `FEATURE_CUSTOM_*` in `custom_constants.py`)
4. Retry config defaults are constants, overridable via env vars
5. **Every `API_*` path constant must name a route the API actually registers.** `constants.py` is
   the authority a new consumer trusts, so a path the backend never declared is a trap that fails
   only at runtime against a live deployment — API Gateway rejects an unmatched path before any
   handler runs, and neither import nor build catches it. `tests/test_constants_contract.py`
   cross-checks every constant against the `ApiRoute` declarations in
   `backend/backend/common/apiRoutes.py` (and `common/addonApiRoutes.py` and `custom/customApiRoutes.py`
   for the lane constants). Two such constants shipped in this release: one formatted
   by a live `APIClient` method, and one imported but never formatted, which read like working code.
   A constant used as a path **prefix** (concatenated at the call site rather than formatted) needs
   an entry in `_PREFIX_ONLY_CONSTANTS` naming why; prefer a format-string constant matching a
   registered route, since the exemption list is the one place this check can be widened.

6. **Every route constant is a `str.format` template filled through `route_path()`.** The comment
   routes (`API_COMMENTS_ASSET`, `API_COMMENTS_ASSET_COMMENT`) carry `{databaseId}`, `{assetId}` and
   `{commentId}` as separate segments, so no constant needs a hand-built path. A value that would
   change a route's target (a dimension such as the asset version a comment is about) is a query
   parameter or a body field, never a segment joined into another one.

### 8. Authentication Flow

Authentication is managed in `auth/`:

-   `base.py`: `BaseAuthenticator` abstract class
-   `cognito.py`: `CognitoAuthenticator` with SRP and USER_PASSWORD_AUTH flows

Login flow:

1. `CognitoAuthenticator.authenticate()` (handles MFA, new password challenges)
2. Save auth profile via `ProfileManager`
3. `APIClient.call_login_profile`: `GET /auth/loginProfile/{userId}` validates the sign-in; when the stored profile has no email, the web application's `POST` follows with no body (the Cognito ID token, else the GET's credential; never for a `vams_` API key), so the API records the email from the token's claims. The CLI never sends an email of its own
4. Call `/secure-config` for feature switches
5. Store feature switches in profile config

Password changes (Cognito only):

-   `authenticate()` accepts `new_password` and `interactive`. A `NEW_PASSWORD_REQUIRED` challenge is answered with `new_password` when provided; otherwise it prompts (interactive) or raises `AuthenticationError` (non-interactive, e.g. `--json-output`).
-   `vamscli auth login --new-password` completes a forced password change; the command passes `interactive=not json_output`.
-   `CognitoAuthenticator.change_password(access_token, previous_password, proposed_password)` wraps the Cognito `ChangePassword` API. `vamscli auth change-password` signs in with the current password (`interactive=False`) and then changes it, also satisfying a forced change in one step.
-   `CognitoAuthenticator.forgot_password(username)` and `confirm_forgot_password(username, code, new_password)` wrap the Cognito `ForgotPassword` / `ConfirmForgotPassword` APIs (self-service reset, no current password needed). `vamscli auth forgot-password` is a single two-phase command: with no `--code` it requests an emailed code; with `--code` + `--new-password` it confirms. Interactive mode prompts through both phases; `--json-output` requests-only or confirms when both are supplied.
-   These flows call the `cognito-idp` client directly (boto3), not a VAMS API route, so they have no `constants.py` endpoint entry.
-   **The `cognito-idp` client is built with `signature_version=UNSIGNED` and must stay that way.** Every operation these flows reach — `initiate_auth`, `respond_to_auth_challenge`, `forgot_password`, `confirm_forgot_password`, `change_password` — is an unauthenticated Cognito user-pool API that takes no SigV4 signature, and botocore skips credential resolution entirely for an unsigned client. A signed client walks the AWS credential chain inside `create_client`, so a configured-but-failing provider (an expired SSO session, a `credential_process` helper that now returns non-zero) aborts `vamscli auth login` with a raw `CredentialRetrievalError` before any Cognito call — the CLI's front door, blocked by an AWS configuration it does not use. A machine with no AWS configuration at all resolves to `None` and proceeds, which is why CI never sees it. Pinned by `tests/test_auth_cognito_unsigned.py`.
-   A test building a `CognitoAuthenticator` must patch `vamscli.auth.cognito.boto3.client` **around** the constructor, not assign over `.client` afterwards: the client is built in `__init__`, so a later assignment leaves a real one already constructed and makes the test depend on ambient AWS configuration. `tests/test_auth_password.py::_make_authenticator` is the reference shape, and `tests/conftest.py::isolate_aws_credentials` sets dummy credentials suite-wide as a second line of defence.

Override tokens (external auth):

-   Set via `vamscli auth set-override --token <jwt>`
-   Pre-flight expiry check before each API request
-   No auto-refresh -- fails immediately on 401

### 9. The CLI Sets Its Own Output Encoding — Never Rely on the Ambient Locale

VamsCLI uses Unicode characters (e.g., `✓`, `✗`, `●`) in CLI output for status indicators — several
hundred occurrences across 33 modules. Python selects stdout's encoding from the locale whenever stdout
is **not** a console, which on a default Windows install is the ANSI code page (`cp1252`). None of those
characters exist in `cp1252`, so every redirect and every pipe raised `UnicodeEncodeError`:
`vamscli profile list > profiles.txt` wrote one line naming a charmap error and no profile data.

`main._use_utf8_output()` therefore reconfigures `sys.stdout` and `sys.stderr` to UTF-8 with
`errors="replace"` at the entry point, before Click parses anything.

**Rules**:

1. Unicode characters in CLI output are intentional and must not be replaced with ASCII. The encoding
   is set once at the entry point; do not work around a rendering problem by editing glyphs out of a
   command, because the next added glyph reintroduces the failure across all 33 modules.
2. **Never make output correctness depend on `PYTHONIOENCODING`.** It is no longer required, and the
   user-facing docs no longer ask for it — `docs/cli/installation.md`, `getting-started.md`,
   `troubleshooting/general.md`, `troubleshooting/database-tags.md` and `tools/VamsCLI/README.md` all
   describe the CLI as setting its own encoding.
3. `errors="replace"` is deliberate: a stream that genuinely cannot represent a character substitutes it
   rather than turning a working command into a failed one. A legacy console drawing a box instead of a
   check mark is a font limitation, not an error.
4. A stream lacking `reconfigure` (a `StringIO` under `CliRunner`, for instance) must be left alone —
   reconfiguring unconditionally would raise `AttributeError` at entry and fail every command.
5. **Do not put `PYTHONIOENCODING=utf-8` in a test fixture.** That is what hid this defect for a whole
   release: `tests/test_json_output_purity.py` set it so the glyphs would encode under its own
   subprocesses, which fixed the symptom for the suite and left it in production. A test covering output
   encoding must force a legacy code page instead — see `tests/test_output_encoding.py`, which sets
   `PYTHONIOENCODING=cp1252`, clears `PYTHONUTF8`, and carries a positive control asserting a
   non-`cp1252` character actually reaches stdout so the case cannot pass vacuously.
6. `CliRunner` cannot see this class of defect at all: it replaces `sys.stdout` with an in-memory buffer
   that has no code page. Encoding behaviour must be tested by spawning `python -m vamscli.main`
   (Testing rule 9 covers the config-home requirement that comes with a subprocess).

### 10. Never Log a Whole Request or Response Payload Unredacted

The CLI writes to a rotating log file (`get_config_dir()/logs/vamscli.log`, up to 6 files) at DEBUG level,
regardless of whether `--verbose` is set. Anything written there **outlives the command** and, on a shared
host or build agent, is readable by other local users. Several API payloads carry live credentials:

| Payload                                       | Credential                                                         |
| --------------------------------------------- | ------------------------------------------------------------------ |
| `auth login` response                         | Amazon Cognito access, refresh, and id tokens                      |
| `auth login` / `auth change-password` request | The plaintext password                                             |
| `api-key create` response                     | The one-time plaintext `vams_…` API key                            |
| Any download response                         | Presigned Amazon S3 URLs (a bearer credential in the query string) |

**Every log call that receives a whole request or response payload MUST route it through the redactor in
`utils/logging.py`:**

```python
from .logging import redact_to_text   # returns a redacted string
# or
from .logging import redact_sensitive # returns a redacted copy of the object

logger.debug(f"Response body: {redact_to_text(response_data)}")
```

The five existing sinks are already wired: `output_result` (`utils/json_output.py`), `log_api_request`
and `log_api_response` (`utils/logging.py`), and the command-result lines in `@requires_setup_and_auth`
(`utils/decorators.py`) and `@handle_global_exceptions()` (`utils/global_exceptions.py`). **Adding a sixth
sink means adding the redactor call** — there is no automatic interception, because the payload reaches the
logger as an already-formatted string. `tests/test_log_redaction_sink_inventory.py` scans the package for a
log call that interpolates an unredacted payload, so a sixth sink added without the redactor fails there
rather than at an audit. Redaction runs before truncation, so the length cut cannot reveal anything.

**How the redactor decides:**

-   **By key name** — a key whose normalized form (separators stripped, lowercased) contains `password`,
    `passwd`, `secret`, `token`, `credential`, `apikey`, `authorization`, `signature`, `privatekey`,
    `cookie`, or `connectionurl` is replaced. Applied recursively through dicts and sequences.
-   **By descriptive suffix (an exception)** — a key that also _ends_ in `id`, `name`, `arn`, `type`,
    `count`, `expiry`, `expiration`, `enabled`, or `status` is treated as naming a credential rather than
    carrying one, so `apiKeyId`, `tokenType`, and `credentialsSecretArn` survive. `apiKeyHash` and
    `passwordHash` deliberately do **not** survive.
-   **By value shape** — `vams_…` keys, JWTs, `Bearer …`, and presigned-URL `X-Amz-Signature` /
    `X-Amz-Security-Token` parameters are scrubbed even when the key name gives no hint, which covers a
    payload that was already rendered to a string.

**Two properties that must not be broken** (both pinned by `tests/test_log_redaction.py`):

1. **Redaction applies to the log file and the `--verbose` echo — never to command output or
   `--json-output`.** A newly created API key is displayed exactly once and cannot be retrieved again, so
   leaking redaction into the output path would make `api-key create` useless. `redact_sensitive` returns a
   **copy** and never mutates its input.
2. **Non-secret keys must survive.** This CLI logs S3 object keys constantly (`s3Key`, `objectKey`,
   `keyName`, `bucketExistingKey`). Over-redaction destroys the diagnostic value the log exists for, which
   is why the key-fragment list spells out credential names instead of matching a bare `key`.

**The `--verbose` echo masks credentials and shows everything else.** Every line `utils/logging.py`
writes to the console goes through `_echo`, which applies `mask_console_text`: credential shapes
(`vams_…` keys, JWTs, `Bearer …`) become `***REDACTED***`, and so do the values of `X-Amz-Signature` and
`X-Amz-Security-Token` in a query string (plain or percent-encoded), a header or a mapping entry, with the
parameter names kept. Request and response bodies first pass through `_console_view`, the log file's
key-name redaction, so a credential-named field (`password`, `apiKey`, `idToken`, `connectionUrl`, …)
keeps its name and shows a masked value. The verbose and `--debug` tracebacks of
`@handle_global_exceptions()` pass through `mask_console_text` too. A new console write in
`utils/logging.py` calls `_echo`, not `click.echo`; pinned by
`tests/test_log_redaction.py::TestVerboseEchoMasksPresignedUrlSecrets` (which also scans the module for a
write that bypasses it) and `tests/test_verbose_echo_credentials.py`.

**One predicate, every per-key filter.** `redact_mapping_for_log()` wraps `_is_sensitive_key` and is
what `log_command_start`, `log_api_request`'s header filter, `log_config_info`,
`log_config_diagnostic`, and `log_auth_diagnostic` all use. A new per-key log filter must call it
rather than keep its own list: each of those sites previously matched with
`key.lower() in ['password', 'token', 'secret', 'key']`, which missed every parameter name the CLI
actually declares — `new_password`, `old_password`, `token_override`, `access_token` — while the
redaction visibly fired for `password` on the same line. Pinned by
`tests/test_log_redaction.py::TestPerKeyLogFiltersShareOnePredicate`, which asserts both directions
(the secrets are masked, and `starting_token` / `tokenType` / `apiKeyId` survive).

### 11. Every Credential Option Needs a Non-Argv Alternative

The OS process table publishes every argument of a running process — `/proc/<pid>/cmdline` and `ps -ef`
on Linux, Task Manager's command-line column on Windows — to any other local account, including one with
no VAMS entitlement. A command that accepts a password, token, or API key as an **option value only**
therefore has no safe non-interactive form, and the CLI's two external connectors are non-interactive by
construction.

`auth login` pairs each credential option with a stdin flag: `-p/--password` with `--password-stdin`, and
`--token-override` with `--token-override-stdin`. Follow that shape for any new credential input:

-   Read the secret with `read_secret_from_stdin()` (`commands/auth.py`). It reads `sys.stdin.buffer` and
    decodes UTF-8, because the writer is usually another process and a text-mode read would use the
    console code page, which differs on the two ends. Only CR and LF are stripped, so a credential
    ending in a space survives.
-   Reject the stdin flag combined with its option form, and reject an empty payload — an empty pipe
    otherwise authenticates with an empty secret or saves an override token that 401s on every call.
-   **Keep the option form working.** Existing scripts and integrations depend on it. Say in its `help`
    text that it is discouraged and why, and document the stdin form as the recommended one in
    `documentation/docusaurus-site/docs/cli/commands/setup-and-auth.md`.

Pinned by `tests/test_auth_secret_not_in_argv.py` (CLI side) and
`tools/ExternalIntegrations/isaacsim_vams_integration/tests/test_vams_cli_service_secrets.py` (connector
side). The two suites together are what catches a flag rename: the connector does not import this
package.

### 12. Never Call a Builtin a Command Shadows — Use `builtin_list`

Click commands are bound to module-scope names, so a command named `list` produces a module attribute
`list` that is a `click.Command`, **shadowing the builtin for the whole module**. A `Command` is
callable — `Command.__call__` runs `main()` — so `list(x)` does not build a list; it executes that CLI
command as a nested program, parsing `x` as its argv:

```python
# In commands/assets.py, which defines `def list(...)` as `assets list`:
list([])                 # runs `assets list` with no args -> prints the asset listing, SystemExit(0)
list({'dup.txt'})        # runs `assets list dup.txt`      -> "unexpected extra argument", SystemExit(2)
```

Both failures are hard to attribute. The empty-iterable case is the worse one: the command prints an
unrelated asset listing in place of its own output **and exits 0**, so it reads as a successful run of
something else entirely. Neither raises `TypeError`, so nothing points at the call site.

**Any module defining a command named after a builtin must import that builtin under an alias and use
it:**

```python
from builtins import list as builtin_list  # Avoid namespace collision with the 'list' command

unique = builtin_list(set(conflicts))
```

`commands/metadata.py` established the idiom; `commands/assets.py` follows it. The names at risk are
the command names this CLI actually uses — `list`, `get`, `set`, `delete`, `update`, `create` — of which
`list`, `get` and `set` are builtins. Prefer a comprehension or `[*a, *b]` where one will do, since
neither names the builtin at all.

There is no linter for this: the module-scope rebinding is legitimate Python and the call type-checks.
Treat a command whose output includes another command's output as this bug until proven otherwise.

---

## Testing

### Framework and Configuration

-   **Framework**: pytest with Click's `CliRunner`
-   **Test files**: `tests/test_*.py`, one per command group or behavior area; the `industry engineering` (BOM, PLM) command tests are under `tests/industry/engineering/`, and the add-on command and client tests under `tests/addon/`
-   **Shared fixtures**: `tests/conftest.py`

### Key Fixtures (conftest.py)

| Fixture                    | Scope    | Purpose                                        |
| -------------------------- | -------- | ---------------------------------------------- |
| `isolate_logging_globals`  | autouse  | Restores `_verbose_mode` / `_logger` per test  |
| `isolate_aws_credentials`  | autouse  | Dummy AWS credentials; clears `AWS_PROFILE`    |
| `redirect_log_dir`         | autouse  | Points `get_log_dir` at a temp directory       |
| `redirect_profile_dir`     | autouse  | Points `get_config_dir` at a temp directory    |
| `CoroutineClosingMock`     | class    | `asyncio.run` mock that closes the coroutine   |
| `mock_logging`             | autouse  | Prevents file system operations during tests   |
| `cli_runner`               | function | Pre-configured `CliRunner` instance            |
| `mock_profile_manager`     | function | ProfileManager mock with `has_config()=True`   |
| `mock_api_client`          | function | APIClient mock with `check_api_availability()` |
| `no_setup_profile_manager` | function | ProfileManager mock with `has_config()=False`  |
| `generic_command_mocks`    | function | Factory for comprehensive command mocks        |
| `no_setup_command_mocks`   | function | Factory for no-setup scenario mocks            |
| `interactive_stdin`        | function | Treats stdin as a terminal (prompt tests)      |

### The generic_command_mocks Pattern

This is the standard pattern for testing commands. It patches 5 injection points:

```python
def test_my_command(self, cli_runner, generic_command_mocks):
    with generic_command_mocks('database') as mocks:
        # Configure API response
        mocks['api_client'].list_databases.return_value = {
            'Items': [{'databaseId': 'db1', 'description': 'Test DB'}]
        }

        # Invoke command
        result = cli_runner.invoke(cli, ['database', 'list'])

        # Assert
        assert result.exit_code == 0
        assert 'db1' in result.output
```

The `generic_command_mocks(command_module)` context manager patches:

1. `vamscli.main.ProfileManager` (main entry)
2. `vamscli.utils.decorators.get_profile_manager_from_context` (decorator layer)
3. `vamscli.commands.{command_module}.get_profile_manager_from_context` (command layer)
4. `vamscli.utils.decorators.APIClient` (decorator layer)
5. `vamscli.commands.{command_module}.APIClient` (command layer)

**Rules**:

1. Always use `generic_command_mocks` for command tests -- do not manually patch these 5 points
2. The `command_module` parameter must match the filename in `commands/` (e.g., `'database'`, `'assets'`, `'tag_type'`); an add-on module is named with its package (`'addon.edh'`)
3. For nested modules like `roleUserConstraints`, use the actual module name: `'roleUserConstraints'`
4. Use `no_setup_command_mocks` for testing setup-required error paths
5. To disable the autouse `mock_logging`, mark the test: `@pytest.mark.no_mock_logging`
6. Never leave `vamscli.utils.logging._verbose_mode` or `._logger` mutated. `main.py` binds `initialize_logging` at import, so `mock_logging`'s patch does not intercept the CLI group's call — every `cli_runner.invoke` writes those globals for real. In verbose mode each `log_*` call also writes to stderr, `CliRunner` merges stderr into `result.output`, and any later `json.loads(result.output)` fails on text wrapped around its JSON. The autouse `isolate_logging_globals` fixture restores both; `tests/test_logging_isolation.py` guards it in ordered pairs.
7. Patch a command's `asyncio.run` with `new_callable=CoroutineClosingMock` (from `tests/conftest.py`). Commands call `asyncio.run(some_coro())`; Python evaluates the argument first, so the coroutine object is always built and a plain `MagicMock` then discards it un-awaited. The "coroutine ... was never awaited" `RuntimeWarning` surfaces whenever that object is later garbage collected, attributed to an unrelated test. `CoroutineClosingMock` closes the coroutine and otherwise behaves as a normal `MagicMock`, so `return_value`, `side_effect`, and call assertions are unaffected. Do not use `AsyncMock` here — it returns a coroutine instead of the canned value and leaks two coroutines instead of one.
8. `_is_verbose_mode()` reads only the `_verbose_mode` module global, which `initialize_logging()` sets from Click's parsed `--verbose` (registered in `main.py`). Keep it that way. While it also matched the literal `--verbose` anywhere in `sys.argv`, the suite's result depended on how pytest was invoked: pytest's own flag turned on stderr logging session-wide and broke ~113 tests that parse `result.output` as JSON, and no fixture could prevent it because the helper is consulted per call rather than per test — `tests/conftest.py` had to strip the argument out of `sys.argv` at import, which is a process global no test owns. The same sniff fired on an option **value**, so `vamscli search assets -q "--verbose"` turned on full request/response logging. Both are pinned by `tests/test_logging_isolation.py::test_verbosity_does_not_depend_on_process_argv` and `tests/test_logging.py::TestVerboseMode`.

9. **A test that runs the CLI as a SUBPROCESS must supply its own config home.** `CliRunner` bypasses `main()`, so behavior that lives there (the `standalone_mode=False` call and its `UsageError`/`ClickException` → JSON handling) can only be tested by spawning `python -m vamscli.main`. That subprocess has no pytest loaded, so `check_setup_required`'s `if 'pytest' in sys.modules` escape hatch does **not** apply and the setup gate is live: on a developer machine with a real profile the gate passes and the test reaches the behavior it meant to exercise, while on a clean checkout or in CI it fires first and every case sees a `SetupRequired` payload (no `error_type` key, no `Usage:` text). Point `HOME`, `USERPROFILE` and `APPDATA` at a `tmp_path` holding one `profiles/default/config.json` — see the `cli_env` fixture in `tests/test_json_output_purity.py`, which also keeps the suite independent of whatever profiles the developer happens to have. Include a control asserting `"Setup Required" not in output`, so a fixture that stops satisfying the gate fails loudly instead of silently testing the wrong error.

    Corollary for reproducing a CI failure locally: blanking `HOME` to simulate a clean runner also hides `~/.aws`, so any test using botocore fails with `ProfileNotFound` for whatever `AWS_PROFILE` your shell exports, and on Windows the temp `APPDATA` has no `vamscli/logs` directory so the rotating file handler raises `FileNotFoundError`. Both are artifacts of the simulation, not defects — preserve `.aws`, `env -u AWS_PROFILE`, and pre-create the log directory, or you will chase 18 phantom failures.

### Test Class Pattern

```python
class TestDatabaseList:
    """Tests for database list command."""

    def test_list_databases_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_databases.return_value = {
                'Items': [{'databaseId': 'db1'}]
            }
            result = cli_runner.invoke(cli, ['database', 'list'])
            assert result.exit_code == 0

    def test_list_databases_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_databases.return_value = {
                'Items': [{'databaseId': 'db1'}]
            }
            result = cli_runner.invoke(cli, ['database', 'list', '--json-output'])
            assert result.exit_code == 0
            data = json.loads(result.output)
            assert 'Items' in data

    def test_list_databases_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('database') as mocks:
            mocks['api_client'].list_databases.side_effect = DatabaseNotFoundError("Not found")
            result = cli_runner.invoke(cli, ['database', 'list'])
            assert result.exit_code != 0

    def test_list_databases_no_setup(self, cli_runner, no_setup_command_mocks):
        with no_setup_command_mocks('database') as mocks:
            result = cli_runner.invoke(cli, ['database', 'list'])
            assert result.exit_code != 0
            assert 'Setup Required' in result.output or 'setup' in result.output.lower()
```

### Running Tests

```bash
# Run all VamsCLI tests
cd tools/VamsCLI
python -m pytest tests/ -v

# Run a specific test file
python -m pytest tests/test_database_commands.py -v

# Run a specific test class or method
python -m pytest tests/test_database_commands.py::TestDatabaseList -v
python -m pytest tests/test_database_commands.py::TestDatabaseList::test_list_databases_success -v

# Run with coverage
python -m pytest tests/ --cov=vamscli --cov-report=term-missing

# List every test that pins one past change rather than a durable rule (root CLAUDE.md Rule 13)
python -m pytest -m temporary --collect-only
```

### Mark a Temporary Test with `@pytest.mark.temporary`

A test written to prove one specific change landed — a deleted branch, a removed helper, a reworded
message — carries `@pytest.mark.temporary` (registered in `pyproject.toml`) plus a line saying what it
pins. This suite runs `--strict-markers`, so the marker must stay registered or every test using it
fails.

The marker exists because a temporary test and a durable guardrail cannot be told apart by reading them
later: both scan source, both assert an absence, both explain themselves. Do **not** mark a test whose
forbidden construct is still writable — `test_api_error_body.py::test_every_error_path_in_the_client_uses_the_helper`
and the `test_log_redaction.py` guards must keep holding — nor a control whose subject is deliberately
a string that does not exist. Full criterion: root `CLAUDE.md` Rule 13.

---

## Development Workflow

### Adding a New Command

Follow this checklist:

1. **Define API endpoint constant** in `constants.py`:

    ```python
    API_MY_RESOURCE = "/my-resource"
    API_MY_RESOURCE_BY_ID = "/my-resource/{resourceId}"
    ```

2. **Add exception classes** in `utils/exceptions.py`:

    ```python
    # Under BusinessLogicError section
    class MyResourceError(BusinessLogicError):
        """Base class for my-resource errors."""
        pass

    class MyResourceNotFoundError(MyResourceError):
        """Raised when resource is not found."""
        pass

    class MyResourceAlreadyExistsError(MyResourceError):
        """Raised when resource already exists."""
        pass

    class InvalidMyResourceDataError(MyResourceError):
        """Raised when resource data is invalid."""
        pass
    ```

3. **Add API methods** in `utils/api_client.py`:

    ```python
    def list_my_resources(self, **params):
        """List my resources."""
        response = self._make_request('GET', API_MY_RESOURCE, params=params)
        return self._handle_response(response)

    def get_my_resource(self, resource_id):
        """Get a specific resource."""
        endpoint = route_path(API_MY_RESOURCE_BY_ID, resourceId=resource_id)
        response = self._make_request('GET', endpoint)
        return self._handle_response(response)
    ```

4. **Create command file** at `commands/my_resource.py` following the command pattern above

5. **Register command** in `main.py`:

    ```python
    from .commands.my_resource import my_resource
    # ...
    cli.add_command(my_resource)
    ```

6. **Write tests** in `tests/test_my_resource.py` following the test class pattern above

7. **Update user-facing documentation**. The official Docusaurus site (`documentation/docusaurus-site/docs/cli/`) is the **single source of truth** for CLI documentation. The legacy in-repo docs under `tools/VamsCLI/docs/` are deprecated — do not add or update content there.

    - Update the Docusaurus CLI reference page at `documentation/docusaurus-site/docs/cli/commands/` for the relevant command group
    - Update the matching troubleshooting page at `documentation/docusaurus-site/docs/cli/troubleshooting/` if behavior or error scenarios changed (CLI troubleshooting lives under the CLI section, not the top-level `troubleshooting/`)
    - Update `documentation/docusaurus-site/docs/cli/command-reference.md` index if a new command group was added
    - Update `documentation/docusaurus-site/sidebars.ts` if a new CLI command or troubleshooting page was added
    - Update `tools/VamsCLI/README.md` only for basic install/quick-start changes (it points to the official site for everything else)
    - Update `documentation/VAMS_API.yaml` with new/modified API endpoints and schemas
    - Update `documentation/docusaurus-site/docs/concepts/permissions-model.md` with new API route permissions
    - Run `cd documentation/docusaurus-site && npm run build` to verify links and MDX

    **Documentation style**: Follow Docusaurus format with `:::note`/`:::warning` admonitions, escape `\{curly braces\}` outside code blocks, use `bash` language tags on code blocks. See `documentation/CLAUDE.md` for full style guide.

8. **Update CHANGELOG.md** with the new command under the appropriate version section

9. **Propagate to the VAMS MCP server** (`tools/VamsMCP/`). The MCP server imports this package's `APIClient` and `ProfileManager` directly, so it is downstream of every change here. A renamed method, a new required parameter, or a changed response shape breaks its tools silently — the failure only appears at agent runtime.

    - Check whether `tools/VamsMCP/vams_mcp/server.py` calls the `APIClient` method you changed, and update the call site
    - Add an `@mcp.tool(title="...", annotations=<CONST>)` + `@tool_result` function for a new method agents should be able to use, in the correct gate section (read at top, writes under `if CONFIG.enable_writes:`, destructive under `if CONFIG.enable_destructive:`), with that tier's annotation constant and an agent-facing description within the budget (`tools/VamsMCP/CLAUDE.md` Rules 11-14)
    - Confirm the pagination `items_key` still matches the endpoint's list field. Read the handler's response model rather than checking against a list of names: the names in use today are `Items`, `items`, `versions`, `metadata`, and the compliance fields `evaluations`, `entries`, `quarantinedAssets`, `schemas`, `cascades`, and the query result fields `rows`, `files`. `VamsClient.paginate()` also unwraps the legacy `message` envelope
    - Verify the new `def` is unique and correctly positioned. The tools are module-level functions, so a duplicate name silently shadows the earlier one and a `def` placed after the `if __name__` entrypoint or outside its gate block never executes — the tool goes missing with no import error. `tests/test_server_tools.py` asserts the source layout for this
    - Add the tool to the `tools/VamsMCP/README.md` tool list (and the `autoApprove` sample if it is a safe read)
    - Place the tool in a tool set in `tools/VamsMCP/vams_mcp/toolsets.py` (`tools/VamsMCP/CLAUDE.md` Rule 17): `tests/test_toolsets.py` fails on a tool in no set and on a set past 100 tools
    - Record every new public `APIClient` method in `tools/VamsMCP/tests/api_coverage.py`, with the tool that calls it, an exclusion with its reason, or as not yet exposed (`tools/VamsMCP/CLAUDE.md` Rule 15); the MCP suite fails on a method with no entry
    - Run `cd tools/VamsMCP && pytest` in that server's own virtual environment — tests mock the client, so no live deployment is needed, but the `mcp` SDK needs Pydantic v2 and installing it into a shared environment breaks the Pydantic-v1 backend suite
    - Review `tools/VamsAgentSkill/SKILL.md` only if a **structural** rule changed (entity creation/deletion ordering, identifier semantics, permission scoping, or a new mutating command category); the skill self-discovers commands via `vamscli --help`, so ordinary additions need no edit

    See root `CLAUDE.md` Pattern 7 for the full propagation chain. If MCP work reveals a missing or wrong `APIClient` method, fix it here rather than hand-rolling raw requests in the MCP server.

10. **Validate the external tool integrations.** Whenever a command name, subcommand, option/flag, or `--json-output` response shape changes, the external connectors at `tools/ExternalIntegrations/` must be checked in the same change. Unlike the MCP server, they do not import `APIClient` — they build CLI argument strings and parse JSON keys, so **nothing catches drift at build or import time**. A renamed flag fails at connector runtime with a non-zero CLI exit; a renamed or removed JSON key silently produces a blank field, which is worse.

    - `isaacsim_vams_integration/vams/connector/isaacsim/vams_cli_service.py` -- Python subprocess wrapper. Check the argument lists passed to `subprocess.run` and each `@dataclass` field's `item.get("jsonKey", ...)` mapping.
    - `arcgispro-connector-for-vams/Services/VamsCliService.cs` -- C# subprocess wrapper. Check the interpolated argument strings plus the `[JsonPropertyName("jsonKey")]` attributes in `Models/VamsModels.cs`.

    Failure modes to watch for:

    - **Map each key to the command that actually returns it.** `file list` items and the `file info` response are different shapes: a listing item carries `dateCreatedCurrentVersion` and no `contentType`/`lastModified`, while `file info` carries `contentType`/`lastModified` and no `dateCreatedCurrentVersion`. A key mapped onto the wrong command is permanently empty with no error.
    - **ArcGIS computed properties need `[JsonIgnore]`** when their name matches a mapped JSON field (for example `Key` alongside `[JsonPropertyName("key")]`). Deserialization uses `PropertyNameCaseInsensitive`, so the collision throws `InvalidOperationException` while building type metadata and fails the whole response.
    - **Every invocation names the configured profile, and `--profile` is PREPENDED.** An omitted `--profile` resolves to whatever `profile switch` last recorded (Rule 6), so a connector that skips the flag follows another deployment. It is a group-level option, so a flag appended after the subcommand is rejected with Click's "no such option" — an argv-membership assertion passes and the command still fails at runtime. Both connectors prepend it centrally, in `_execute_command` and `ExecuteCommandAsync`; add it there, not per call site. `profile info <name>` also takes the profile as a **positional**, which must track the configured name too.
    - **Credentials go to the CLI's stdin, never onto argv** (Rule 11). The connectors pipe the password and the override token to `--password-stdin` / `--token-override-stdin`.

    To validate the command surface, walk `cli.commands[group].commands[cmd].params` for every group/subcommand/flag the connectors pass, then spot-check a live `--json-output` response for the keys each connector parses.

11. **Update every document the change touches, in the same change.** Step 7 covers the CLI pages; a CLI change also reaches the MCP pages, the API reference, the user guides, the steering of both families and the changelog files. Check each: `documentation/docusaurus-site/docs/cli/` (`command-reference.md`, the command's page under `commands/`, the troubleshooting page), `documentation/docusaurus-site/docs/mcp/` (and the add-on MCP page) when a tool is added, renamed or removed, so that every registered MCP tool is named on the docs site and not only in `tools/VamsMCP/README.md`, the API reference under `documentation/docusaurus-site/docs/api/` and `documentation/VAMS_API.yaml`, the user-guide pages that describe the operation, `tools/VamsCLI/CLAUDE.md` and `.kiro/steering/CLI_DEVELOPMENT_WORKFLOW.md`, and `CHANGELOG.md` with `documentation/docusaurus-site/docs/additional/revisions.md`. Do not type command, group or tool counts into prose unless a repo script derives them. Root `CLAUDE.md` Pattern 7 rule 8 is the canonical statement.

### Adding Commands in a Fork

An add-on is optional, upstream-maintained code enabled by configuration: it either integrates VAMS with an external solution deployed and run separately (Garnet Framework, Physna), supplying the VAMS-side components, or is a stand-alone non-core component that VAMS deploys in full when enabled (the licensed VNTANA and VEERUM viewers). Custom is fork code, which upstream ships empty. Upstream functionality goes in the add-on lane when it integrates an external solution, depends on an AWS service outside the tier-1 set, or implements a use-case lens for an industry; viewers and pipelines keep their own lanes, and a fork uses the custom lane. The tier-1 services, the exemptions and the toggle rule: root `CLAUDE.md` "Core, add-on and custom". Definition and current add-ons: `documentation/docusaurus-site/docs/developer/addons-overview.md`.

A fork adds commands without editing `main.py`, `constants.py` or `utils/api_client.py`; each splices in a fork-owned file that upstream ships empty and never edits:

| What                     | Fork-owned file                                                                                   | Spliced in by                                                                                                                 |
| ------------------------ | ------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------- |
| Endpoint paths, switches | `vamscli/custom_constants.py` (`API_*`, `FEATURE_CUSTOM_*`)                                       | read by the fork's client methods and commands (Rule 7)                                                                       |
| API client methods       | `vamscli/utils/custom_api_client.py` (`CustomAPIClientMixin`)                                     | `APIClient` inherits it, so the methods get retries and typed errors and the MCP server reaches them as `CLIENT.api.<method>` |
| Command groups           | `vamscli/commands/custom/<group>.py`, listed in `commands/custom/__init__.py` (`CUSTOM_COMMANDS`) | `main.py` registers every entry on the root `cli` group                                                                       |

-   Command files follow the same patterns as core ones (`roleUserConstraints.py`: decorators, `--json-output`, typed errors).
-   `custom_constants.py` imports nothing from `vamscli`, and `custom_api_client.py` must not import from `vamscli.commands` (which imports `APIClient`): either would create an import cycle. Build a path with `route_path` from `utils/request_paths.py`; importing it from `api_client` is a cycle too, because `api_client` imports the mixin at its top.
-   `tests/test_constants_contract.py` checks every custom `API_*` path against the backend route lists (including `backend/backend/custom/customApiRoutes.py`) and every `FEATURE_*` in `custom_constants.py` against `infra/common/customAppFeatures.ts`.
-   A custom command never replaces a core one: `main.py` registers `CUSTOM_COMMANDS` after every core command and raises at import on a name that is already registered (`tests/test_custom_commands.py`).
-   A `CustomAPIClientMixin` method with the name of an `APIClient` method is never called, because `APIClient` comes first in the MRO; `tests/test_custom_api_client.py` fails on such a name.
-   Command names prefixed `custom-` are recommended, not enforced. Pattern 7 still applies: a custom command an agent should reach gets an MCP tool in `tools/VamsMCP/vams_mcp/custom_tools.py`.

### Add-on Commands

An add-on's commands use an add-on lane that mirrors the fork lane above. Upstream edits these files when it ships an add-on with commands; a fork does not:

| What                                      | Add-on file                                                                                                                                    | Spliced in by                                                                                                                             |
| ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| Endpoint paths, switches, shared messages | `vamscli/addon_constants.py` (`API_*`, `FEATURE_*`, the messages the commands and MCP tools share)                                             | `constants.py` re-exports every name                                                                                                      |
| API client methods                        | one mixin per add-on in `vamscli/utils/addon/<addon>_api_client.py`, aggregated by `vamscli/utils/addon_api_client.py` (`AddonAPIClientMixin`) | `class APIClient(AddonAPIClientMixin, CustomAPIClientMixin)`: a name resolves to the core method, then an add-on's, then a fork's         |
| Exceptions                                | `vamscli/utils/addon/<addon>_exceptions.py`, `BusinessLogicError` subclasses                                                                   | imported by the add-on's commands and client mixin                                                                                        |
| Command groups                            | `vamscli/commands/addon/<group>.py`, listed in `commands/addon/__init__.py` (`ADDON_COMMANDS`)                                                 | `main.py` registers them after every core command and before `CUSTOM_COMMANDS`, and raises at import on a name that is already registered |

-   `commands/addon/__init__.py` imports each module whole (`from . import edh`), so `vamscli.commands.addon.edh` names the module that `generic_command_mocks('addon.edh')` patches rather than its command group.
-   A client mixin imports from `..exceptions` and `...addon_constants`, never from `vamscli.commands`; a helper that needs a function of `api_client.py` imports it inside the function, since `api_client.py` imports the mixin.
-   An add-on's top-level group is a `vamscli.utils.addon_group.AddonGroup` (`@click.group(cls=AddonGroup, feature_switch=FEATURE_<ADDON>)`): `vamscli --help` lists it only when the feature-switch snapshot of the invocation's profile (`--profile`, read off argv because Click handles `--help` first, else the active profile) carries the switch, a local read with no request. The group stays registered, so `vamscli <group> ...` runs and each command refuses with `@requires_feature`. A command of an optional add-on feature checks the add-on's switch first (`requires_edh_feature` in `edh.py`), so with the whole add-on off it names the add-on (`tests/addon/test_edh_help_listing.py`).
-   Guards: `tests/test_addon_commands.py` (registration; a core name refused; a custom command named like an add-on command refused), `tests/test_addon_api_client.py` (MRO order; no add-on method shadowed by a core one or shared with another add-on mixin or `CustomAPIClientMixin`), `tests/test_constants_contract.py` (add-on paths against `backend/backend/common/addonApiRoutes.py`, switches against `infra/common/addonAppFeatures.ts`), and `tests/test_api_client_global_error_guards.py`, which parses every class in `APIClient.__mro__`.

#### EDH Workstations

-   `edh` (`commands/addon/edh.py`) has the `workstation`, `catalog`, `admin` (`images`, `ami-recipe`, `instances`, `capacity`, `health`, `settings`, `capacity-reservation`) and `container` sub-groups. Every command stacks `@requires_feature(FEATURE_EDH_WORKSTATIONS, ...)` after `@requires_setup_and_auth` (`container` uses `FEATURE_EDH_CONTAINERS`, `admin ami-recipe` uses `FEATURE_EDH_AMI_RECIPES`); the switch is a login-time snapshot. The three refusal sentences (`EDH_*_DISABLED_MESSAGE` in `addon_constants.py`) are the ones the MCP server's EDH pre-flight reports.
-   `EdhAPIClientMixin` (`utils/addon/edh_api_client.py`): every method passes `raise_http_errors=True`, because with the default `_make_request` converts a 404/400/5xx into a generic `APIError` before the method's own handler runs. `_edh_error` maps a 403 the methods read themselves to `PermissionDeniedError("Access forbidden. " + message)` and a 401 to `AuthenticationError`, and `_edh_session_id` checks a workstation id (one path segment, the service's `id_pattern`) before any request, as `_edh_capacity_reservation_id` checks a capacity reservation id (`cr-` and 17 hex digits). A 409 whose body carries `"code": "RESERVATION_FULL"` raises `EdhReservationFullError` (a launch's; a start answers 202 and the worker records a full reservation on the row). A launch's 403 coded `RESERVATION_NOT_PERMITTED` (the role may see the reservation but not launch into it) raises `EdhReservationNotPermittedError`, a `PermissionDeniedError` and an `EdhError` both: `_make_request` reads a handler's 403 itself and raises `PermissionDeniedError.for_code(code)` (the subclass whose `forbidden_code` is the body's `code`, read by `_api_error_code`, else `PermissionDeniedError`) with `.code` set, so the global-error guards (`tests/test_api_client_global_error_guards.py`) still see a bare re-raise; `_edh_error` does the same for a 403 it reads. A 403 without a known code stays `PermissionDeniedError`. The list routes return every row in one `{"Items": [...]}` page, so the commands take no paging options.
-   `utils/addon/edh_exceptions.py` holds the `EdhError` family; the class names are the `error_type` that `--json-output` and the MCP tools report. `EdhOutcomeUnknownError` carries `json_fields` `{"outcomeUnknown": True}`, `EdhStartInProgressError` `{"startInProgress": True}`, `EdhReservationFullError` `{"code": "RESERVATION_FULL"}` and `EdhReservationNotPermittedError` `{"code": "RESERVATION_NOT_PERMITTED"}`, `EdhDisplaySessionEndedError` `{"code": "DISPLAY_SESSION_ENDED"}` (a `409` connect or desktop sign-in of a running desktop whose remote display session has ended; `get` prints the sentence as `Connection:`) and `EdhDesktopErrorError` `{"code": "DESKTOP_ERROR"}` (a `409` connect, desktop sign-in or start of a workstation that has run which EDH reports in error; `get` prints the sentence as `Connection:`) on the class, the fields the API's own error body sets. `EdhStartFailedError` (`{"waitOutcome": "failed"}`), `EdhStartStalledError` (`{"waitOutcome": "stalled"}`, not a subclass of the failed error) and `EdhStartWaitTimeoutError` (`{"waitOutcome": "timedOut"}`) are raised by `start --wait` alone, and an instance adds the record's `state`, `activity`, `lastError` and `startFailure` to its `json_fields`.
-   Start status: a start answers 202 and runs in the background. `state_label` gives the `list` State column (`STARTING`/`STOPPING` from the record's `activity`, `STALLED` for a start the sweep found stalled (`is_start_stalled`: CREATING, no activity, `lastError` `START_STALLED`) or a launch it found stalled (`is_launch_stalled`: the same with `LAUNCH_STALLED`), else `state`), `format_workstation` prints the same `state_label` on its `State:` line (`--json-output` keeps the record's `state`), then `Activity:` and, for a STOPPED record whose start failed or a stalled start or launch, `Start Failure:` with the sentence and the `AWS: <code> in <AZ>` line (none for a stall) from `describe_start_failure`; a launch stall adds a `To delete it: vamscli edh workstation delete <id> --confirm` line, the CLI's way out beneath the sentence the web shares, and prints no `Connection:` line, so a record that also carries `DESKTOP_ERROR` (which the service never writes: EDH's `error` on a stalled launch makes it `ORPHANED`) reads as the launch stall; and `start --wait` polls through `wait_for_start` every `START_WAIT_POLL_SECONDS` (10) for up to `START_WAIT_TIMEOUT_SECONDS` (600), exiting 0 only on ACTIVE with no activity and 1 with `EdhStartStalledError` as soon as it reads a stall; the tests replace the module's `_sleep` and `_monotonic`. No command follows a launch with `--wait`, so a launch stall has no error class. The words match the web's badge and start-failure lines: `tests/addon/test_edh_start_status.py` reads the web's fixture `web/src/addons/edh/workstationStatusCases.json`, as the web test does.
-   Image name: `workstation_image_name` gives the name both clients show (`<recipeDisplayName> v<recipeVersion>` when both are present, else `imageName`, else `imageId`; the web alone falls back to its catalog before the id). `format_workstation_list` prints it in the `Image` column, sized to its longest value, and `newer_image_suffix` appends ` (v<latestRecipeVersion> available)` only for `imageLatest` `False` on ACTIVE, STOPPED or CREATING (`NEWER_IMAGE_STATES`), where the web shows its `Newer image` badge. `format_workstation` prints `Image:` above `Image ID:`, then `Recipe:` (`describe_recipe`: display name and id) and `Recipe version:` (`describe_recipe_version`: `<n> (latest)`, `<n> (latest <m>)`, or `<n>` when the latest is unknown) when the record carries them. `--json-output` passes every field through, and the admin session listing (JSON blocks, no image column) carries them as they come. `tests/addon/test_edh_workstation_image.py` reads the web's fixture `web/src/addons/edh/workstationImageCases.json`, as the web's `WorkstationImageCell.cases.test.tsx` does.
-   Capacity reservations: `describe_capacity` gives the `get` record's `Capacity:` line (`<label> (<id>)`, the id alone once unregistered, `On-demand (reservation full)` for a fallback whose `capacityReservationFallbackReason` is `full` or absent, `On-demand (reservation <label or id> ended)` for reason `ended`). `format_capacity_reservations` prints the web table's columns for `edh catalog capacity-reservations` and `edh admin capacity-reservation list`; its STATE cell appends ` (No EDH subnet in <az>)` (`edh_subnet_note`) for `edhSubnetAvailable` `False`, and the catalog alone (`format_catalog_capacity_reservations`) adds a last `LAUNCH` column (`yes`, `view only` for `launchAllowed` `False`, `-` when absent). `RESERVATION_ENDED` is a start-failure code with its sentence (`RESERVATION_ENDED_START_MESSAGE`). `tests/addon/test_edh_capacity_display.py` reads the web's fixture `web/src/addons/edh/capacityDisplayCases.json`, as the web's `capacityDisplayCases.test.tsx` does.
-   `edh workstation stop` asks before it stops (`click.confirm(..., abort=True)`) unless `--yes` is passed, and refuses `--json-output` without `--yes` with one `Confirmation required` object and exit 1, the `execution abort` / `execution permanent-delete` pattern; the prompt comes before any request. `edh admin instances stop` does not ask. The API refuses a stop of a launch it holds `LAUNCH_STALLED` with a `409` naming Delete, which `_edh_error` raises as `EdhOperationError` with the service's text (`tests/addon/test_edh_client.py` pins that text against the handler's).
-   `edh workstation connect` prints only the DCV host in CLI mode; the `connectionUrl`, which carries a session auth token, is returned only with `--json-output`. `--show-sign-in` adds the desktop sign-in under `signIn` (`username`, `credential`, `password`): a Windows workstation's user name and password, a directory account's user name, or for Linux that Amazon DCV signs the session in and no password is needed. No MCP tool reads it.
-   `tests/addon/test_edh_client.py` holds the client to the backend: the route constants, the copied fields of `ami-recipe duplicate` (`_EDH_AMI_RECIPE_COPIED_FIELDS` against `AmiRecipeRequestModel`) and the 404 messages that tell a missing recipe from a missing build.
-   Option semantics, output and error texts: `documentation/docusaurus-site/docs/developer/addon/edh-workstations/cli-commands.md` and `cli-troubleshooting.md`.

#### Asset Data Catalog

-   `data-catalog` (`commands/addon/data_catalog.py`) has `status`, `schema`, `reprocess` and the `query` sub-group (`start`, `status`, `cancel`, `results`, `resolve`). Every command stacks `@requires_feature(FEATURE_ASSET_DATA_CATALOG_ADDON, DATA_CATALOG_ADDON_DISABLED_MESSAGE)` after `@requires_setup_and_auth`; the switch is a login-time snapshot. `schema` and `query start` take the asset route with `-a` and the database route without it. `query start --wait` polls 1, 2, 4, 8 s, then every 10 s (`_poll_delays`), up to `--timeout` (900 s); a FAILED or CANCELLED query and a timed-out wait exit 1, and a timed-out query is left running.
-   The `job` sub-group (`outputs`, `promote`) stacks a second `@requires_feature(FEATURE_ASSET_DATA_CATALOG_ROS2_JOBS, DATA_CATALOG_ROS2_JOBS_DISABLED_MESSAGE)`: the deployment publishes that switch while a ROS 2 compute sub-switch is on. ROS 2 jobs are job kinds of the core Jobs framework (`DATA_CATALOG_ROS2_JOB_KIND_IDS`, `addon.assetDataCatalog.ros2.*`), so start, list, read and cancel are `vamscli job` (no ROS 2 start, list or cancel command here). `outputs` calls `GET .../assets/{assetId}/jobs/{jobId}/outputs` and exits 1 for a failed or cancelled report. `promote` calls the API once per batch, passing `nextStart` back with the same folder until none is returned. The codes `ROS2_KIND_NOT_ENABLED` and `ROS2_ACTIVE_JOB_LIMIT` map to `DataCatalogRos2KindNotEnabledError` and `DataCatalogRos2ActiveJobLimitError`; `tests/addon/test_data_catalog_drift.py` holds them to `ERROR_CODE_ROS2_*` of `backend/backend/models/addon/assetDataCatalogRos2.py`.
-   `DataCatalogAPIClientMixin` (`utils/addon/data_catalog_api_client.py`) passes `raise_http_errors=True`, builds every path with `route_path`, and maps a non-2xx response by the body's `code` (`_api_error_code`) through `DATA_CATALOG_ERROR_CLASSES`; the add-on's two 429 refusal texts are in `ADDON_BUSINESS_REFUSAL_429_MESSAGES` (`addon_constants.py`), so a query refused for the concurrency limit or the scan budget is sent once and reaches that mapping.
-   The exceptions (`utils/addon/data_catalog_exceptions.py`) carry `json_fields` `{"code"}`, plus `retryAfterSeconds` on the two 429 classes; the class names are the `error_type` that `--json-output` and the MCP tools report.
-   The `--where` shorthand compiles to the query DSL locally, and so do `--bucket` and `--agg` (`build_bucket_query`: an aggregate query, the `--select` columns in `groupBy`, the bucket alias `bucket_start` in `orderBy` and never in `groupBy`; the width bound, the units, the functions, the alias pattern and the `buckets:overLimit` warning are in `addon_constants.py` and compared with the backend by `tests/addon/test_data_catalog_bucket.py`), and no command sends SQL; `--json-output` prints the body unchanged, and no code path converts a result number (`float`, `parse_float`), so large integers keep every digit.
-   Tests: `tests/addon/test_data_catalog.py`, `tests/addon/test_data_catalog_client.py`, `tests/addon/test_data_catalog_help_listing.py` and `tests/addon/test_data_catalog_ros2.py`; option semantics, output and error texts: `documentation/docusaurus-site/docs/developer/addon/asset-data-catalog/cli-commands.md` and `cli-troubleshooting.md`.

### Adding a New Exception Class

1. Choose the correct tier:

    - `GlobalInfrastructureError` for system-wide issues (auth, setup, connectivity)
    - `BusinessLogicError` for domain-specific command failures

2. Add the class in the correct section of `utils/exceptions.py`

3. If `GlobalInfrastructureError`: add a branch in `utils/global_exceptions.py` (`_handle_global_error("<Heading>", str(e), <info>, exc=e)`) ahead of any branch for a class it subclasses; `exc=e` puts its class name in `error_type` and merges its `json_fields`

4. If `BusinessLogicError`: catch and handle in the relevant command file

5. If the API client should raise it: add the mapping in `api_client.py`

---

### Updating Python Dependencies (uv)

`tools/VamsCLI/uv.lock` and `tools/VamsMCP/uv.lock` are development, CI and audit files. The published packages keep their ranged dependencies (`pyproject.toml` `[project] dependencies`, `setup.py` `install_requires`, the hand-written `requirements*.txt`) and their setuptools build, so installing either with pip never needs uv and is not pinned to the lock. Do not narrow a range or raise a lower bound to move a locked version; that changes what every user installs.

-   Run the uv version `[tool.uv] required-version` names: `uvx --from uv==0.13.8 uv ...`. The `vamscli-test` and `vamsmcp-test` CI jobs install from the lock (`uv sync --frozen --extra dev`), and the `python-dependency-audit` job checks both locks.
-   Move a locked package: `uv lock --upgrade-package <package>` (one flag per package), then re-export `requirements.lock`. VamsMCP's lock resolves VamsCLI's dependencies too, so a package both locks hold (the shared packages are at the same versions today) is moved in both in the same change; no test compares the two locks. A range edit goes into `pyproject.toml`, `setup.py` and `requirements.txt` together (`tests/test_packaging_manifests.py`), then `uv lock`.
-   `requirements.lock` is a hashed export of `uv.lock` (runtime dependencies plus the `build` group, which must equal `[build-system] requires`): `uv export --frozen --no-emit-project --no-dev --no-annotate --group build -o requirements.lock`. The EDH AMI recipes install it with `--require-hashes --only-binary :all:`; the audit regenerates it and fails when it is stale. Never edit it by hand.
-   The hand-written ranged files are listed under `rangedInputs` in `.github/python-lock-exemptions.json`, each with a reason; a new hand-written `requirements*.txt` beside a lock fails the CI test unless it is a uv export. The audit fails an entry that is stale, has no `uv.lock` beside it, names a package the lock does not hold, or is installed or copied by a Dockerfile, AMI recipe, workflow, script or CDK bundling command. Keep the list to the VamsCLI files. The audit also covers every group and extra of the lock, so the `dev` extras of both packages are checked.
-   VamsMCP's lock resolves `vamscli` from `../VamsCLI` (`[tool.uv.sources]`, editable), because vamscli is not on PyPI. VamsMCP lists it in its `cli` dependency group, which uv installs by default (`[tool.uv] default-groups`), not in `[project] dependencies`, so the built `vams-mcp` wheel does not require it; the audit leaves the local package out of the export it audits. Users install both packages from the wheels built from `tools/VamsCLI` and `tools/VamsMCP`, never by name. `tests/test_install_sources.py` reads every tracked text file and fails when one of the forms its docstring lists names `vamscli` or `vams-mcp` by name: install commands (as a line, a list or tuple of strings, the argument list of an in-process `pip.main` call, or an MCP host configuration in JSON, TOML or YAML, in an escaped JSON string or in an install link's `config` value), a pip `--group` install of a group that lists either package (directly or through `include-group`), requirements and conda environment files, PEP 723 inline script metadata, `pyproject.toml`, `setup.py` and `setup.cfg`, and those files shown in a fenced Markdown block. It is a text scan of those shapes and is not exhaustive: other spellings and other files can pass it, and the docstring's "Not checked" list names known gaps only, so new or changed install text still needs a human read. Never install VamsMCP's `cli` group with pip: pip does not read `[tool.uv.sources]`.

## Templates

### New Command File Template

```python
"""<Domain> management commands for VamsCLI."""

import json
import click
from typing import Dict, Any, Optional

from ..constants import API_MY_RESOURCE, API_MY_RESOURCE_BY_ID
from ..utils.decorators import requires_setup_and_auth, get_profile_manager_from_context
from ..utils.api_client import APIClient
from ..utils.json_output import output_status, output_result, output_error
from ..utils.exceptions import (
    MyResourceNotFoundError,
    MyResourceAlreadyExistsError,
    InvalidMyResourceDataError,
)


@click.group()
def my_resource():
    """<Domain> management commands."""
    pass


@my_resource.command()
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def list(ctx: click.Context, json_output: bool):
    """List all resources.

    Examples:
        vamscli my-resource list
        vamscli my-resource list --json-output
    """
    # Setup/auth already validated by decorator
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    output_status("Retrieving resources...", json_output)

    try:
        result = api_client.list_my_resources()
        items = result.get('Items', [])
        output_result(
            result,
            json_output,
            success_message=f"Found {len(items)} resource(s)",
            cli_formatter=lambda r: format_list_output(r),
        )
    except MyResourceNotFoundError as e:
        output_error(e, json_output, error_type="Resource Not Found")
        raise click.ClickException(str(e))


@my_resource.command()
@click.argument('resource_id')
@click.option('--json-output', is_flag=True, help='Output raw JSON response')
@click.pass_context
@requires_setup_and_auth
def get(ctx: click.Context, resource_id: str, json_output: bool):
    """Get a specific resource."""
    profile_manager = get_profile_manager_from_context(ctx)
    config = profile_manager.load_config()
    api_client = APIClient(config['api_gateway_url'], profile_manager)

    output_status(f"Retrieving resource '{resource_id}'...", json_output)

    try:
        result = api_client.get_my_resource(resource_id)
        output_result(result, json_output, success_message="Resource retrieved successfully")
    except MyResourceNotFoundError as e:
        output_error(
            e, json_output,
            error_type="Resource Not Found",
            helpful_message="Use 'vamscli my-resource list' to see available resources.",
        )
        raise click.ClickException(str(e))


def format_list_output(result: Dict[str, Any]) -> str:
    items = result.get('Items', [])
    if not items:
        return "No resources found."
    return '\n'.join(
        f"  {item.get('resourceId', 'N/A')} - {item.get('description', 'N/A')}"
        for item in items
    )
```

### New Test File Template

```python
"""Tests for my_resource commands."""

import json
import pytest
from click.testing import CliRunner

from vamscli.main import cli
from vamscli.utils.exceptions import MyResourceNotFoundError


class TestMyResourceList:
    def test_list_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('my_resource') as mocks:
            mocks['api_client'].list_my_resources.return_value = {
                'Items': [{'resourceId': 'res-1', 'description': 'Test resource'}]
            }
            result = cli_runner.invoke(cli, ['my-resource', 'list'])
            assert result.exit_code == 0
            assert 'res-1' in result.output

    def test_list_json_output(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('my_resource') as mocks:
            mocks['api_client'].list_my_resources.return_value = {'Items': [{'resourceId': 'res-1'}]}
            result = cli_runner.invoke(cli, ['my-resource', 'list', '--json-output'])
            assert result.exit_code == 0
            assert json.loads(result.output)['Items'][0]['resourceId'] == 'res-1'

    def test_list_no_setup(self, cli_runner, no_setup_command_mocks):
        with no_setup_command_mocks('my_resource'):
            result = cli_runner.invoke(cli, ['my-resource', 'list'])
            assert result.exit_code != 0


class TestMyResourceGet:
    def test_get_success(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('my_resource') as mocks:
            mocks['api_client'].get_my_resource.return_value = {'resourceId': 'res-1'}
            result = cli_runner.invoke(cli, ['my-resource', 'get', 'res-1'])
            assert result.exit_code == 0

    def test_get_not_found(self, cli_runner, generic_command_mocks):
        with generic_command_mocks('my_resource') as mocks:
            mocks['api_client'].get_my_resource.side_effect = MyResourceNotFoundError("Not found")
            result = cli_runner.invoke(cli, ['my-resource', 'get', 'bad-id'])
            assert result.exit_code != 0
```

### New Exception Class Template

Add in the correct tier section of `utils/exceptions.py`. Global tier for system-wide conditions; business tier for domain failures.

```python
# Global tier (system-wide)
class MyNewGlobalError(GlobalInfrastructureError):
    """Raised when <global infrastructure condition>."""

# Business tier (domain-specific): base class + specific subclasses
class MyDomainError(BusinessLogicError):
    """Base class for my-domain errors."""

class MyDomainNotFoundError(MyDomainError): ...
class MyDomainAlreadyExistsError(MyDomainError): ...
class InvalidMyDomainDataError(MyDomainError): ...
```

---

## Anti-Patterns

Each item duplicates a Critical Rule; the rule is authoritative. Do NOT:

1. Use `print()` / bare `click.echo()` in commands with `--json-output` — pollutes JSON output. Use `output_status/result/error` (Rule 4).
2. Construct `ProfileManager()` directly in commands — ignores `--profile` **and** the active profile, so the command silently runs against the default profile's deployment. Use `get_profile_manager_from_context(ctx)` (Rule 6).
3. Catch `GlobalInfrastructureError` in commands — must propagate to the global handler (Rule 1).
4. Hardcode API endpoints in commands or `api_client` — define a format-string constant in `constants.py` (Rule 7).
5. Make raw `requests` calls — always route through `APIClient` (Rule 3).
6. Manually patch `ProfileManager`/`APIClient` injection points in tests — use `generic_command_mocks(module)` (Testing section).
7. Use the legacy `@requires_api_access` decorator on new commands — use `@requires_setup_and_auth` (Rule 5).
8. Use magic numbers for size/count limits — import the named constant from `constants.py` (Rule 7, Key Constants).
9. Ship a command that produces output without `--json-output` support — every output-producing command accepts `json_output: bool` (Rule 4).
10. Forget the `output_error(...); raise click.ClickException(str(e))` pair — `output_error` exits in JSON mode; the raise handles CLI mode (Rule 4).
11. Spawn the CLI as a subprocess in a test without giving it its own config home — the setup gate is live there (no pytest in `sys.modules`), so the test passes only on a machine that happens to have a configured profile and fails in CI (Testing rule 9).
12. Call `list()`, `get()` or `set()` in a module that defines a command of that name — the name is a `click.Command`, and calling it runs that command as a nested CLI program instead of the builtin. Use `builtin_list` (Rule 12).

---

## Key Constants Reference

### Upload/Download Limits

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

### Retry Configuration

| Constant                           | Default | Env Var Override               |
| ---------------------------------- | ------- | ------------------------------ |
| `DEFAULT_MAX_RETRY_ATTEMPTS`       | 5       | `VAMS_CLI_MAX_RETRY_ATTEMPTS`  |
| `DEFAULT_INITIAL_RETRY_DELAY`      | 1.0s    | `VAMS_CLI_INITIAL_RETRY_DELAY` |
| `DEFAULT_MAX_RETRY_DELAY`          | 60.0s   | `VAMS_CLI_MAX_RETRY_DELAY`     |
| `DEFAULT_RETRY_BACKOFF_MULTIPLIER` | 2.0     | -                              |
| `DEFAULT_RETRY_JITTER`             | 0.1     | -                              |

### Feature Switches

One constant per published feature switch, lane by lane: `constants.py` declares one per member of
`VAMS_APP_FEATURES` (`infra/common/vamsAppFeatures.ts`), `addon_constants.py` one per member of
`ADDON_APP_FEATURES` (`infra/common/addonAppFeatures.ts`) and `custom_constants.py` one per member of a
fork's `CUSTOM_APP_FEATURES`. `constants.py` re-exports every add-on name, so
`from vamscli.constants import FEATURE_PHYSNA_ADDON` keeps working. Together they are the set a deployment
publishes through `/secure-config`, and each lane must equal its enum in both directions — a missing
constant is a gate no command can name, and an extra one names a gate no deployment publishes.
`tests/test_constants_contract.py` parses the three enums and fails on either drift.

| Constant                                          | Value                             | Meaning                      |
| ------------------------------------------------- | --------------------------------- | ---------------------------- |
| `FEATURE_GOVCLOUD`                                | `"GOVCLOUD"`                      | Restricted partition         |
| `FEATURE_ALLOWUNSAFEEVAL`                         | `"ALLOWUNSAFEEVAL"`               | CSP allows `unsafe-eval`     |
| `FEATURE_LOCATIONSERVICES`                        | `"LOCATIONSERVICES"`              | Location Service enabled     |
| `FEATURE_ALBDEPLOY`                               | `"ALBDEPLOY"`                     | ALB deployment mode          |
| `FEATURE_CLOUDFRONTDEPLOY`                        | `"CLOUDFRONTDEPLOY"`              | CloudFront deployment        |
| `FEATURE_NOOPENSEARCH`                            | `"NOOPENSEARCH"`                  | OpenSearch disabled          |
| `FEATURE_AUTHPROVIDER_COGNITO`                    | `"AUTHPROVIDER_COGNITO"`          | Cognito auth enabled         |
| `FEATURE_AUTHPROVIDER_COGNITO_SAML`               | `"AUTHPROVIDER_COGNITO_SAML"`     | Cognito SAML auth            |
| `FEATURE_AUTHPROVIDER_COGNITO_OIDC`               | `"AUTHPROVIDER_COGNITO_OIDC"`     | Cognito OIDC auth            |
| `FEATURE_AUTHPROVIDER_EXTERNALOAUTHIDP`           | `"AUTHPROVIDER_EXTERNALOAUTHIDP"` | External OAuth IDP           |
| `FEATURE_PHYSNA_ADDON` (`addon_constants.py`)     | `"PHYSNA_ADDON"`                  | Physna add-on features       |
| `FEATURE_DEADLINECLOUD_PIPELINES`                 | `"DEADLINECLOUD_PIPELINES"`       | Deadline Cloud exec type     |
| `FEATURE_ZIPDOWNLOADS`                            | `"ZIPDOWNLOADS"`                  | Download as Zip              |
| `FEATURE_AUDITLOGSEARCH`                          | `"AUDITLOGSEARCH"`                | Audit Log Search             |
| `FEATURE_RUNTIMEBUCKETS`                          | `"RUNTIMEBUCKETS"`                | Run-time bucket registration |
| `FEATURE_EDH_WORKSTATIONS` (`addon_constants.py`) | `"EDH_WORKSTATIONS"`              | EDH Workstations add-on      |
| `FEATURE_EDH_CONTAINERS` (`addon_constants.py`)   | `"EDH_CONTAINERS"`                | EDH container jobs           |
| `FEATURE_EDH_AMI_RECIPES` (`addon_constants.py`)  | `"EDH_AMI_RECIPES"`               | EDH AMI recipe builds        |
| `FEATURE_MIRIS_ADDON` (`addon_constants.py`)      | `"MIRIS_ADDON"`                   | Miris streaming add-on       |
| `FEATURE_MIRIS_UPLOAD` (`addon_constants.py`)     | `"MIRIS_UPLOAD"`                  | Miris upload pipeline        |
| `FEATURE_VECTORSEARCH`                            | `"VECTORSEARCH"`                  | `search nlp` available       |

`VECTOR_SEARCH_DISABLED_MESSAGE` is the sentence `search nlp` raises when the deployment's feature list lacks `VECTORSEARCH` (the route is not deployed). The MCP `search_nlp` tool answers the same sentence, so keep the two in step through the constant.

---

## File Reference

| File                                    | Purpose                                                |
| --------------------------------------- | ------------------------------------------------------ |
| `vamscli/main.py`                       | CLI entry point, command registration, global options  |
| `vamscli/version.py`                    | Version constants (`__version__`, `CLI_VERSION`)       |
| `vamscli/constants.py`                  | All API endpoints, limits, config constants            |
| `vamscli/auth/base.py`                  | BaseAuthenticator abstract class                       |
| `vamscli/auth/cognito.py`               | Cognito SRP + USER_PASSWORD_AUTH implementation        |
| `vamscli/utils/api_client.py`           | APIClient: HTTP, retries, error mapping                |
| `vamscli/utils/profile.py`              | ProfileManager: multi-profile config management        |
| `vamscli/utils/exceptions.py`           | Two-tier exception hierarchy (~140 classes)            |
| `vamscli/utils/global_exceptions.py`    | `@handle_global_exceptions()` decorator                |
| `vamscli/utils/decorators.py`           | `@requires_setup_and_auth`, `@requires_feature`        |
| `vamscli/utils/json_output.py`          | `output_result()`, `output_error()`, `output_status()` |
| `vamscli/utils/system_records.py`       | Recognises the API's system-record refusals exactly    |
| `vamscli/utils/confirmation.py`         | `confirm_destructive_action()` (Command rule 8)        |
| `vamscli/utils/bucket_registrations.py` | Bucket listing paging, text views, `validate --wait`   |
| `vamscli/utils/logging.py`              | Rotating file logger, verbose mode support             |
| `vamscli/utils/retry_config.py`         | Retry config with env var overrides                    |
| `vamscli/utils/features.py`             | Feature switch utilities                               |
| `vamscli/utils/upload_manager.py`       | Multi-part upload orchestration                        |
| `vamscli/utils/download_manager.py`     | Parallel download orchestration                        |
| `vamscli/utils/file_processor.py`       | File validation and processing                         |
| `vamscli/utils/sync_engine.py`          | Sync plan computation (local/remote diff)              |
| `vamscli/utils/vamsignore.py`           | `.vamsignore` gitignore-style pattern matching         |
| `vamscli/utils/glb_combiner.py`         | GLB binary file combination                            |
| `tests/conftest.py`                     | Shared fixtures: mock_logging, generic_command_mocks   |
