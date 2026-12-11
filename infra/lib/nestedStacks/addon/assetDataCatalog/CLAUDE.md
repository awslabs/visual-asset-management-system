# CLAUDE.md -- Asset Data Catalog add-on (CDK)

> Auto-loaded when Claude Code works within `infra/lib/nestedStacks/addon/assetDataCatalog/`. Covers the Asset Data Catalog add-on's nested stack, its Lambda builders and constructs and the add-on lane entries it contributes to the CDK app. Every rule in `infra/CLAUDE.md` applies. The Kiro mirror is `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` (root `CLAUDE.md` Rule 11).

---

## Layout

This section records the add-on's files in this directory, one line each.

-   `assetDataCatalogBuilder-nestedStack.ts`: `AssetDataCatalogBuilderNestedStack` and its props. It builds the data plane: the Glue database `AssetDataCatalogGlueDatabase`, the `file_index` table `AssetDataCatalogFileIndexTable`, the partition index construct, the results bucket `AssetDataCatalogQueryResultsBucket`, the Athena workgroup `AssetDataCatalogWorkGroup` and the vended log groups. Public members: `glueDatabaseName`, `workGroupName`, `fileIndexTable`, `resultsBucket`, `kmsKey?` (the shared key imported by ARN with `kms.Key.fromKeyArn`, only with `app.useKmsCmkEncryption.enabled`), `stateMachineLogGroup` and `fargateExtractLogGroup?`.
-   `assetDataCatalogNames.ts`: `assetDataCatalogNameHash(config)` (12 characters, from `coreStackName`, `account` and `"assetDataCatalog"`; frozen once deployed), the Glue database and workgroup name functions, `ASSET_DATA_CATALOG_FILE_INDEX_TABLE`, `ASSET_DATA_CATALOG_FILE_INDEX_PARTITION_INDEX` and the two vended log group names.
-   `fileIndexColumns.ts`: `FILE_INDEX_COLUMNS` and `FILE_INDEX_PARTITION_KEYS` (`db_key`, `asset_key`).
-   `customResources/fileIndexPartitionIndex.ts`: `FileIndexPartitionIndexConstruct`, the `glue:CreatePartitionIndex` call, built with `vamsAwsCustomResource()` (no `policy`, no `role`), idempotent (`AlreadyExistsException` ignored) and with no delete step.
-   `lambdaBuilder/catalogLauncherFunctions.ts`: `CatalogLauncherEnvironment` (the eleven variables `catalogLauncher.py` reads), `dataCatalogRecursiveLoop(config)` (`RecursiveLoop.ALLOW` in `aws` and `aws-eusc`, no property in `aws-us-gov`; only a function that re-sends to its own queue takes it) and `buildCatalogLauncherFunction`.
-   `constructs/catalogLauncher-construct.ts`: `CatalogLauncherConstruct` with props `config`, `storageResources`, `lambdaCommonBaseLayer`, `vpc?`, `subnets?`, `executeWorkflowV2FunctionName`, `workflowDatabaseId`, `workflowId`, `pipelineId`, `templateId`, `maxConcurrency`, `conflictPolicy` and `requiredAssetCapabilities`; children `CatalogLaunchDLQ`, `CatalogLaunchQueue` (auto-named, KMS or SQS-managed, TLS only, 960 s visibility, 3 receives, 14-day DLQ retention), the function and the event source mapping (batch size 1, partial batch reporting, `maxConcurrency`; the restricted-partition branch is the L1 `CatalogLaunchSqsEventSource` with the `Tags` deletion override). `maxConcurrency` is an integer from 2 to 1000 or synth throws; it sets both the mapping cap and `LAUNCHER_SLOT_COUNT`. Grants: consume, send and DLQ send; one `lambda:InvokeFunction` on `IAMArn(executeWorkflowV2FunctionName).lambda`; asset table read only with a required capability. The DLQ's `AwsSolutions-SQS3` suppression names it a dead-letter queue; the IAM suppressions come from the builder's two helpers. Pinned by `infra/test/addon/assetDataCatalog/catalogLauncherConstruct.test.ts`.
-   `lambdaBuilder/assetDataCatalogFunctions.ts`: `AssetDataCatalogFunctionProps`, the five builders (`buildAssetDataCatalogServiceFunction`, `buildDataCatalogQueryServiceFunction`, `buildAssetDataCatalogFileSyncFunction`, `buildAssetDataCatalogAssetSyncFunction`, `buildAssetDataCatalogReconcileSweepFunction`) and `dataCatalogConfigEnvironment(config)` (one `DATA_CATALOG_{UPPER_SNAKE(path)}` entry per configuration key except `enabled`, 13 entries). Each builder runs the five helpers (`kmsKeyLambdaPermissionAddToResourcePolicy`, `setupSecurityAndLoggingEnvironmentAndPermissions`, `globalLambdaEnvironmentsAndPermissions`, `suppressCdkNagLambda`, `suppressCdkNagErrorsByGrantReadWrite`). Only the sweep takes `dataCatalogRecursiveLoop(config)`; the services run for 29 seconds and the other three for 900.

## Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

-   **Configuration** (`infra/config/addon/assetDataCatalogConfig.ts`, joined into `getConfig()` through `addonConfig.ts`; the ConfigBuilder counterpart is `ConfigBuilder/addon/assetDataCatalog.ts`).
-   **Feature switch** (`ASSET_DATA_CATALOG_ADDON` in `common/addonAppFeatures.ts`, mirrored by `ADDON_FEATURE_ASSET_DATA_CATALOG`, `addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON` and `FEATURE_ASSET_DATA_CATALOG_ADDON`). `AddonBuilderNestedStack` pushes it together with the stack it advertises, inside the `enabled` branch only.
-   **Resource-name keys** (`addon/s3Buckets/assetDataCatalogQueryResults` in `common/addonResourceParamKeys.ts`, mirrored by `AddonResourceKeys.ASSET_DATA_CATALOG_QUERY_RESULTS_BUCKET`). The stack publishes the results bucket name with `publishAddonResourceName`; the root stack packs it into a resource-name chunk of its own after the core and EDH chunks. The two tables the add-on uses stay in the core storage stack (OD-3 (a)).
-   **Core-test hook** (`infra/test/addon/support/addonTestHooks.ts`): `enableRouteContributingAddons()` turns the add-on on, so the route parity test and the path-tree quota test (`apiStackCeilings.test.ts`) see every `/addon/data-catalog/*` route. The documented path-tree figures in `infra/CLAUDE.md` and `BACKEND_CDK_DEVELOPMENT_WORKFLOW.md` count the add-on's nine paths because the commercial default ships it on.
-   **Read-only role routes** (`addonDefaultRoutes.ts`): `20_${roleIdClean}_api_paths` (GET `starts_with /addon/data-catalog/`) in `addonReadOnlyApiRouteCriteria`, and `18_`, `19_` and `20_${roleIdClean}_api_paths_post` (`equals` on the asset query, database query and query resolve routes, with `[^/]+` per path parameter) in `addonReadOnlyApiPostRouteCriteria`, each only while the add-on is on. The ids follow Miris's (`19_` GET, `17_` POST). Pinned by `assetDataCatalogReadOnlyRoutes.test.ts`. The commercial template ships the add-on on, so `AUTH_DEFAULTS_SEED_TIMESTAMP` and the pinned hashes in `authDefaultsSeedDeterministic.test.ts` moved with these rows.

## Configuration

This section records the `app.addons.useAssetDataCatalog` block, its module `infra/config/addon/assetDataCatalogConfig.ts` and its rules.

