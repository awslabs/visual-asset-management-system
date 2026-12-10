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

Nothing is recorded here yet. The task that builds the first entry adds it.

### Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Catalog launcher

This section records the queue-fed function that starts the catalog system workflow as a marked `SYSTEM_USER` call under `System-AssetDataCatalog` (`catalogLaunch.py`, `catalogLauncher.py`).

Nothing is recorded here yet. The task that builds the first entry adds it.

### Backend tests

This section records where the add-on's tests live and the invariant each pins.

The add-on (`handlers/addon/assetDataCatalog`, `models/addon/assetDataCatalog.py`) is a feature-gated family. Its row in `backend/tests/common/test_indexer_families_import_boundary.py` fails an import between it and core indexing or a search family, in either direction, and `backend/tests/handlers/addon/assetDataCatalog/test_import_boundary.py` checks that its modules and the shared envelope walker (`common/indexing/envelopeWalker.py`) import no search family.

## CDK

### Layout

This section records the add-on's files in this directory, one line each.

Nothing is recorded here yet. The task that builds the first entry adds it.

### CDK add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

-   **Configuration** (`infra/config/addon/assetDataCatalogConfig.ts`, joined into `getConfig()` through `addonConfig.ts`; the ConfigBuilder counterpart is `ConfigBuilder/addon/assetDataCatalog.ts`).
-   **Feature switch** (`ASSET_DATA_CATALOG_ADDON` in `common/addonAppFeatures.ts`, mirrored by `ADDON_FEATURE_ASSET_DATA_CATALOG`, `addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON` and `FEATURE_ASSET_DATA_CATALOG_ADDON`). `AddonBuilderNestedStack` pushes it together with the stack it advertises; until that stack exists the switch is defined and never published.

### Configuration

This section records the `app.addons.useAssetDataCatalog` block, its module `infra/config/addon/assetDataCatalogConfig.ts` and its rules.

-   `app.addons.useAssetDataCatalog`: `enabled`, `launcher.maxConcurrency`, `catalog.distributedMapMaxConcurrency`, `catalog.maxLambdaExtractFileSizeMb`, `catalog.useFargateExtractor`, `catalog.reconcileSweepIntervalHours`, and under `query` `bytesScannedCutoffPerQuery`, `maxConcurrentQueries`, `maxConcurrentQueriesPerUser`, `maxQueryRuntimeSeconds`, `resultReuseMaxAgeMinutes`, `resultsRetentionDays`, `maxAssetsPerDatabaseQuery` and `maxBytesScannedPerUserPerHour`. Interface, defaults and validation live in `infra/config/addon/assetDataCatalogConfig.ts`; `applyAssetDataCatalogDefaults()` backfills each absent object and key.
-   **On by default (owner decision 2026-12-08).** `enabled` is `true` in `config.template.commercial.json` and `config.json` and `false` in the GovCloud and EU Sovereign templates. When the block or the key is absent the code default is `true`, unless `app.govCloud.enabled` is `true` or the resolved partition is not `aws`. An operator may set `true` in a restricted partition (synth-verified only; the export-control warning stays). Precedent: `app.auditLogging.search.enabled`. The ConfigBuilder presets follow the templates through `applyAddonRestrictedPartitionDefaults()` (`ConfigBuilder/addon/index.ts`, called by `defaults.ts`).
-   **No VPC in the default configuration.** Only `catalog.useFargateExtractor` (default `false`) requires one, reported by `assetDataCatalogVpcRequiringFeatures()` as `addons.useAssetDataCatalog.catalog.useFargateExtractor`, and `getConfig()` throws without `app.useGlobalVpc.enabled`. If a later change adds a default VPC requirement, the commercial default flips to off (`assetDataCatalogConfig.test.ts`, "the default commercial configuration needs no VPC").
-   `applyAssetDataCatalogDerived()` in the ConfigBuilder module returns its input: `getConfig()` normalizes nothing in the block.
-   A user-visible change to a key updates `docs/deployment/configuration-reference.md` (the add-on's section, an allowed place in `infra/test/addon/assetDataCatalog/docs/placement.ts`) and both changelog files.

### Stack invariants

This section records the rules the add-on stack keeps, each with the test that pins it.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Catalog pipeline

This section records the catalog system pipeline the add-on stack builds from `backendPipelines/system/assetDataCatalog/`.

Nothing is recorded here yet. The task that builds the first entry adds it.

### AWS WAF

This section records the add-on's scoped rule exclusions.

Nothing is recorded here yet. The task that builds the first entry adds it.

### Resources the add-on creates

This section records the stack's resources, their removal policy and naming.

Two tables are core-placed under that exception: `DatasetCatalogStateStorageTable` and `DatasetQueryStorageTable` are created by the core storage stack in every deployment so their records survive a disable, and only this add-on's Lambda builders grant them.

Nothing else is recorded here yet. The task that builds the first entry adds it.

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
