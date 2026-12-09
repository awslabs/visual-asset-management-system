# CLAUDE.md -- Asset Data Catalog add-on (CDK)

> Auto-loaded when Claude Code works within `infra/lib/nestedStacks/addon/assetDataCatalog/`. Covers the Asset Data Catalog add-on's nested stack, its Lambda builders and constructs and the add-on lane entries it contributes to the CDK app. Every rule in `infra/CLAUDE.md` applies. The Kiro mirror is `.kiro/steering/ADDON_ASSET_DATA_CATALOG.md` (root `CLAUDE.md` Rule 11).

---

## Layout

This section records the add-on's files in this directory, one line each.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Add-on lane entries

This section records each core lane file the add-on fills and the entry it adds there.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Configuration

This section records the `app.addons.useAssetDataCatalog` block, its module `infra/config/addon/assetDataCatalogConfig.ts` and its rules.

Nothing is recorded here yet. The task that builds the first entry adds it.

## Stack invariants

This section records the rules the add-on stack keeps, each with the test that pins it.

Nothing is recorded here yet. The task that builds the first entry adds it.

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