-   `app.addons.useAssetDataCatalog`: `enabled`, `launcher.maxConcurrency`, `catalog.distributedMapMaxConcurrency`, `catalog.maxLambdaExtractFileSizeMb`, `catalog.useFargateExtractor`, `catalog.reconcileSweepIntervalHours`, and under `query` `bytesScannedCutoffPerQuery`, `maxConcurrentQueries`, `maxConcurrentQueriesPerUser`, `maxQueryRuntimeSeconds`, `resultReuseMaxAgeMinutes`, `resultsRetentionDays`, `maxAssetsPerDatabaseQuery` and `maxBytesScannedPerUserPerHour`. Interface, defaults and validation live in `infra/config/addon/assetDataCatalogConfig.ts`; `applyAssetDataCatalogDefaults()` backfills each absent object and key.
-   **On by default (owner decision 2026-12-08).** `enabled` is `true` in `config.template.commercial.json` and `config.json` and `false` in the GovCloud and EU Sovereign templates. When the block or the key is absent the code default is `true`, unless `app.govCloud.enabled` is `true` or the resolved partition is not `aws`. An operator may set `true` in a restricted partition (synth-verified only; the export-control warning stays). Precedent: `app.auditLogging.search.enabled`. The ConfigBuilder presets follow the templates through `applyAddonRestrictedPartitionDefaults()` (`ConfigBuilder/addon/index.ts`, called by `defaults.ts`).
-   **No VPC in the default configuration.** Only `catalog.useFargateExtractor` (default `false`) requires one, reported by `assetDataCatalogVpcRequiringFeatures()` as `addons.useAssetDataCatalog.catalog.useFargateExtractor`, and `getConfig()` throws without `app.useGlobalVpc.enabled`. If a later change adds a default VPC requirement, the commercial default flips to off (`assetDataCatalogConfig.test.ts`, "the default commercial configuration needs no VPC").
-   `applyAssetDataCatalogDerived()` in the ConfigBuilder module returns its input: `getConfig()` normalizes nothing in the block.
-   A user-visible change to a key updates `docs/deployment/configuration-reference.md` (the add-on's section, an allowed place in `infra/test/addon/assetDataCatalog/docs/placement.ts`) and both changelog files.

## Stack invariants

This section records the rules the add-on stack keeps, each with the test that pins it.

-   The add-on takes ApiBuilder2 function names, never function objects: `executeWorkflowV2FunctionName`, `executionAbortFunctionName` (the execution service function) and `executionDetailsFunctionName`, composed into ARNs with `IAMArn(name).lambda`, and the vamsSchema import name `importGlobalPipelineWorkflowV2FunctionName`. Cross-calls use `lambdaCrossCall` with `SYSTEM_USER`.
-   Planned grants (the data plane, queue send and invoke grants are a later slice): the catalog launcher on `executeWorkflowV2` (built); asset sync alone on the execution service function (abort); the reconcile sweep alone on the execution details function (status read). The two names reach the functions as `EXECUTION_ABORT_FUNCTION_NAME` (asset sync only) and `EXECUTION_DETAILS_FUNCTION_NAME` (sweep only).
-   The add-on block in `AddonBuilderNestedStack` sets `invokesVamsSchemaImportFunction` (the one flag for any ApiBuilder2 function invoked by name), so AddonBuilder deploys after ApiBuilder2 only while the add-on is on.
-   `AddonBuilderNestedStack` builds the stack and pushes the switch only when `enabled`, sets `invokesVamsSchemaImportFunction` and publishes nothing otherwise. Pinned by `assetDataCatalogStackResources.test.ts` ("the feature switch is published when the add-on is on", "the add-on off emits no data catalog resource") and `assetDataCatalogStackProps.test.ts` (the four function names, and the ApiBuilder2 dependency present with the add-on on and absent with it off).
-   The stack creates no VPC, NAT gateway or interface endpoint, no provisioned capacity and nothing that bills while idle. The storage stack gains no reference to this stack: the key is imported by ARN, and the results bucket's access logs go to the storage access-logs bucket through the `LOG_DELIVERY_WRITE` ACL. AWS requires that destination to use SSE-S3, and core gives it the shared key when the key is on (existing behaviour, unchanged here); log delivery was observed working with the key on, but AWS does not guarantee it.
-   IAM rules for every construct of the add-on: a deploy-time SDK call goes through `vamsAwsCustomResource()`; a standalone `iam.Policy` is created without `roles` and attached with `role.attachInlinePolicy`; no cdk-nag call names a `DefaultPolicy/Resource` path except `addRoleDefaultPolicySuppressionsByPath`, and IAM4 and IAM5 entries go through `addIamNagSuppressions`.

## Catalog pipeline

This section records the catalog system pipeline the add-on stack builds from `backendPipelines/system/assetDataCatalog/`.

Nothing is recorded here yet. The task that builds the first entry adds it.

## AWS WAF

This section records the add-on's scoped rule exclusions.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Resources the add-on creates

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

## Deploy checks

This section records the configuration checks and warnings an operator meets at synth.

`/deploy-check` runs these for a configuration with the add-on enabled (`validateAssetDataCatalogConfig()`; the ConfigBuilder rules `data-catalog-*` mirror them):

-   The twelve range checks, each an integer: `launcher.maxConcurrency` 2 to 1000, `catalog.distributedMapMaxConcurrency` 1 to 100, `catalog.maxLambdaExtractFileSizeMb` 1 to 8192, `catalog.reconcileSweepIntervalHours` 1 to 168, `query.bytesScannedCutoffPerQuery` at least 10000000, `query.maxConcurrentQueries` 1 to 200, `query.maxConcurrentQueriesPerUser` 1 to `maxConcurrentQueries`, `query.maxQueryRuntimeSeconds` 30 to 1800, `query.resultReuseMaxAgeMinutes` 0 to 60, `query.resultsRetentionDays` at least 1, `query.maxAssetsPerDatabaseQuery` 1 to 5000, and `query.maxBytesScannedPerUserPerHour` 0 or at least `bytesScannedCutoffPerQuery`.
-   `catalog.useFargateExtractor` without `app.useGlobalVpc.enabled`.
-   Warning: more than 20 concurrent queries (the default Amazon Athena active DML query quota).
-   Warning: the add-on enabled in `aws-us-gov` (export-controlled data in Athena names, partition values, query strings and Glue table Locations). Keyed on the partition, not on `app.govCloud.enabled`.
