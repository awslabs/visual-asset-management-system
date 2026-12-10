# CLAUDE.md -- Asset Data Catalog add-on (CDK)

> Auto-loaded when Claude Code works within `infra/lib/nestedStacks/addon/assetDataCatalog/`. Covers the Asset Data Catalog add-on's nested stack, its Lambda builders and constructs and the add-on lane entries it contributes to the CDK app. Every rule in `infra/CLAUDE.md` applies. The Kiro mirror is `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` (root `CLAUDE.md` Rule 11).

---

## Layout

This section records the add-on's files in this directory, one line each.

-   `lambdaBuilder/catalogLauncherFunctions.ts`: `CatalogLauncherEnvironment` (the eleven variables `catalogLauncher.py` reads), `dataCatalogRecursiveLoop(config)` (`RecursiveLoop.ALLOW` in `aws` and `aws-eusc`, no property in `aws-us-gov`; only a function that re-sends to its own queue takes it) and `buildCatalogLauncherFunction`.
-   `constructs/catalogLauncher-construct.ts`: `CatalogLauncherConstruct` with props `config`, `storageResources`, `lambdaCommonBaseLayer`, `vpc?`, `subnets?`, `executeWorkflowV2FunctionName`, `workflowDatabaseId`, `workflowId`, `pipelineId`, `templateId`, `maxConcurrency`, `conflictPolicy` and `requiredAssetCapabilities`; children `CatalogLaunchDLQ`, `CatalogLaunchQueue` (auto-named, KMS or SQS-managed, TLS only, 960 s visibility, 3 receives, 14-day DLQ retention), the function and the event source mapping (batch size 1, partial batch reporting, `maxConcurrency`; the restricted-partition branch is the L1 `CatalogLaunchSqsEventSource` with the `Tags` deletion override). `maxConcurrency` is an integer from 2 to 1000 or synth throws; it sets both the mapping cap and `LAUNCHER_SLOT_COUNT`. Grants: consume, send and DLQ send; one `lambda:InvokeFunction` on `IAMArn(executeWorkflowV2FunctionName).lambda`; asset table read only with a required capability. The DLQ's `AwsSolutions-SQS3` suppression names it a dead-letter queue; the IAM suppressions come from the builder's two helpers. Pinned by `infra/test/addon/assetDataCatalog/catalogLauncherConstruct.test.ts`.

## Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

-   **Configuration** (`infra/config/addon/assetDataCatalogConfig.ts`, joined into `getConfig()` through `addonConfig.ts`; the ConfigBuilder counterpart is `ConfigBuilder/addon/assetDataCatalog.ts`).
-   **Feature switch** (`ASSET_DATA_CATALOG_ADDON` in `common/addonAppFeatures.ts`, mirrored by `ADDON_FEATURE_ASSET_DATA_CATALOG`, `addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON` and `FEATURE_ASSET_DATA_CATALOG_ADDON`). `AddonBuilderNestedStack` pushes it together with the stack it advertises; until that stack exists the switch is defined and never published.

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
-   Planned grants (the add-on stack that creates the other functions is a later slice): the catalog launcher on `executeWorkflowV2` (built here); asset sync alone on the execution service function (abort); the reconcile sweep alone on the execution details function (status read).
-   The add-on stack will set `AddonBuilderNestedStack.invokesVamsSchemaImportFunction` (the one flag for any ApiBuilder2 function invoked by name) when it is built in a later slice, so AddonBuilder deploys after ApiBuilder2. Today `infra/test/addon/addonBuilderWiring.test.ts` forces the flag from a subclass to prove the dependency; no test yet pins the add-on setting it.

## Catalog pipeline

This section records the catalog system pipeline the add-on stack builds from `backendPipelines/system/assetDataCatalog/`.

Nothing is recorded here yet. The task that builds the first entry adds it.

## AWS WAF

This section records the add-on's scoped rule exclusions.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Resources the add-on creates

This section records the stack's resources, their removal policy and naming.

Two tables are core-placed under that exception: `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable` are created by the core storage stack in every deployment so their records survive a disable, and only this add-on's Lambda builders grant them.

Nothing else is recorded here yet. The task that builds the first entry adds it.

## Deploy checks

This section records the configuration checks and warnings an operator meets at synth.

`/deploy-check` runs these for a configuration with the add-on enabled (`validateAssetDataCatalogConfig()`; the ConfigBuilder rules `data-catalog-*` mirror them):

-   The twelve range checks, each an integer: `launcher.maxConcurrency` 2 to 1000, `catalog.distributedMapMaxConcurrency` 1 to 100, `catalog.maxLambdaExtractFileSizeMb` 1 to 8192, `catalog.reconcileSweepIntervalHours` 1 to 168, `query.bytesScannedCutoffPerQuery` at least 10000000, `query.maxConcurrentQueries` 1 to 200, `query.maxConcurrentQueriesPerUser` 1 to `maxConcurrentQueries`, `query.maxQueryRuntimeSeconds` 30 to 1800, `query.resultReuseMaxAgeMinutes` 0 to 60, `query.resultsRetentionDays` at least 1, `query.maxAssetsPerDatabaseQuery` 1 to 5000, and `query.maxBytesScannedPerUserPerHour` 0 or at least `bytesScannedCutoffPerQuery`.
-   `catalog.useFargateExtractor` without `app.useGlobalVpc.enabled`.
-   Warning: more than 20 concurrent queries (the default Amazon Athena active DML query quota).
-   Warning: the add-on enabled in `aws-us-gov` (export-controlled data in Athena names, partition values, query strings and Glue table Locations). Keyed on the partition, not on `app.govCloud.enabled`.
