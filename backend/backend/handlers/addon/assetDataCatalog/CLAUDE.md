# CLAUDE.md -- Asset Data Catalog add-on (backend)

> Auto-loaded when Claude Code works within `backend/backend/handlers/addon/assetDataCatalog/`. Covers the Asset Data Catalog add-on's Lambdas, the add-on lane entries it registers and the rules its tests hold. Every rule in `backend/CLAUDE.md` applies. The Kiro mirror is `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` (root `CLAUDE.md` Rule 11).

---

## Layout

This section records the add-on's files in this directory, one line each.

-   `catalogLaunch.py`: pure launch module (message v1 `CatalogLaunchMessageModel`, `build_execute_event`, `classify_execute_response`, the defer and slot-wait schedules, `build_abort_event`, `build_execution_details_event`). It imports only `common.*` modules and creates no logger.
-   `catalogLauncher.py`: the launcher Lambda (`lambda_handler`).
-   `assetDataCatalogService.py` (routes A1, A2, A3, A5), `dataCatalogQueryService.py` (A4, A6 to A9 and the query reaper), `assetDataCatalogFileSync.py`, `assetDataCatalogAssetSync.py` and `assetDataCatalogReconcileSweep.py`: handler shells. Each is `@audited_handler`, declares `logger = safeLogger(service_name="<Name>")` at module level (the logger guard reads it), logs `event_log_summary(event)` at entry and nothing else of the event, reads no table and writes nothing. API shells run Tier 1 first (`request_to_claims`, then `CasbinEnforcer(...).enforceAPI(event)`, the generic 403 for a role without the route; the enforcer audits the denial) and then answer 404; a direct invocation (the scheduled reaper) has no HTTP request and skips the route check. The SQS shells report every record in `batchItemFailures`, and the sweep returns `{"status": "notImplemented"}`. The tasks that implement a handler keep the logger declaration.

