---
inclusion: fileMatch
fileMatchPattern:
    [
        "backend/backend/handlers/addon/assetDataCatalog/**",
        "backend/backend/models/addon/assetDataCatalog*",
        "backend/tests/handlers/addon/assetDataCatalog/**",
        "backendPipelines/system/assetDataCatalog/**",
        "infra/lib/nestedStacks/addon/assetDataCatalog/**",
        "infra/config/addon/assetDataCatalog*",
        "infra/test/addon/assetDataCatalog/**",
        "web/src/addons/assetDataCatalog/**",
        "web/e2e/assetDataCatalog*",
        "tools/VamsCLI/vamscli/commands/addon/data-catalog*",
        "tools/VamsCLI/vamscli/utils/addon/data-catalog*",
        "tools/VamsCLI/tests/addon/test_data_catalog*",
        "tools/VamsMCP/vams_mcp/addon_tools/data_catalog*",
        "tools/VamsMCP/tests/addon/test_data_catalog*",
        "documentation/docusaurus-site/docs/developer/asset-data-catalog/**",
        "documentation/docusaurus-site/src/components/ConfigBuilder/addon/assetDataCatalog*",
        "documentation/permissionsTemplates/asset-data-catalog-*",
    ]
---

# Asset Data Catalog Add-on Steering (Kiro)

Steering for the Asset Data Catalog add-on across backend, CDK, web, CLI, MCP and documentation. It is kept in step with the add-on's `CLAUDE.md` files: `backend/backend/handlers/addon/assetDataCatalog/CLAUDE.md`, `infra/lib/nestedStacks/addon/assetDataCatalog/CLAUDE.md` and `web/src/addons/assetDataCatalog/CLAUDE.md`, and the Asset Data Catalog subsections of `tools/VamsCLI/CLAUDE.md` and `tools/VamsMCP/CLAUDE.md`. A change to one is made in the other in the same change (root `CLAUDE.md` Rule 11).

| Component     | Source                                                             | Tests                                            |
| ------------- | ------------------------------------------------------------------ | ------------------------------------------------ |
| Backend       | `backend/backend/handlers/addon/assetDataCatalog/`                 | `backend/tests/handlers/addon/assetDataCatalog/` |
| CDK           | `infra/lib/nestedStacks/addon/assetDataCatalog/`                   | `infra/test/addon/assetDataCatalog/`             |
| Web           | `web/src/addons/assetDataCatalog/`                                 | `web/src/addons/assetDataCatalog/`               |
| CLI           | `tools/VamsCLI/vamscli/commands/addon/`                            | `tools/VamsCLI/tests/addon/`                     |
| MCP           | `tools/VamsMCP/vams_mcp/addon_tools/`                              | `tools/VamsMCP/tests/addon/`                     |
| Documentation | `documentation/docusaurus-site/docs/developer/asset-data-catalog/` | `infra/test/addon/assetDataCatalog/docs/`        |

## Backend

### Layout

This section records the add-on's files in this directory, one line each.

