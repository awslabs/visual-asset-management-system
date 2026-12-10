# CLAUDE.md -- Asset Data Catalog add-on (CDK)

> Auto-loaded when Claude Code works within `infra/lib/nestedStacks/addon/assetDataCatalog/`. Covers the Asset Data Catalog add-on's nested stack, its Lambda builders and constructs and the add-on lane entries it contributes to the CDK app. Every rule in `infra/CLAUDE.md` applies. The Kiro mirror is `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` (root `CLAUDE.md` Rule 11).

---

## Layout

This section records the add-on's files in this directory, one line each.

-   `lambdaBuilder/catalogLauncherFunctions.ts`: `CatalogLauncherEnvironment` (the eleven variables `catalogLauncher.py` reads), `dataCatalogRecursiveLoop(config)` (`RecursiveLoop.ALLOW` in `aws` and `aws-eusc`, no property in `aws-us-gov`; only a function that re-sends to its own queue takes it) and `buildCatalogLauncherFunction`.
-   `constructs/catalogLauncher-construct.ts`: `CatalogLauncherConstruct` with props `config`, `storageResources`, `lambdaCommonBaseLayer`, `vpc?`, `subnets?`, `executeWorkflowV2FunctionName`, `workflowDatabaseId`, `workflowId`, `pipelineId`, `templateId`, `maxConcurrency`, `conflictPolicy` and `requiredAssetCapabilities`; children `CatalogLaunchDLQ`, `CatalogLaunchQueue` (auto-named, KMS or SQS-managed, TLS only, 960 s visibility, 3 receives, 14-day DLQ retention), the function and the event source mapping (batch size 1, partial batch reporting, `maxConcurrency`; the restricted-partition branch is the L1 `CatalogLaunchSqsEventSource` with the `Tags` deletion override). `maxConcurrency` is an integer from 2 to 1000 or synth throws; it sets both the mapping cap and `LAUNCHER_SLOT_COUNT`. Grants: consume, send and DLQ send; one `lambda:InvokeFunction` on `IAMArn(executeWorkflowV2FunctionName).lambda`; asset table read only with a required capability. The DLQ's `AwsSolutions-SQS3` suppression names it a dead-letter queue; the IAM suppressions come from the builder's two helpers. Pinned by `infra/test/addon/assetDataCatalog/catalogLauncherConstruct.test.ts`.

## Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Configuration

This section records the `app.addons.useAssetDataCatalog` block, its module `infra/config/addon/assetDataCatalogConfig.ts` and its rules.

Nothing is recorded here yet. The task that builds the first entry adds it.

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

Nothing is recorded here yet. The task that builds the first entry adds it.