Core files the add-on relies on name no add-on: `common/catalogPaths.py` (the catalog folder's key and the asset-relative path of a key, from the asset row and its registration) is scanned by `infra/test/addon/addonCoreSeparation.test.ts`. `catalog_key` is the one source of a catalog write target: it refuses a single-file or missing location, a key over 1,024 bytes and a relative path with an empty, `.` or `..` segment, a backslash or a control character, and, when the writer passes the asset's `NestedLocations`, a key a nested asset holds. `location_state` names a row's location as `folder`, `singleFile` or `missing` so a caller can count and log the rows it skips (rows read before the location backfill have no stored location).

## Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

-   **Routes** (`common/addonApiRoutes.py`, "Asset Data Catalog" section): nine `ApiRoute` constants `API_ADDON_DATA_CATALOG_*`, category `"addons"`, `addon_feature=ADDON_FEATURE_ASSET_DATA_CATALOG`, grouped in `ADDON_ASSET_DATA_CATALOG_ROUTES` and appended last to `ADDON_ROUTES`.
-   **Audit exemptions** (`common/addonAuditActions.py`, `ADDON_AUDIT_EXEMPT`): the ten route-methods are exempt as handler shells; the task that implements each handler moves its entry into `ADDON_AUDIT_ROUTE_ACTIONS`.
-   **Route decisions** (`backend/tests/handlers/addon/assetDataCatalog/addonRouteGrants.py`): the add-on's `ROUTE_GRANTS`, read by `test_permission_templates_addon_routes.py`.
-   **Scoped route listing checks** (`common/addonScopedListingChecks.py`, merged into `SCOPED_TIER_TWO_CHECKS` by `common/auth/scopedListingChecks.py`): one entry per route-method with a `{databaseId}` segment (A1, A2, A3, A4, A5, A6), as `(object type, action)` pairs on the scoped database or asset. A5 and A6 list the database GET only: a database query classifies each asset by its own asset GET on the call. `test_scoped_listing_checks_data_catalog.py` pins the table while the handlers are shells; the tasks that implement a handler replace it with cases that drive the handler.
-   **Permission template decisions** (`documentation/permissionsTemplates/asset-data-catalog-readonly.json` with 3 constraints and `asset-data-catalog-user.json` with 4): each ends with the core `bucket` read as a verbatim copy of the last constraint of `edh-user.json` (every role template carries it and `migrationBucketReadConstraints.test.ts` compares the whole constraint, so a reworded copy fails). Both carry `/auth/loginProfile` on GET and POST. A read-only POST read gets one anchored `equals` criterion with `[^/]+` per path parameter, never a prefix (it would grant the reprocess route) or a suffix (the POST constraint is global, so `ends_with /queries` matches `/auth/constraints/{constraintId}`); a data catalog POST route without its own criterion is a write. The decisions are in `addonRouteGrants.py`; the guardrail test is `test_permission_templates_data_catalog_post_routes.py`. `/generate-permissions` reads this entry.

## Catalog launcher

This section records the queue-fed function that starts the catalog system workflow as a marked `SYSTEM_USER` call under `System-AssetDataCatalog` (`catalogLaunch.py`, `catalogLauncher.py`).

`catalogLauncher.py` is this add-on's system-pipeline launcher (the holder the core "Trust boundary" line of `backend/CLAUDE.md` points to). One SQS message launches one catalog run as a marked `SYSTEM_USER` cross-call of `executeWorkflowV2` under the trigger value `System-AssetDataCatalog` (`ASSET_DATA_CATALOG_SYSTEM_TRIGGER`, defined in `catalogLaunch.py`, never passed through the environment). The execution group is `ana-` plus 16 hex characters of the run id's SHA-1.

-   **Message v1.** `schemaVersion 1`, `databaseId`, `assetId` (the API's asset id rule, `validate_asset_id`: up to 255 characters, spaces, dots, commas and apostrophes allowed; `databaseId` follows the database id pattern), `relativeFileKey` (leading `/`; `/` is the whole asset; at most 1,024 bytes), `versionId`, `runId`, `chunk`, `deferCount`, `slotWaits` (strict integers, no coercion), `reason` (one of `LAUNCH_REASONS`). The model rejects unknown keys. Any other body goes to the DLQ with the message attribute `reason=invalidMessage` and is never invoked. The message has no workflow, pipeline, template, conflict or trigger field: those ids, the conflict policy per span (`/` is `wholeAsset`, anything else `fileVersion`), the required asset capabilities and the slot count come only from the `LAUNCHER_*` environment.
-   **Answers.** `classify_execute_response` reads the execute answer: 200 `launched`; a 400 with the lock conflict code or one of the lock texts `conflict` (drop, or defer by 30 s doubling for at most 5 defers, then the DLQ with `deferLimit`); a 400 that executeWorkflow gives only before a run starts (a text of `PRE_START_REFUSAL_MESSAGES`, or an envelope `{"message": {"executionValidationErrors": [...]}}` / `templateResolutionErrors`; pinned to `executeWorkflow.py` by `test_catalog_launch_answers.py`) or a 409 `BUCKET_NOT_CONNECTED_MESSAGE` `rejected` (dropped; the reconcile sweep catalogs the asset after a reconnect); a 429 `SYSTEM_SLOTS_BUSY_MESSAGE` `wait` (sent again with 30 s doubling to 900 s and the original deleted, at most 2,000 times, then a batch item failure); everything else (a throttle, a 5xx, a 403 or 404, any other 4xx text, a `FunctionError`) `retry`, a batch item failure that SQS redelivers and then dead-letters.
-   **Capability predicate.** With `LAUNCHER_REQUIRED_ASSET_CAPABILITIES` set, one strongly consistent asset `GetItem` per message; a missing row (an archived asset lives under `{databaseId}#deleted`) or a missing capability is dropped.
-   **Client.** `invoke_config` delivers one attempt with a 900 s read timeout (the Invoke is not idempotent; listed in `DELIBERATE_DEPARTURES`). The launcher reads no queue depth, so its role needs no `sqs:GetQueueAttributes`.
-   **Audit.** Each record is the system action `assetDataCatalogLaunch` (entity type `execution`, `ADDON_AUDIT_SYSTEM_ACTIONS`) with `details.result` one of `launched`, `deferred`, `waited`, `dropped`, `rejected`, `deadLettered`, `retried`; the last two are `outcome failed`. Logs carry ids and counts only.
-   **Abort and details events.** `build_abort_event` and `build_execution_details_event` build the `SYSTEM_USER` events the add-on sends to the execution service function (route set `service`) and the execution details function (route set `details`); the abort event never carries `groupId`. `test_execution_service_contracts.py` passes them to the real `executionService.lambda_handler` under each `EXECUTION_SERVICE_ROUTES` set.

## Documentation

This section records the add-on's pages under `docs/developer/asset-data-catalog/` and the tests that hold them.

The add-on's source folders `infra/lib/nestedStacks/addon/assetDataCatalog/`, `backend/backend/handlers/addon/assetDataCatalog/` and `backend/backend/models/addon/assetDataCatalog.py` map to `docs/developer/asset-data-catalog/`; the configuration reference section is `docs/deployment/configuration-reference.md`.

## Tests

This section records where the add-on's tests live and the invariant each pins.

The add-on (`handlers/addon/assetDataCatalog`, `models/addon/assetDataCatalog.py`) is a feature-gated family. Its row in `backend/tests/common/test_indexer_families_import_boundary.py` fails an import between it and core indexing or a search family, in either direction, and `backend/tests/handlers/addon/assetDataCatalog/test_import_boundary.py` checks that its modules and the shared envelope walker (`common/indexing/envelopeWalker.py`) import no search family.
