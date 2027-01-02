---
sidebar_label: User Guide
---

# Asset Data Catalog User Guide

This page documents the Data tab, the database data catalog page and querying.

## The Data Catalog capability

An asset opts in to the catalog with the **Data Catalog** capability (`dataCatalogued`). It appears in the asset capability controls of the web app, the CLI and the MCP server while the add-on is on, with the helper text the registry carries: what it builds, which files it considers, what it produces and what removing it does.

With the add-on off, the capability is still listed by `/secure-config` with `available` false, so the web app can label a capability an asset already carries as not available in this deployment; nothing offers it for turning on.

Who may turn it on, and for which assets:

-   **The database must allow it.** No database allows the capability by default, new or existing. An administrator first adds `dataCatalogued` to the database's allowed list (edit the database in the web app, or `vamscli database update --allowed-capability dataCatalogued`); an asset then turns it on, or the administrator also adds it to the database's default list. Assets that bucket sync creates for a new folder written straight to the bucket get the database's default list: none while the list is empty, and the capability once the list holds it. The first-run steps are: allow the capability on the database, then set it on assets.
-   **The check runs when the capability is added.** The catalog honours the capability an asset stores. It does not read the database's allowed list again when it extracts or queries, so removing `dataCatalogued` from a database's allowed list stops new assets from taking it and leaves the assets that already carry it in the catalog until the capability is removed from each asset.
-   **The caller needs the reprocess route.** Adding or removing the capability on an asset needs the asset `PUT` and `POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/reprocess`. The API decides this on each call; the web app only shows a control from that answer.
-   **The asset's bucket must be eligible.** The bucket must be in the deployment's Region (Athena and Glue read table locations in that Region, so a bucket elsewhere would make every query a cross-Region read), and S3 versioning must be `Enabled`, because the catalog pins every file to an object version. The check runs only for a request that adds the capability, so an asset that already carries it is not refused on an unrelated save.
-   **The asset's location must be one the catalog can address.** The API refuses with `CAPABILITY_NOT_AVAILABLE_FOR_ASSET` when the location is not stored, is a single file, is being moved, is also the location of another asset, or is a custom location before the location index is built. The answer never says which of these applies.

## Permission templates

Two constraint templates for the add-on's routes ship in `documentation/permissionsTemplates/`. Each takes the single variable `ROLE_NAME`. Each is imported beside a core template, which supplies the Tier 2 database and asset constraints and the `web` rows; the add-on templates add only the API routes. Tier 2 still decides which databases and assets each route reaches.

| Template                     | File                               | Constraints | Grants                                                                                                                                                                                                                                                          |
| ---------------------------- | ---------------------------------- | ----------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Asset Data Catalog Read Only | `asset-data-catalog-readonly.json` | 3           | `GET` on every `/addon/data-catalog/` route; `POST` on the asset query, database query and query resolve routes; `GET` and `POST` on `/auth/loginProfile`; plus the core `bucket` read every shipped role template carries                                      |
| Asset Data Catalog User      | `asset-data-catalog-user.json`     | 4           | `GET` and `POST` on every `/addon/data-catalog/` route (queries, resolve and reprocess); `DELETE` on `/addon/data-catalog/queries/` (cancel a query); `GET` and `POST` on `/auth/loginProfile`; plus the core `bucket` read every shipped role template carries |

```bash
python tools/permissionsSetup/apply_template.py \
    --template documentation/permissionsTemplates/asset-data-catalog-user.json --role-name data-catalog-user
```

`apply_template.py` creates the role when it does not exist and then imports the constraints, so two templates applied to the same `--role-name` work in either order. `vamscli role constraint template import` imports constraints only and answers 400 `TemplateRoleNotFound` when the role does not exist, so create the role first. A role that holds a core template and an Asset Data Catalog template lists two `<role>-buckets` constraints of the same content, which changes nothing it can reach. A read-only role can run and resolve queries but cannot reprocess an asset or cancel a query. In a deployment with the add-on enabled, the seeded basic read-only role gets the same read routes.
