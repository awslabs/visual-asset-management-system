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

## Documentation

This section records the add-on's pages under `docs/developer/asset-data-catalog/` and the tests that hold them.

The add-on's source folders `infra/lib/nestedStacks/addon/assetDataCatalog/`, `backend/backend/handlers/addon/assetDataCatalog/` and `backend/backend/models/addon/assetDataCatalog.py` map to `docs/developer/asset-data-catalog/`; the configuration reference section is `docs/deployment/configuration-reference.md`.

## Tests

This section records where the add-on's tests live and the invariant each pins.

The add-on (`handlers/addon/assetDataCatalog`, `models/addon/assetDataCatalog.py`) is a feature-gated family. Its row in `backend/tests/common/test_indexer_families_import_boundary.py` fails an import between it and core indexing or a search family, in either direction, and `backend/tests/handlers/addon/assetDataCatalog/test_import_boundary.py` checks that its modules and the shared envelope walker (`common/indexing/envelopeWalker.py`) import no search family.