-   `catalogLaunch.py`: pure launch module (message v1 `CatalogLaunchMessageModel`, `build_execute_event`, `classify_execute_response`, the defer and slot-wait schedules, `build_abort_event`, `build_execution_details_event`). It imports only `common.*` modules and creates no logger.
-   `catalogLauncher.py`: the launcher Lambda (`lambda_handler`).
-   `assetDataCatalogService.py` (routes A1, A2, A3, A5), `dataCatalogQueryService.py` (A4, A6 to A9 and the query reaper), `assetDataCatalogFileSync.py`, `assetDataCatalogAssetSync.py` and `assetDataCatalogReconcileSweep.py`: handler shells. Each is `@audited_handler`, declares `logger = safeLogger(service_name="<Name>")` at module level (the logger guard reads it), logs `event_log_summary(event)` at entry and nothing else of the event, reads no table and writes nothing. API shells run Tier 1 first (`request_to_claims`, then `CasbinEnforcer(...).enforceAPI(event)`, the generic 403 for a role without the route; the enforcer audits the denial) and then answer 404; a direct invocation (the scheduled reaper) has no HTTP request and skips the route check. The SQS shells report every record in `batchItemFailures`, and the sweep returns `{"status": "notImplemented"}`. The tasks that implement a handler keep the logger declaration.
-   `dataCatalogKeys.py`: the key derivation of spec 4.5 (`canonical_relative_key`, `object_key`, `is_canonical_relative_key`, `has_empty_segment` with `EMPTY_SEGMENT_REASON`, `db_key`, `asset_key`, `source_key`, `run_key`, `file_record_key`, `claim_record_key`, `single_file_run_id`, `NonCanonicalKeyError`). Pure and standard library only (no AWS import), because the catalog pipeline vendors it byte for byte into `backendPipelines/system/assetDataCatalog/lambda/dataCatalogKeys.py`; the parity test in `tests/handlers/addon/assetDataCatalog/test_data_catalog_keys.py` compares the two files once the copy exists, so an edit here is an edit of both.
-   `models/addon/assetDataCatalog.py`: the catalog schema model (`DataCatalogSchemaModel`, `parse_catalog_schema_bytes`, `check_code_rules`, the rule ids) and the query DSL and request models; the predicates and projections dispatch on `kind` in validators. The catalog schema is also validated by the pipeline's `catalogSchema.py` (jsonschema over `schema/catalog-schema-v1.json`), and one corpus, `tests/handlers/addon/assetDataCatalog/fixtures/catalog_schema_corpus.json`, runs through both. The inference side is `catalogInference.py` (readers and bounds), `catalogResolve.py` (resolution order), `folderExclusivity.py`, `schemaEvolution.py` and the pre-flight `dataCatalogPreflight.py` (standard library only; canonical here, vendored byte-identically into the pipeline and held by the md5 parity test).
-   `dataCatalogGlueTypes.py`: the Hive type parser (`parse_hive_type`, nesting depth at most 4). Pure and standard library only, with a byte-identical copy at `backendPipelines/system/assetDataCatalog/lambda/dataCatalogGlueTypes.py` (and a copy of `dataCatalogKeys.py` beside it), so edit both or neither. `dataCatalogKeys.schema_hash` is the `schemaHash` of spec 5.3.
-   `dataCatalogQueryCompiler.py`: the query compiler. Every caller literal becomes one rendered, quoted and escaped `ExecutionParameters` entry (the S0b probes P-EP2 and P-EP3 showed Athena parses a parameter as an expression, so the compiler never relies on binding), identifiers come only from the Glue allow-list or are generated, scope keys are checked with `fullmatch` against 32 hex characters, and `verify_compiled` (C13) re-reads the text and each parameter with a tokenizer against the tokens, and the parameter kinds and values, derived from the request and the column types alone (`expected_chunk_tokens`, `expected_parameters`). `CompileScope` fails closed: a database scope needs a non-empty tuple of `asset_keys`, and the whole-database scope must be asked for with `all_assets_in_database=True`. **Scope rules for the P6c handler.** `CompileScope` raises `ValueError` for an empty or missing `asset_keys` tuple, so the handler must answer "no assets" (an empty result, not a 500) before it builds a scope. `all_assets_in_database=True` is the whole-database read with no per-asset predicate (`"db_key" = '<key>'` alone): only a handler that has already authorised the caller for the whole database (a FULL classification) may set it, and a handler that lost or failed to build the key list must never fall back to it. **Executor rule.** boto3 rejects an empty `ExecutionParameters` list (S0c), so `start_query_execution_kwargs` omits the argument when the chunk has no parameters, and any other caller must do the same. **Group by** keeps a plain or struct-field column as its quoted expression (`GROUP BY "s"`), also when it is selected, so the grouping keeps the full value (a position would group by the 2,048-character projection and merge long strings) and `ORDER BY "s"` stays a grouping expression. Only a map key is written by select position (`GROUP BY 3, "s", 2`): the position is an integer the compiler counts and never takes from the caller. S0c showed `GROUP BY element_at(m, ?)` fails as a parameter (each `?` is a separate parameter, so the select item and the grouping expression differ). Verified live on Athena engine v3 in S0d: `GROUP BY <position>` on a parameterised map key, bare and wrapped in `substr(.., 1, 2048)`, with `ORDER BY` on the select aliases, and with `LIMIT`. `GROUP BY` a select alias fails in Athena. Not yet probed live (probes GB5-\* in `s0d_group_by_forms.py`, written in round 5): `ORDER BY` a plain string column that is grouped by its expression, a map key selected twice (`GROUP BY 1, 2`, one position per `?`), two long strings that share their first 2,048 characters, and `DECIMAL '0'` against `decimal(38,38)`. A map key selected twice lists every position of that key, because each select item carries its own `?`. The select list keeps one `?` per map key, in text order, and an aggregate query orders a map key through the select alias of its first position, so no second parameter appears. A map key value is grouped by its first 2,048 characters (the projection). A map key that is grouped (or ordered by) but not selected is a 400 (`grouping by a map key needs the same key in the select list`). **Decimal literals** are normalised by the model (leading zeros stripped, `-0` is `0`) and bounded by the column's `decimal(p,s)`: `max(p-s, integer digits) + max(s, fraction digits) <= 38`, the common type Athena compares in (S0c: a 38-digit literal against `decimal(10,2)` failed). The integer `0` counts as one integer digit because Trino types `DECIMAL '0'` as `decimal(1,0)`, so `0` against `decimal(38,38)` is refused (DEC-13); `0.1` fits. The bound is at least the Athena failure case and stricter for fraction digits. That `n = 1.234` on `decimal(10,2)` matches no row follows from the common type; it was not probed. **The decimal bound is deliberately strict**: S0d showed Athena accepts a literal with more fraction digits than the formula allows (`DEC-08`, `DEC-12`: 31 fraction digits on `decimal(10,2)`, 11 on `decimal(38,10)`), and the compiler still refuses it. That keeps the rule one formula and costs only an absurdly precise literal, and is kept. **C13 compares canonical text**: a parameter that is numerically equal but written otherwise (`05`, `2_5`, an unpadded timestamp) fails the self-check.
-   `dataCatalogAuthzScope.py`: query scope and authorization (spec 8.5, 9.4, 9.5, 9.7). Nothing comes from the client: the handler passes the claims its authorizer produced and the ids of the path or the stored query record, and every decision is made with Casbin on each call (`authorize_asset`, `build_database_scope`, `authorize_page`, `recheck_stored_scope`). **Authorization table.** No token is a denial (checked before an enforcer is built, because the real `CasbinEnforcer` cannot be built without one). Asset scope: asset GET on the stored row (the request's ids stand in for a missing row), then live row, not archived, and `dataCatalogued`. Database scope: database GET (`DatabaseAccessManager.get_accessible_database`), then `classify_database_asset_access`: NONE raises `DataCatalogScopeForbidden` (403), FULL keeps every live capability-bearing candidate without `enforce`, PARTIAL (also any unknown class) also needs `enforce(asset, GET)` per candidate, memoised on the fields the caller's asset GET lines read (no memo when the lines or a criterion's `field` cannot be read). Shipped templates scoped with `databaseId equals X` classify PARTIAL (R21), so their database queries enumerate; the opt-in `live_assets_only` classification was not added (it changes `searchAuthzFilter`, core auth, which belongs in its own PR). **Fail closed.** An asset read the retries left unresolved, a failed catalog, asset or quarantine read, an unconfigured quarantine setting, and a candidate denied while `enforcer.policy_unavailable()` is true (asked once, at the first denial of a call) raise `DataCatalogScopeUnavailable` (503). The scope shrinks only with a warning (`truncated:assets`, `excluded:quarantined`). **No scope is not a wide scope.** `ScopeResult.scope` is `None` when no asset is readable, and the handler answers an empty result and compiles nothing; `all_assets_in_database` is built only for a FULL caller whose rows or files query is over the cap or the 5 s budget (aggregates raise `DataCatalogScopeTooLarge`), and a PARTIAL caller over the cap keeps the first `max_assets` kept candidates in GSI order with `truncated:assets`. **No existence leak.** A missing, moved, archived, capability-less or denied asset is dropped alike. The quarantine is applied after `enforce`, so `excluded:quarantined` (and the third element of `filter_page_assets`) only reports an asset the caller may read. **Contract for the P7b query handlers.** (1) A whole-database scope names no key, so its SQL can still read quarantined, just-archived and capability-removed assets, and a key-list scope goes stale the same way: every page of rows (A8) and every file resolution (A9) MUST go through `authorize_page(query_record, rows, claims, ...)` before a byte or value leaves the API, and the handler returns only `PageResult.rows`. It re-runs Tier 2 on the stored scope, takes the caller's CURRENT class, drops rows without the hidden `asset_id` and `database_id` the compiler adds to rows and files queries over a database scope, filters the assets, and strips the hidden fields. (2) A stored `scopeClass` is never trusted: `recheck_stored_scope` returns the current class (`None` when refused) and a stored class can only tighten FULL to PARTIAL. (3) Aggregates cannot be post-filtered, so a database aggregate is refused above the cap. (4) **Environment, table and grants.** A function that builds or filters a scope needs `COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD` set to exactly `"true"` or `"false"` (from `app.compliance.quarantineBlocksDownload`; unset or any other value answers 503 and logs the missing setting, unlike the core download handlers, which read unset as off), and while it is `"true"`: the compliance asset-state table name (`ResourceKeys.COMPLIANCE_ASSET_STATE_STORAGE_TABLE`, as `quarantineGuard` resolves it; the Miris Lambdas carry `COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME` for the same table) and `dynamodb:BatchGetItem` on that table. No `Query` grant and no `ComplianceStateIndex` grant is needed: the quarantine state is read with one `batch_get_items` on the ids of the page or of the candidate batch, so the cost follows the page and never the number of quarantined assets. P7b pins all of this with a jest test that fails when one is missing. (5) The denial audit is one record per denied candidate (batched by `deferred_authorization_audit`), bounded by the cap, the 5 s budget and the 500-item pages. Rows come from `batch_get_items`, which reads eventually consistent, so a removed capability or an archive reaches a database scope within seconds; the single-asset re-check reads consistently. The GSI is read 500 items per page and the clock is checked between pages. Logs carry counts and milliseconds only. Ids are hashed to keys (`asset_key`) and never interpolated; an id with `#` is never kept. There is no switch that skips the quarantine exclusion.
-   `dataCatalogState.py`: the catalog-state table helpers (`catalog_state_key`, the `ASSET` and `TABLE#` record keys, `catalog_state_table_name`, `get_asset_record`, `query_partition_items`, `delete_partition`, the commit lease `acquire_commit_lease` and `release_commit_lease`, `record_pending_whole_asset_run` and `send_whole_asset_run`). Each takes the table from its caller, resolved with `catalog_state_table_name()` (the `ResourceKeys` lookup, never a literal), and each racing write is conditional: a failed condition is an answer (`False`, `"absorbed"`), not an error.

Core files the add-on relies on name no add-on: `common/catalogPaths.py` (the catalog folder's key and the asset-relative path of a key, from the asset row and its registration) is scanned by `infra/test/addon/addonCoreSeparation.test.ts`. `catalog_key` is the one source of a catalog write target: it refuses a single-file or missing location, a key over 1,024 bytes and a relative path with an empty, `.` or `..` segment, a backslash or a control character, and, when the writer passes the asset's `NestedLocations`, a key a nested asset holds. `location_state` names a row's location as `folder`, `singleFile` or `missing` so a caller can count and log the rows it skips (rows read before the location backfill have no stored location).

The canonical-key rule: a file's path is `/` plus the key after the asset's folder location, never re-decoded and never stripped. A path with an empty segment (`//`) is skipped with `emptySegment` and never folded onto another file. Backend code compares with `assetLocations.relative_path_in` and `object_key_for_path`; `dataCatalogKeys` equals them for a folder location and a test pins that over the spec vectors. The module has a vendored copy in the pipeline, so edit both or neither.

### Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

-   **Routes** (`common/addonApiRoutes.py`, "Asset Data Catalog" section): nine `ApiRoute` constants `API_ADDON_DATA_CATALOG_*`, category `"addons"`, `addon_feature=ADDON_FEATURE_ASSET_DATA_CATALOG`, grouped in `ADDON_ASSET_DATA_CATALOG_ROUTES` and appended last to `ADDON_ROUTES`.
-   **Asset capability** (`common/addonAssetCapabilities.py`): the one entry `dataCatalogued` (`requiredFeature` `ASSET_DATA_CATALOG_ADDON`, eligibility same-Region and versioned bucket only, `derivedRootOnly` false, governing route A3 `POST .../reprocess`, `allowedOnNewDatabases` true), `DATA_CATALOG_INDEXABLE_CAPABILITY_ID`, and the location check `data_catalog_location_refusal` registered in `ADDON_ASSET_CAPABILITY_LOCATION_CHECKS`. The check is pure and the file imports only `typing`. The S0a Athena Location sandbox (2026-12-11) lifted the hidden-segment refusal (`HIDDEN_ROOT_SEGMENTS_SUPPORTED` is `True`; only names below a table Location are hidden) and found no unreadable character (`UNSUPPORTED_LOCATION_CHARACTERS` stays empty); Locations are passed to Athena raw, never percent-encoded. Database defaults apply to every create that names no list, a bucket-sync auto-create included (spec R-CE-04; see `planning/feature-2530-dc-p5a-capability-state/handoffs/f1-ruling.md`): with an empty default list those assets get none, and a database whose default list holds `dataCatalogued` opts them in. `HIDDEN_ROOT_SEGMENTS_SUPPORTED` and `UNSUPPORTED_LOCATION_CHARACTERS` follow the S0a record. The TypeScript twin is `infra/common/addonAssetCapabilities.ts`, and `infra/test/common/assetCapabilitiesMirror.test.ts` holds the two equal.
-   **Subscriber mappings (exit criterion).** `SUBSCRIBER_MAPPINGS_ENABLED` ships `false`, so the two subscriber queues (default 4-day retention) buffer every file and asset event unread. The slice that enables the mappings ships the handlers in the same change, and the handlers treat old events as normal by re-reading current state; enabling the mappings against the shell handlers sends every record to the dead-letter queues.
-   **Audit exemptions** (`common/addonAuditActions.py`, `ADDON_AUDIT_EXEMPT`): the ten route-methods are exempt as handler shells; the task that implements each handler moves its entry into `ADDON_AUDIT_ROUTE_ACTIONS`.
-   **Route decisions** (`backend/tests/handlers/addon/assetDataCatalog/addonRouteGrants.py`): the add-on's `ROUTE_GRANTS`, read by `test_permission_templates_addon_routes.py`.
-   **Scoped route listing checks** (`common/addonScopedListingChecks.py`, merged into `SCOPED_TIER_TWO_CHECKS` by `common/auth/scopedListingChecks.py`): one entry per route-method with a `{databaseId}` segment (A1, A2, A3, A4, A5, A6), as `(object type, action)` pairs on the scoped database or asset. A5 and A6 list the database GET only: a database query classifies each asset by its own asset GET on the call. `test_scoped_listing_checks_data_catalog.py` pins the table while the handlers are shells; the tasks that implement a handler replace it with cases that drive the handler.
-   **Permission template decisions** (`documentation/permissionsTemplates/asset-data-catalog-readonly.json` with 3 constraints and `asset-data-catalog-user.json` with 4): each ends with the core `bucket` read as a verbatim copy of the last constraint of `edh-user.json` (every role template carries it and `migrationBucketReadConstraints.test.ts` compares the whole constraint, so a reworded copy fails). Both carry `/auth/loginProfile` on GET and POST. A read-only POST read gets one anchored `equals` criterion with `[^/]+` per path parameter, never a prefix (it would grant the reprocess route) or a suffix (the POST constraint is global, so `ends_with /queries` matches `/auth/constraints/{constraintId}`); a data catalog POST route without its own criterion is a write. The decisions are in `addonRouteGrants.py`; the guardrail test is `test_permission_templates_data_catalog_post_routes.py`. `/generate-permissions` reads this entry.

### Catalog launcher

This section records the queue-fed function that starts the catalog system workflow as a marked `SYSTEM_USER` call under `System-AssetDataCatalog` (`catalogLaunch.py`, `catalogLauncher.py`).

`catalogLauncher.py` is this add-on's system-pipeline launcher (the holder the core "Trust boundary" line of `backend/CLAUDE.md` points to). One SQS message launches one catalog run as a marked `SYSTEM_USER` cross-call of `executeWorkflowV2` under the trigger value `System-AssetDataCatalog` (`ASSET_DATA_CATALOG_SYSTEM_TRIGGER`, defined in `catalogLaunch.py`, never passed through the environment). The execution group is `ana-` plus 16 hex characters of the run id's SHA-1.

-   **Message v1.** `schemaVersion 1`, `databaseId`, `assetId` (the API's asset id rule, `validate_asset_id`: up to 255 characters, spaces, dots, commas and apostrophes allowed; `databaseId` follows the database id pattern), `relativeFileKey` (leading `/`; `/` is the whole asset; at most 1,024 bytes), `versionId`, `runId`, `chunk`, `deferCount`, `slotWaits` (strict integers, no coercion), `reason` (one of `LAUNCH_REASONS`). The model rejects unknown keys. Any other body goes to the DLQ with the message attribute `reason=invalidMessage` and is never invoked. The message has no workflow, pipeline, template, conflict or trigger field: those ids, the conflict policy per span (`/` is `wholeAsset`, anything else `fileVersion`), the required asset capabilities and the slot count come only from the `LAUNCHER_*` environment.
-   **Answers.** `classify_execute_response` reads the execute answer: 200 `launched`; a 400 with the lock conflict code or one of the lock texts `conflict` (drop, or defer by 30 s doubling for at most 5 defers, then the DLQ with `deferLimit`); a 400 that executeWorkflow gives only before a run starts (a text of `PRE_START_REFUSAL_MESSAGES`, or an envelope `{"message": {"executionValidationErrors": [...]}}` / `templateResolutionErrors`; pinned to `executeWorkflow.py` by `test_catalog_launch_answers.py`) or a 409 `BUCKET_NOT_CONNECTED_MESSAGE` `rejected` (dropped; the reconcile sweep catalogs the asset after a reconnect); a 429 `SYSTEM_SLOTS_BUSY_MESSAGE` `wait` (sent again with 30 s doubling to 900 s and the original deleted, at most 2,000 times, then a batch item failure); everything else (a throttle, a 5xx, a 403 or 404, any other 4xx text, a `FunctionError`) `retry`, a batch item failure that SQS redelivers and then dead-letters.
-   **Capability predicate.** With `LAUNCHER_REQUIRED_ASSET_CAPABILITIES` set, one strongly consistent asset `GetItem` per message; a missing row (an archived asset lives under `{databaseId}#deleted`) or a missing capability is dropped.
-   **Client.** `invoke_config` delivers one attempt with a 900 s read timeout (the Invoke is not idempotent; listed in `DELIBERATE_DEPARTURES`). The launcher reads no queue depth, so its role needs no `sqs:GetQueueAttributes`.
-   **Audit.** Each record is the system action `assetDataCatalogLaunch` (entity type `execution`, `ADDON_AUDIT_SYSTEM_ACTIONS`) with `details.result` one of `launched`, `deferred`, `waited`, `dropped`, `rejected`, `deadLettered`, `retried`; the last two are `outcome failed`. Logs carry ids and counts only.
-   **Abort and details events.** `build_abort_event` and `build_execution_details_event` build the `SYSTEM_USER` events the add-on sends to the execution service function (route set `service`) and the execution details function (route set `details`); the abort event never carries `groupId`. `test_execution_service_contracts.py` passes them to the real `executionService.lambda_handler` under each `EXECUTION_SERVICE_ROUTES` set.

### Backend tests

This section records where the add-on's tests live and the invariant each pins.

`test_data_catalog_keys.py` pins every key function with golden values over the spec vectors and against `assetLocations`; `test_data_catalog_state.py` runs the state helpers on a moto table with the deployed key schema and stages each write race at the conditional write. `backend/tests/common/test_addon_asset_capability_data_catalog.py` pins the capability entry and its location check.

`dataCatalogDslStrategies.py` (`backend/tests/handlers/addon/assetDataCatalog/`) holds the compiler's strategies, fixture tables and golden cases; the C13 tests (`test_dataCatalogQueryCompiler_selfcheck.py`) and the property tests P1 to P9 (`test_dataCatalogQueryCompiler_properties.py`) are durable. `test_dataCatalogQueryCompiler_regressions.py` holds the P6b review's hostile corpus and renderer mutations: a renderer that returns the wrong kind or value for a literal must fail the self-check, and every renderer failure is a clean 400.

`test_dataCatalogAuthzScope.py` runs the scope module on moto tables (asset rows, catalog state with its GSI, compliance state) with a fake enforcer that counts `enforce` calls and answers `policy_unavailable()`, and builds the keys against the real `CompileScope` and compiler (1, 5,000, 5,001, 12,000, 25,000 and 25,001 keys). `test_dataCatalogAuthzScope_real_casbin.py` runs the same module against the real `CasbinEnforcer` (policies from the search authorization harness): memoised verdicts equal direct `enforce` over seeded fuzz runs, a stored FULL class does not outlive a narrowed or unreadable policy, and `authorize_page` filters whole-database pages. Mutation-checked guards: removing the quarantine drop, the unresolved-key check, the `policy_unavailable` ask, the live-key database check, the current-class rule or the quarantine-setting check fails a test.

The add-on (`handlers/addon/assetDataCatalog`, `models/addon/assetDataCatalog.py`) is a feature-gated family. Its row in `backend/tests/common/test_indexer_families_import_boundary.py` fails an import between it and core indexing or a search family, in either direction, and `backend/tests/handlers/addon/assetDataCatalog/test_import_boundary.py` checks that its modules and the shared envelope walker (`common/indexing/envelopeWalker.py`) import no search family.

## CDK

### Layout

This section records the add-on's files in this directory, one line each.

-   `assetDataCatalogBuilder-nestedStack.ts`: `AssetDataCatalogBuilderNestedStack` and its props. It builds the data plane: the Glue database `AssetDataCatalogGlueDatabase`, the `file_index` table `AssetDataCatalogFileIndexTable`, the partition index construct, the results bucket `AssetDataCatalogQueryResultsBucket`, the Athena workgroup `AssetDataCatalogWorkGroup` and the vended log groups. Public members: `glueDatabaseName`, `workGroupName`, `fileIndexTable`, `resultsBucket`, `kmsKey?` (the shared key imported by ARN with `kms.Key.fromKeyArn`, only with `app.useKmsCmkEncryption.enabled`), `stateMachineLogGroup` and `fargateExtractLogGroup?`.
-   `assetDataCatalogNames.ts`: `assetDataCatalogNameHash(config)` (12 characters, from `coreStackName`, `account` and `"assetDataCatalog"`; frozen once deployed), the Glue database and workgroup name functions, `ASSET_DATA_CATALOG_FILE_INDEX_TABLE`, `ASSET_DATA_CATALOG_FILE_INDEX_PARTITION_INDEX` and the two vended log group names.
-   `fileIndexColumns.ts`: `FILE_INDEX_COLUMNS` and `FILE_INDEX_PARTITION_KEYS` (`db_key`, `asset_key`).
-   `customResources/fileIndexPartitionIndex.ts`: `FileIndexPartitionIndexConstruct`, the `glue:CreatePartitionIndex` call, built with `vamsAwsCustomResource()` (no `policy`, no `role`), idempotent (`AlreadyExistsException` ignored) and with no delete step.
-   `lambdaBuilder/catalogLauncherFunctions.ts`: `CatalogLauncherEnvironment` (the eleven variables `catalogLauncher.py` reads), `dataCatalogRecursiveLoop(config)` (`RecursiveLoop.ALLOW` in `aws` and `aws-eusc`, no property in `aws-us-gov`; only a function that re-sends to its own queue takes it) and `buildCatalogLauncherFunction`.
-   `constructs/catalogLauncher-construct.ts`: `CatalogLauncherConstruct` with props `config`, `storageResources`, `lambdaCommonBaseLayer`, `vpc?`, `subnets?`, `executeWorkflowV2FunctionName`, `workflowDatabaseId`, `workflowId`, `pipelineId`, `templateId`, `maxConcurrency`, `conflictPolicy` and `requiredAssetCapabilities`; children `CatalogLaunchDLQ`, `CatalogLaunchQueue` (auto-named, KMS or SQS-managed, TLS only, 960 s visibility, 3 receives, 14-day DLQ retention), the function and the event source mapping (batch size 1, partial batch reporting, `maxConcurrency`; the restricted-partition branch is the L1 `CatalogLaunchSqsEventSource` with the `Tags` deletion override). `maxConcurrency` is an integer from 2 to 1000 or synth throws; it sets both the mapping cap and `LAUNCHER_SLOT_COUNT`. Grants: consume, send and DLQ send; one `lambda:InvokeFunction` on `IAMArn(executeWorkflowV2FunctionName).lambda`; asset table read only with a required capability. The DLQ's `AwsSolutions-SQS3` suppression names it a dead-letter queue; the IAM suppressions come from the builder's two helpers. Pinned by `infra/test/addon/assetDataCatalog/catalogLauncherConstruct.test.ts`.
-   `lambdaBuilder/assetDataCatalogFunctions.ts`: `AssetDataCatalogFunctionProps`, the five builders (`buildAssetDataCatalogServiceFunction`, `buildDataCatalogQueryServiceFunction`, `buildAssetDataCatalogFileSyncFunction`, `buildAssetDataCatalogAssetSyncFunction`, `buildAssetDataCatalogReconcileSweepFunction`) and `dataCatalogConfigEnvironment(config)` (one `DATA_CATALOG_{UPPER_SNAKE(path)}` entry per configuration key except `enabled`, 13 entries). Each builder runs the five helpers (`kmsKeyLambdaPermissionAddToResourcePolicy`, `setupSecurityAndLoggingEnvironmentAndPermissions`, `globalLambdaEnvironmentsAndPermissions`, `suppressCdkNagLambda`, `suppressCdkNagErrorsByGrantReadWrite`). Only the sweep takes `dataCatalogRecursiveLoop(config)`; the services run for 29 seconds and the other three for 900.

### CDK add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

-   **Configuration** (`infra/config/addon/assetDataCatalogConfig.ts`, joined into `getConfig()` through `addonConfig.ts`; the ConfigBuilder counterpart is `ConfigBuilder/addon/assetDataCatalog.ts`).
-   **Feature switch** (`ASSET_DATA_CATALOG_ADDON` in `common/addonAppFeatures.ts`, mirrored by `ADDON_FEATURE_ASSET_DATA_CATALOG`, `addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON` and `FEATURE_ASSET_DATA_CATALOG_ADDON`). `AddonBuilderNestedStack` pushes it together with the stack it advertises, inside the `enabled` branch only.
-   **Asset capability** (`common/addonAssetCapabilities.ts`): the one entry `dataCatalogued` in `ADDON_ASSET_CAPABILITIES` (`requiredFeature` `ASSET_DATA_CATALOG_ADDON`, the system workflow id from `addonSystemPipelines.ts`, `derivedRootOnly` false, `allowedOnNewDatabases` true) and its resolver in `ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS` (and the same test as `isAvailable`): `config.app.addons.useAssetDataCatalog.enabled === true`. It decides `VAMS_AVAILABLE_ASSET_CAPABILITIES` on the five Lambdas that add or list capabilities, so the capability is offered exactly while the switch is published. The Python twin is `common/addonAssetCapabilities.py`.
-   **Resource-name keys** (`addon/s3Buckets/assetDataCatalogQueryResults` in `common/addonResourceParamKeys.ts`, mirrored by `AddonResourceKeys.ASSET_DATA_CATALOG_QUERY_RESULTS_BUCKET`). The stack publishes the results bucket name with `publishAddonResourceName`; the root stack packs it into a resource-name chunk of its own after the core and EDH chunks. The two tables the add-on uses stay in the core storage stack (OD-3 (a)).
-   **VPC interface endpoints** (`addonInterfaceEndpoints()` in `addon/addonVpcEndpoints.ts`): `AthenaEndpoint` and `GlueEndpoint` while the add-on is on and `app.useGlobalVpc.useForAllLambdas` is on; `BatchEndpoint`, `ECRAPIEndpoint` and `ECRDockerEndpoint` while `catalog.useFargateExtractor` is on. The Batch and ECR ids are the core ids, so the VPC builder reuses an endpoint a pipeline block or another add-on created. Pinned by `assetDataCatalogVpcEndpoints.test.ts`.
-   **VPC private subnets**: none; the add-on's compute stays in the isolated subnets.
-   **Core-test hook** (`infra/test/addon/support/addonTestHooks.ts`): `enableRouteContributingAddons()` turns the add-on on, so the route parity test and the path-tree quota test (`apiStackCeilings.test.ts`) see every `/addon/data-catalog/*` route. The documented path-tree figures in `infra/CLAUDE.md` and `BACKEND_CDK_DEVELOPMENT_WORKFLOW.md` count the add-on's nine paths because the commercial default ships it on.
-   **Read-only role routes** (`addonDefaultRoutes.ts`): `20_${roleIdClean}_api_paths` (GET `starts_with /addon/data-catalog/`) in `addonReadOnlyApiRouteCriteria`, and `18_`, `19_` and `20_${roleIdClean}_api_paths_post` (`equals` on the asset query, database query and query resolve routes, with `[^/]+` per path parameter) in `addonReadOnlyApiPostRouteCriteria`, each only while the add-on is on. The ids follow Miris's (`19_` GET, `17_` POST). Pinned by `assetDataCatalogReadOnlyRoutes.test.ts`. The commercial template ships the add-on on, so `AUTH_DEFAULTS_SEED_TIMESTAMP` and the pinned hashes in `authDefaultsSeedDeterministic.test.ts` moved with these rows.

### Configuration

This section records the `app.addons.useAssetDataCatalog` block, its module `infra/config/addon/assetDataCatalogConfig.ts` and its rules.

-   `app.addons.useAssetDataCatalog`: `enabled`, `launcher.maxConcurrency`, `catalog.distributedMapMaxConcurrency`, `catalog.maxLambdaExtractFileSizeMb`, `catalog.useFargateExtractor`, `catalog.reconcileSweepIntervalHours`, and under `query` `bytesScannedCutoffPerQuery`, `maxConcurrentQueries`, `maxConcurrentQueriesPerUser`, `maxQueryRuntimeSeconds`, `resultReuseMaxAgeMinutes`, `resultsRetentionDays`, `maxAssetsPerDatabaseQuery` and `maxBytesScannedPerUserPerHour`. Interface, defaults and validation live in `infra/config/addon/assetDataCatalogConfig.ts`; `applyAssetDataCatalogDefaults()` backfills each absent object and key.
-   **On by default (owner decision 2026-12-08).** `enabled` is `true` in `config.template.commercial.json` and `config.json` and `false` in the GovCloud and EU Sovereign templates. When the block or the key is absent the code default is `true`, unless `app.govCloud.enabled` is `true` or the resolved partition is not `aws`. An operator may set `true` in a restricted partition (synth-verified only; the export-control warning stays). Precedent: `app.auditLogging.search.enabled`. The ConfigBuilder presets follow the templates through `applyAddonRestrictedPartitionDefaults()` (`ConfigBuilder/addon/index.ts`, called by `defaults.ts`).
-   **No VPC in the default configuration.** Only `catalog.useFargateExtractor` (default `false`) requires one, reported by `assetDataCatalogVpcRequiringFeatures()` as `addons.useAssetDataCatalog.catalog.useFargateExtractor`, and `getConfig()` throws without `app.useGlobalVpc.enabled`. If a later change adds a default VPC requirement, the commercial default flips to off (`assetDataCatalogConfig.test.ts`, "the default commercial configuration needs no VPC").
-   `applyAssetDataCatalogDerived()` in the ConfigBuilder module returns its input: `getConfig()` normalizes nothing in the block.
-   A user-visible change to a key updates `docs/deployment/configuration-reference.md` (the add-on's section, an allowed place in `infra/test/addon/assetDataCatalog/docs/placement.ts`) and both changelog files.

### Stack invariants

This section records the rules the add-on stack keeps, each with the test that pins it.

-   The add-on takes ApiBuilder2 function names, never function objects: `executeWorkflowV2FunctionName`, `executionAbortFunctionName` (the execution service function) and `executionDetailsFunctionName`, composed into ARNs with `IAMArn(name).lambda`, and the vamsSchema import name `importGlobalPipelineWorkflowV2FunctionName`. Cross-calls use `lambdaCrossCall` with `SYSTEM_USER`.
-   Grants (`grantAssetDataCatalogFunctions`, called once by the stack): the five functions' section 3.5 rows, the Glue grants through `grantAssetDataCatalogGlue` (scoped to the add-on's database; the table wildcard has its own IAM5 entry with `DATA_CATALOG_GLUE_TABLE_APPLIES_TO`), the exact DynamoDB statements of asset sync and the sweep (`ASSET_SYNC_DYNAMO_CALLS`, `RECONCILE_SWEEP_DYNAMO_CALLS`, no `index/*`), and the sweep's self-invoke as a standalone attached policy. No KMS grant is added here: every function already holds the core shared-key statement (`kmsKeyLambdaPermissionAddToResourcePolicy`), which includes Encrypt, GenerateDataKey\* and CreateGrant. Pinned by `assetDataCatalogIam.test.ts`, which compares `Allow` statements only and logs the inline size of every add-on role (a role may overflow into at most two CDK overflow policies).
-   cdk-nag: `assetDataCatalogNag.test.ts` and its no-account form `assetDataCatalogNagNoAccount.test.ts` (an `appliesTo` regex accepts a literal account, the `<AWS::AccountId>` token or, in an `IAMArn` ARN, no account). Pre-created roles: `assetDataCatalogPrecreatedRoles.test.ts`. Resource cycles over the add-on off, key on and VPC cells: `assetDataCatalogTemplateCycles.test.ts`. Partition pins: `t1PartitionAssetDataCatalog.test.ts`.
-   The add-on block in `AddonBuilderNestedStack` sets `invokesVamsSchemaImportFunction` (the one flag for any ApiBuilder2 function invoked by name), so AddonBuilder deploys after ApiBuilder2 only while the add-on is on.
-   `AddonBuilderNestedStack` builds the stack and pushes the switch only when `enabled`, sets `invokesVamsSchemaImportFunction` and publishes nothing otherwise. Pinned by `assetDataCatalogStackResources.test.ts` ("the feature switch is published when the add-on is on", "the add-on off emits no data catalog resource") and `assetDataCatalogStackProps.test.ts` (the four function names, and the ApiBuilder2 dependency present with the add-on on and absent with it off).
-   The stack creates no VPC, NAT gateway or interface endpoint, no provisioned capacity and nothing that bills while idle. The storage stack gains no reference to this stack: the key is imported by ARN, and the results bucket's access logs go to the storage access-logs bucket through the `LOG_DELIVERY_WRITE` ACL. AWS requires that destination to use SSE-S3, and core gives it the shared key when the key is on (existing behaviour, unchanged here); log delivery was observed working with the key on, but AWS does not guarantee it.
-   IAM rules for every construct of the add-on: a deploy-time SDK call goes through `vamsAwsCustomResource()`; a standalone `iam.Policy` is created without `roles` and attached with `role.attachInlinePolicy`; no cdk-nag call names a `DefaultPolicy/Resource` path except `addRoleDefaultPolicySuppressionsByPath`, and IAM4 and IAM5 entries go through `addIamNagSuppressions`.

### Catalog pipeline

This section records the catalog system pipeline the add-on stack builds from `backendPipelines/system/assetDataCatalog/`.

-   The add-on stack builds the pipeline while its sources stay under `backendPipelines/system/assetDataCatalog/` (`lambda/`, `vamsSchema/`). The bundle is an `isSystem` bundle with the category `SYSTEM - Data Catalog`; its ids (`system-asset-data-catalog`, template `system-asset-data-catalog-default`) are restated in `lambda/catalogConstants.py` and tied to `addonSystemPipelines.ts` and `addonConstants.py` by `test_sysdata_catalog_constants.py`.
-   Every client in `lambda/` comes from `catalogClients.py` (adaptive retry). vamsExecute's openPipeline invoke makes one botocore attempt through `open_pipeline_invoke_client` (read timeout 910 s, above openPipeline's 900 s) and retries only a throttle through `invoke_open_pipeline`. No module under `lambda/` calls Parameter Store or names a Region literal; every name and setting arrives as an environment variable. `test_sysdata_catalog_clients.py` scans for all three.
-   `lambda/` is a uv project (`pyproject.toml`, `uv.lock`, the hashed `requirements.txt` the image installs with `--require-hashes --only-binary=:all:`), and the image runs as a non-root user. `catalogEntrypoint.sh` runs `python -m fargateExtract` when `CATALOG_RUN_MODE=batch` and the Lambda runtime otherwise.
-   The asset root is the manifest's `outputTarget.assetRootS3Key`, the nested locations are the input entry's `excludeLocations`, and the relative key is `resolved_file_key` unchanged (an empty segment stays one); no handler builds a root from a bucket prefix and an asset id, or searches a key for the asset id.
-   The byte copies (`manifestHelper.py`, `customLogging/logger.py`, `executionLogKeys.py`, `dataCatalogKeys.py`, `workflowProvenance.py`) are pinned by `test_sysdata_catalog_vendored_copies.py`. The pipeline joins the convention lists in `backendPipelines/tests/` (the manifest-helper copies, the same-Region-only vamsExecute class, the logger copies, the openPipeline handler count) and the compliance `SYSTEM_IDS` map.
-   The page that documents it is `docs/developer/asset-data-catalog/catalog-pipeline.md`.

### AWS WAF

This section records the add-on's scoped rule exclusions.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Resources the add-on creates

This section records the stack's resources, their removal policy and naming.

Two tables are core-placed under that exception: `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable` are created by the core storage stack in every deployment so their records survive a disable, and only this add-on's Lambda builders grant them.

-   **Glue database** `vams_data_catalog_{h}` (`databaseInput.name` only, never `databaseName`; DESTROY; custom name) and table `file_index` (external Parquet, partition keys `db_key` and `asset_key`, `partition_filtering.enabled`, no table location; DESTROY) with the `db_asset_idx` partition index created by `FileIndexPartitionIndex`.
-   **Athena workgroup** `vams-data-catalog-{h}` (engine version 3, enforced configuration, `SSE_KMS` with the shared key or `SSE_S3`, `bytesScannedCutoffPerQuery`, CloudWatch metrics, recursive delete; DESTROY; custom name).
-   **Results bucket** (auto-named, RETAIN with its bucket policy retained so the TLS-only deny survives a disable, TLS only, block public access, access logs under `asset-data-catalog-results/`, expiry after `query.resultsRetentionDays` days, incomplete multipart uploads aborted after 1 day) and its SSM parameter.
-   **Log groups** `/aws/vendedlogs/VAMSStateMachine-AssetDataCatalog{hash}` and, with `catalog.useFargateExtractor`, `/aws/vendedlogs/Pipelines/AssetDataCatalogExtract{hash}` (one year, shared key, DESTROY; custom names).
-   **Compute** (`buildCompute` in the stack): the five backend functions and the launcher instance `AssetDataCatalogLauncher`; the file and asset queues (`AssetDataCatalogFileSyncQueue`, `AssetDataCatalogAssetSyncQueue`) with their DLQs (auto-named, 960 s visibility, 3 receives, 14-day DLQ retention, `AwsSolutions-SQS3` suppressed on the DLQs) subscribed to the file and asset indexer topics, each with one mapping (batch 10, 3 s window, item failures; the restricted-partition branch builds the L1 and deletes `Tags`); the sweep rule (`rate(catalog.reconcileSweepIntervalHours)`, `{"operation":"both"}`; CDK renders 24 hours as `rate(1 day)`) and the reaper rule (`rate(5 minutes)`, `reapQueries`); ten route-method registrations through `attachFunctionToApi`; five action-less alarms through `queueBacklogAlarm` and `functionMetricAlarm`. Nothing is provisioned or always on. The stack grants the functions only queue consumption: the data plane, queue send and function invoke grants are a later slice. The file and asset subscriber mappings are created disabled (`subscribersEnabled`, default `SUBSCRIBER_MAPPINGS_ENABLED = false` in the nested stack) while the subscribers are shells, so a default-on stack dead-letters nothing and raises no subscriber DLQ alarm; the later slice that replaces the shells flips it. The launcher mapping is always enabled. Each schedule rule has a fixed name (`assetDataCatalogRuleName`, `Names.uniqueResourceName` of the rule, hash suffix, at most 64 characters, unique per deployment because the path starts at the top-level stack name) and its invoke permission names the rule by an ARN built from that name with `Stack.formatArn` (partition-aware), so the rule can depend on the permission without a cycle (the CDK default names the rule by `GetAtt`, which makes that dependency a cycle that only CloudFormation's change set reports). `infra/test/support/templateCycles.ts` finds such cycles and `assetDataCatalogTemplateCycles.test.ts` runs it over every stack of the full-app synth.
-   `VamsAwsCustomResourceRole` of the add-on stack, holding the one statement with `glue:CreatePartitionIndex` and `glue:UpdateTable` (the Service Authorization Reference lists the second as a dependent action; synth cannot prove IAM, a live deploy did).
-   Turning the add-on off deletes the Glue database, `file_index` and its partitions (a re-enable starts empty); the partition index is not rebuilt if `FILE_INDEX_PARTITION_KEYS` changes.
-   Documented on `docs/developer/asset-data-catalog/resources.md`, `uninstall.md` and `cli-troubleshooting.md`.

### Deploy checks

This section records the configuration checks and warnings an operator meets at synth.

`/deploy-check` runs these for a configuration with the add-on enabled (`validateAssetDataCatalogConfig()`; the ConfigBuilder rules `data-catalog-*` mirror them):

-   The twelve range checks, each an integer: `launcher.maxConcurrency` 2 to 1000, `catalog.distributedMapMaxConcurrency` 1 to 100, `catalog.maxLambdaExtractFileSizeMb` 1 to 8192, `catalog.reconcileSweepIntervalHours` 1 to 168, `query.bytesScannedCutoffPerQuery` at least 10000000, `query.maxConcurrentQueries` 1 to 200, `query.maxConcurrentQueriesPerUser` 1 to `maxConcurrentQueries`, `query.maxQueryRuntimeSeconds` 30 to 1800, `query.resultReuseMaxAgeMinutes` 0 to 60, `query.resultsRetentionDays` at least 1, `query.maxAssetsPerDatabaseQuery` 1 to 5000, and `query.maxBytesScannedPerUserPerHour` 0 or at least `bytesScannedCutoffPerQuery`.
-   `catalog.useFargateExtractor` without `app.useGlobalVpc.enabled`.
-   Warning: more than 20 concurrent queries (the default Amazon Athena active DML query quota).
-   Warning: the add-on enabled in `aws-us-gov` (export-controlled data in Athena names, partition values, query strings and Glue table Locations). Keyed on the partition, not on `app.govCloud.enabled`.

## Web

### Module layout

This section records the add-on's files in this directory, one line each.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Web lane entries

This section records each core lane file the add-on fills and the entry it adds there.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Feature switches

This section records the `ASSET_DATA_CATALOG_ADDON` switch and what the web app gates on it.

Nothing is recorded here yet. The task that builds the first entry adds it.

### API layer

This section records the service module in `api/` and the routes it calls.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Content Security Policy

This section records the origins the add-on's viewers need.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Web tests

This section records where the add-on's tests live and the invariant each pins.

Nothing is recorded here yet. The task that builds the first entry adds it.

## CLI and MCP

### Command group and client

This section records the `vamscli data-catalog` command group and its API client mixin.

Nothing is recorded here yet. The task that builds the first entry adds it.

### MCP tools

This section records the data catalog MCP tool set and its registration.

Nothing is recorded here yet. The task that builds the first entry adds it.

### CLI and MCP tests

This section records where the CLI and MCP tests live and the invariant each pins.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Documentation

This section records the add-on's pages under `docs/developer/asset-data-catalog/` and the tests that hold them.

The add-on's source folders `infra/lib/nestedStacks/addon/assetDataCatalog/`, `backend/backend/handlers/addon/assetDataCatalog/` and `backend/backend/models/addon/assetDataCatalog.py` map to `docs/developer/asset-data-catalog/`; the configuration reference section is `docs/deployment/configuration-reference.md`.
