# CLAUDE.md -- Asset Data Catalog add-on (backend)

> Auto-loaded when Claude Code works within `backend/backend/handlers/addon/assetDataCatalog/`. Covers the Asset Data Catalog add-on's Lambdas, the add-on lane entries it registers and the rules its tests hold. Every rule in `backend/CLAUDE.md` applies. The Kiro mirror is `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` (root `CLAUDE.md` Rule 11).

---

## Layout

This section records the add-on's files in this directory, one line each.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Catalog launcher

This section records the queue-fed function that starts the catalog system workflow as a marked `SYSTEM_USER` call under `System-AssetDataCatalog` (`catalogLaunch.py`, `catalogLauncher.py`).

Nothing is recorded here yet. The task that builds the first entry adds it.
`catalogLauncher.py` is this add-on's system-pipeline launcher (the holder the core "Trust boundary" line of `backend/CLAUDE.md` points to). One SQS message launches one catalog run as a marked `SYSTEM_USER` cross-call of `executeWorkflowV2` under the trigger value `System-AssetDataCatalog` (`ASSET_DATA_CATALOG_SYSTEM_TRIGGER`, defined in `catalogLaunch.py`, never passed through the environment). The execution group is `ana-` plus 16 hex characters of the run id's SHA-1.

-   **Throughput (items 2 to 5 of the 2026-12-17 throughput plan; page `docs/developer/addon/asset-data-catalog/throughput.md`).** Per-asset micro-batching: an `upload` never launches a run of its own. `dataCatalogLaunches.launch_single_file` hands it to `dataCatalogState.request_whole_asset_run` (reason `coalesced`, delay `DATA_CATALOG_LAUNCHER_BATCHING_WINDOW_SECONDS` from `launcher.batchingWindowSeconds`, 0 to 900, default 60): at most one whole-asset run per asset is in flight (the pending run once it has `plannedAt`) and one waits (the pending run before `plannedAt`, or the `nextWholeAssetRunId`/`nextWholeAssetReason`/`nextSince` run while the pending run is in flight); every change meanwhile joins the waiting run (`absorbed`). A new pending marker needs no next marker (so a committed pending run with a waiting next run records no third run). Each send is stamped (`pendingLaunchSentAt`, `nextLaunchSentAt`); `launch_presumed_lost` sends a marker again when it was never stamped and is older than `LOST_LAUNCH_AFTER_SECONDS` (30), or was stamped longer ago than `LAUNCH_MAX_LIFETIME_SECONDS`; a stamp older than its marker (left by a writer that does not remove it) does not count. `send_whole_asset_run` is the same request with no delay (a change while the pending run is in flight answers `queuedNext`, never a second unrecorded launch). `catalogEdit` repairs still launch one file. The launcher, before any executeWorkflow call: (1) `launch_gate` on a consistent read of the `ASSET` record drops a whole-asset copy whose run id has an `openRuns` entry, waits when another run of the asset is active or this is the next run and the pending run is in flight (`pending_run_in_flight`), and promotes a due next run (`promote_next_whole_asset_run`, conditional; a lost race reads once more, then waits); (2) reads the workflow's slot rows (one consistent `BatchGetItem` on the execution locks table, at most 100 keys sampled): none free waits without the call, free ones are the `candidates` (`slot_request`), a held row older than `SLOT_STRANDED_CHECK_SECONDS` (900) is offered when none is free so executeWorkflow can take over a lost holder, unprocessed keys read as free. Waits and defers use `backoff_delay` (30, 60, then 120 s, jittered to between half and all of it); `MAX_SLOT_WAITS` 180 then the DLQ `slotWaitLimit`, `MAX_DEFERS` 10 then `deferLimit`. Every give-up (those two, and the third receive of a retried launch) calls `release_dead_lettered_launch`: it removes the run's unplanned pending marker or its next marker and sets `coverageCheckDue` and `launchDeadLetteredAt`, so the sweep's next pass runs the coverage diff. The sweep also re-sends a lost next marker. Tests: `test_catalog_micro_batching.py`, `test_catalog_launcher_throughput.py`.
-   **Launch marker release.** The launcher releases the waiting marker of a launch it drops or that is rejected (`release_launch_marker`; a rejected launch also sets `coverageCheckDue`, a capability drop or a dropped conflict does not), so later uploads start a new run. An upload whose catalog record went away answers `recordMissing` (counted `catalogRecordMissing`), never a failed record. The coverage diff clears `launchDeadLetteredAt` with `coverageCheckDue`. The file subscriber skips catalog self-writes early (`is_early_self_write`, `ASSET_DATA_CATALOG_SELF_WRITER_PRINCIPALS`). Tests: `test_catalog_throughput_round2.py`.

