---
sidebar_label: Favorites
title: Favorites Commands
---

# Favorites Commands

Mark assets as favorites and list them. A favorite is private to the signed-in user: these commands add, remove and list your own favorites and never another user's. See [Favorites API](../../api/favorites.md) for the rules the API applies.

The `favorites` commands need a deployment with usage metrics enabled (`app.usageMetrics.enabled`). The CLI reads this from the profile's feature switches (the `USAGEMETRICS` switch; see `vamscli features list`). Without it, each command stops before any request with a message that says so. If the switch was turned on after you signed in, run `vamscli auth login` to refresh the profile. If the profile says favorites are on but the API answers that the route is not found, the deployment has favorites turned off: the command stops with "Favorites are not available on this deployment (usage metrics is off)" and the configuration to check (`app.usageMetrics.enabled`). A missing or unreadable asset gives a different error ("Asset Not Found").

---

:::note Roles built from older permission templates
A role created from a permission template imported before this feature can mark an asset as favorite (it already holds `PUT` on the database routes) but cannot list favorites or remove one: the command stops with "Permission Denied" and names the two constraints to add, `<role>-api-routes-favorites` and `<role>-api-routes-favorite`. An administrator adds them with `vamscli role constraint create` (the examples are on the [Permissions](../../developer/permissions.md) developer page, in the note on roles built from older templates) or imports the current role template again; a grant takes effect within about a minute.
:::

## favorites add

Add an asset to your favorites. You need read access to the asset. Adding an asset that is already a favorite changes nothing and says so. At the per-user favorites limit the API refuses the add (HTTP 409) and the command exits with an error that names the limit.

```bash
vamscli favorites add [OPTIONS]
```

| Option             | Type | Required | Description              |
| ------------------ | ---- | -------- | ------------------------ |
| `-d`, `--database` | TEXT | Yes      | Database ID              |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                 |
| `--json-output`    | FLAG | No       | Output raw JSON response |

```bash
vamscli favorites add -d my-db -a my-asset
vamscli favorites add -d my-db -a my-asset --json-output
```

`--json-output` prints `databaseId`, `assetId`, `entityType`, `isFavorite`, `changed` (false when the asset already was a favorite) and `message`. An asset that does not exist and an asset you may not read give the same "not found" error.

---

## favorites remove

Remove an asset from your favorites. Removing an asset that is not a favorite changes nothing and says so. It needs no read access to the asset, so a favorite of an asset you can no longer read can always be cleared.

```bash
vamscli favorites remove [OPTIONS]
```

| Option             | Type | Required | Description              |
| ------------------ | ---- | -------- | ------------------------ |
| `-d`, `--database` | TEXT | Yes      | Database ID              |
| `-a`, `--asset`    | TEXT | Yes      | Asset ID                 |
| `--json-output`    | FLAG | No       | Output raw JSON response |

```bash
vamscli favorites remove -d my-db -a my-asset
```

---

## favorites list

List your own favorite assets, newest page first as the API returns them. A favorite of an asset you can no longer read is left out of the list. With `--include-metrics`, an item whose counters could not be read shows `Usage metrics: unavailable` in the text output; `--json-output` carries the API's answer unchanged.

```bash
vamscli favorites list [OPTIONS]
```

| Option                | Type    | Required | Description                                                                    |
| --------------------- | ------- | -------- | ------------------------------------------------------------------------------ |
| `-d`, `--database-id` | TEXT    | No       | Only favorites in this database                                                |
| `--include-metrics`   | FLAG    | No       | Add each asset's usage counters (downloads, uploads, workflow runs, favorites) |
| `--page-size`         | INTEGER | No       | Items per page, 1 to 100 (sent to the API as `maxItems`)                       |
| `--starting-token`    | TEXT    | No       | Token for manual pagination (mutually exclusive with `--auto-paginate`)        |
| `--auto-paginate`     | FLAG    | No       | Automatically fetch all items (default limit: 10,000)                          |
| `--max-items`         | INTEGER | No       | Maximum total items to fetch; applies only with `--auto-paginate`              |
| `--json-output`       | FLAG    | No       | Output raw JSON response                                                       |

```bash
vamscli favorites list
vamscli favorites list -d my-db --include-metrics
vamscli favorites list --auto-paginate --max-items 500
vamscli favorites list --starting-token "token123" --page-size 50
```

`--json-output` prints `Items` (each with `entityType`, `databaseId`, `assetId`, `assetName`, `addedAt`, and `metrics` with `--include-metrics`) and `NextToken` when more pages exist. With `--auto-paginate` it also carries `totalItems`, `autoPaginated` and `pageCount`.

---

## Related Pages

-   [Asset Commands](assets.md) (`assets metrics`)
-   [File Commands](files.md) (`file metrics`)
-   [Favorites API](../../api/favorites.md)
-   [Automation and Scripting](../automation.md)
