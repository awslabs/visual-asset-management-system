---
sidebar_label: Catalog existing data
---

# Enable the Data Catalog over Existing Data

After an upgrade, or after the add-on is turned on in a deployment that already holds assets, nothing is catalogued yet. No database allows the `dataCatalogued` capability until an administrator adds it, and no existing asset carries it. This page turns the capability on for the assets a deployment already holds.

The first-run steps for any database are:

1. Allow the capability on the database: edit the database in the web app and add **Data Catalog** to its allowed capabilities, or run `vamscli database update -d <databaseId> --allowed-capability dataCatalogued` (name every capability the database should keep allowing; the list replaces the stored one).
2. Set the capability on assets: on one asset, edit it in the web app or run `vamscli assets update <assetId> -d <databaseId> --capability dataCatalogued`. For every asset of a database, use the script below.
3. Optionally add it to the database's default list (`--default-capability dataCatalogued`), so each new asset gets it.

Each asset that gets the capability starts a catalog run, so turning it on for many assets at once queues many runs.

## Turn it on for every asset of a database

The script `infra/deploymentDataMigration/v2.7_to_v2.8/upgrade/enable_asset_capability.py` sets a capability on every live asset of the databases you name. It uses `vamscli` and the VAMS API, so the API checks each asset as it checks an edit in the web app: the capability must be available, the database must allow it, the asset must be eligible (bucket in the deployment's Region with versioning on, a folder location), and your role must be allowed the capability's route. Archived assets are left out.

Prerequisites: `vamscli` set up and logged in with a role that may update the databases and assets, and set the capability (an administrator role does).

```bash
cd infra/deploymentDataMigration/v2.7_to_v2.8/upgrade

# 1. Dry run: lists every change and writes nothing
python enable_asset_capability.py --capability dataCatalogued --database-id <databaseId>

# 2. Real run; --allow-on-database also adds the capability to the database's allowed list when it is missing
python enable_asset_capability.py --capability dataCatalogued --database-id <databaseId> --allow-on-database --execute
```

-   **One or more databases.** Repeat `--database-id` for each database.
-   **Allowed list.** Without `--allow-on-database`, a database that does not allow the capability is reported and skipped. With it, the capability is added to the allowed list and the other allowed ids are kept; the default list is not changed.
-   **Pace.** `--max-per-minute` (default 30) spaces the asset updates, so the catalog runs they start reach the workflow queue gradually. Lower it for a large database on a deployment that also runs other workflows.
-   **Read pace.** `--max-reads-per-minute` (default 120) spaces the asset list pages and asset reads, in a dry run too, so a dry run over a large database does not flood the API.
-   **What the dry run proves.** It proves the plan: which databases would be allowed, which assets would change, and which are left out because the asset read shows no stored folder location (listed as not eligible). It does not prove that each update will be accepted. The API decides the bucket Region, bucket versioning and the capability's own location checks only when the update is made, so an asset the dry run lists can still be refused on `--execute` and is then counted as failed with the API's reason. Check the failed list after a real run and fix those assets (or their buckets) before running the script again.
-   **Concurrent edits.** The script reads each asset's capabilities just before its update, but the read and the update are separate calls, so an edit made in between is overwritten. The database allowed list is replaced the same way. Run the script while no one edits the capabilities of the assets in scope.
-   **Safe re-run.** An asset that already holds the capability is skipped, and each asset's current capabilities are read just before its update and kept. Run the script again after a partial run; it continues where it stopped.
-   **Result.** Each change and each failure is printed with its reason, then a count of changed, skipped, not eligible and failed assets. The exit code is 0 when nothing failed, 1 when an asset failed, and 2 when a database or asset list could not be read.

Follow the runs with `vamscli execution list` or the Executions page, and each asset's catalog with its **Data Catalog** tab.