-   **Message v1.** `schemaVersion 1`, `databaseId`, `assetId` (the API's asset id rule, `validate_asset_id`: up to 255 characters, spaces, dots, commas and apostrophes allowed; `databaseId` follows the database id pattern), `relativeFileKey` (leading `/`; `/` is the whole asset; at most 1,024 bytes), `versionId`, `runId`, `chunk`, `deferCount`, `slotWaits` (strict integers, no coercion), `reason` (one of `LAUNCH_REASONS`). The model rejects unknown keys. Any other body goes to the DLQ with the message attribute `reason=invalidMessage` and is never invoked. The message has no workflow, pipeline, template, conflict or trigger field: those ids, the conflict policy per span (`/` is `wholeAsset`, anything else `fileVersion`), the required asset capabilities and the slot count come only from the `LAUNCHER_*` environment.
-   **Answers.** `classify_execute_response` reads the execute answer: 200 `launched`; a 400 with the lock conflict code or one of the lock texts `conflict` (drop, or defer by 30 s doubling for at most 5 defers, then the DLQ with `deferLimit`); a 400 that executeWorkflow gives only before a run starts (a text of `PRE_START_REFUSAL_MESSAGES`, or an envelope `{"message": {"executionValidationErrors": [...]}}` / `templateResolutionErrors`; pinned to `executeWorkflow.py` by `test_catalog_launch_answers.py`) or a 409 `BUCKET_NOT_CONNECTED_MESSAGE` `rejected` (dropped; the reconcile sweep catalogs the asset after a reconnect); a 429 `SYSTEM_SLOTS_BUSY_MESSAGE` `wait` (sent again with 30 s doubling to 900 s and the original deleted, at most 2,000 times, then a batch item failure); everything else (a throttle, a 5xx, a 403 or 404, any other 4xx text, a `FunctionError`) `retry`, a batch item failure that SQS redelivers and then dead-letters.
-   **Capability predicate.** With `LAUNCHER_REQUIRED_ASSET_CAPABILITIES` set, one strongly consistent asset `GetItem` per message; a missing row (an archived asset lives under `{databaseId}#deleted`) or a missing capability is dropped.
-   **Client.** `invoke_config` delivers one attempt with a 900 s read timeout (the Invoke is not idempotent; listed in `DELIBERATE_DEPARTURES`). The launcher reads no queue depth, so its role needs no `sqs:GetQueueAttributes`.
-   **Audit.** Each record is the system action `assetDataCatalogLaunch` (entity type `execution`, `ADDON_AUDIT_SYSTEM_ACTIONS`) with `details.result` one of `launched`, `deferred`, `waited`, `dropped`, `rejected`, `deadLettered`, `retried`; the last two are `outcome failed`. Logs carry ids and counts only.
-   **Abort and details events.** `build_abort_event` and `build_execution_details_event` build the `SYSTEM_USER` events the add-on sends to the execution service function (route set `service`) and the execution details function (route set `details`); the abort event never carries `groupId`. `test_execution_service_contracts.py` passes them to the real `executionService.lambda_handler` under each `EXECUTION_SERVICE_ROUTES` set.

## Documentation

This section records the add-on's pages under `docs/developer/addon/asset-data-catalog/` and the tests that hold them.

Nothing is recorded here yet. The task that builds the first entry adds it.
The add-on's source folders `infra/lib/nestedStacks/addon/assetDataCatalog/`, `backend/backend/handlers/addon/assetDataCatalog/` and `backend/backend/models/addon/assetDataCatalog.py` map to `docs/developer/addon/asset-data-catalog/`; the configuration reference section is `docs/deployment/configuration-reference.md`.

The producer page `docs/developer/addon/asset-data-catalog/external-producers.md` states the rules and limits of `dataCatalogFileRouting.py` (the key skips, the Region gate, provenance, the empty-segment rule), the burst constants of `dataCatalogLaunches.py` (`DATA_CATALOG_BURST_WINDOW_SECONDS`, `DATA_CATALOG_BURST_COALESCE_THRESHOLD`), the trigger value of `catalogLaunch.py` and the core upload and key limits (`MAX_FILES_PER_UPLOAD_REQUEST` in `models/assetsV3.py`, `MAX_S3_OBJECT_KEY_BYTES` in `common/validators.py`, and `RESERVED_S3_PREFIX_FOLDERS` and the upload staging-key overhead in `common/s3PathPatterns.py`). `infra/test/addon/assetDataCatalog/docs/assetDataCatalogProducerDocs.test.ts` holds the page to those values, and `backend/tests/handlers/addon/assetDataCatalog/test_external_producer_contract.py` pins each rule the subscriber enforces, one test per rule. Change a value in code and the page in the same commit.

## Tests

This section records where the add-on's tests live and the invariant each pins.

Nothing is recorded here yet. The task that builds the first entry adds it.
