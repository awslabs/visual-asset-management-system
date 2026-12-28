# Favorites API

The Favorites API lets a user mark assets as favorites, remove the mark, and list their own favorites. A favorite belongs to one user. Marking an asset changes nothing for anyone else, except that the asset's favorite count (a usage metric, see [Assets](assets.md)) goes up by one.

:::info[Authorization]
All endpoints require a valid JWT token in the `Authorization` header. Each endpoint needs its API route. `PUT` also needs `GET` on the asset, the check the asset GET makes, and a caller who may not read the asset gets the same `404` as for a missing asset. `DELETE` needs no access to the asset (see below). `GET /favorites` checks `GET` on every asset it returns and leaves out the ones the caller may not read. The decision is made by the API; clients show or hide a star from what the API returns.
:::

:::info[Every route acts only for the caller]
The user is the signed-in user, taken from the token. No request field names a user, so no caller can read or change another user's favorites, administrators included.
:::

---

## Add a favorite

```
PUT /database/{databaseId}/assets/{assetId}/favorite
```

Adds the asset to the caller's favorites. Repeating the call changes nothing and answers `200` with `changed` set to `false`.

```json
{
    "databaseId": "my-database",
    "assetId": "my-asset",
    "entityType": "asset",
    "isFavorite": true,
    "changed": true,
    "message": "Favorite added"
}
```

| Status | Meaning                                                                                                                                                  |
| ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `200`  | The asset is a favorite.                                                                                                                                 |
| `400`  | The database or asset id is not valid.                                                                                                                   |
| `403`  | The caller may not use the route.                                                                                                                        |
| `404`  | The asset does not exist, or the caller may not read it.                                                                                                 |
| `409`  | The caller already holds the most favorites a user may hold (5000 by default, `app.usageMetrics.maxFavoritesPerUser`). Remove one to add another.        |
| `429`  | Many callers changed favorites at once and the write did not settle after retries. Nothing was changed. Repeat the call after the `Retry-After` seconds. |
| `500`  | The write failed. Nothing was changed.                                                                                                                   |

## Remove a favorite

```
DELETE /database/{databaseId}/assets/{assetId}/favorite
```

Removes the asset from the caller's favorites. Repeating the call answers `200` with `changed` set to `false`. It needs only the route: it deletes the caller's own row and reads nothing of the asset, so it answers the same `200` for an asset the caller can read, one they lost access to, an archived or deleted one, and an id that never existed. A favorite the list no longer shows therefore never keeps a place under the limit.

## List favorites

```
GET /favorites?databaseId={databaseId}&maxItems=100&startingToken={token}&includeMetrics=true
```

| Parameter        | Description                                                                                                  |
| ---------------- | ------------------------------------------------------------------------------------------------------------ |
| `databaseId`     | Optional. Only the favorites in this database.                                                               |
| `entityType`     | Optional. `asset` (the default and the only value accepted today). Any other value is a `400`.               |
| `maxItems`       | Optional. 1 to 100, default 100.                                                                             |
| `startingToken`  | Optional. The `NextToken` of the previous page. It is bound to the caller and to the other query parameters. |
| `includeMetrics` | Optional. `true` adds each asset's `metrics` map, the shape of `GET .../metrics`.                            |

```json
{
    "Items": [
        {
            "entityType": "asset",
            "databaseId": "my-database",
            "assetId": "my-asset",
            "assetName": "Pump housing",
            "addedAt": "2026-12-26T10:15:00.000Z"
        }
    ],
    "NextToken": "v1...."
}
```

-   Order is database id, then asset id, ascending. It is not the order the favorites were added in.
-   A favorite whose asset is archived, deleted (permanently, or because its database was deleted), or not readable by the caller is left out and never named. A page can therefore hold fewer than `maxItems` items, and can be empty while `NextToken` is present. Follow `NextToken` until it is absent.
-   A failed read answers `500`. It never answers an empty list.
-   The cost of a page follows the number of favorites, not the size of the deployment: one query and one batch read of at most 100 assets.

## What happens to favorites

| Event                        | Effect                                                                                                                                                                                                                                                                                                                                                           |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Asset archived               | The favorite stays and is left out of your list. The asset's favorite count and the database total do not change, so they keep counting it. Both come back with the asset when it is restored. The favorite keeps its place under your limit; you can still remove it (`DELETE` needs no asset), and adding the archived asset answers `404` like a missing one. |
| Database deleted             | A database with assets cannot be deleted, so its assets are archived or gone; their favorites are hidden in the same way.                                                                                                                                                                                                                                        |
| Asset permanently deleted    | Every user's favorite of the asset and the asset's usage counters are removed within seconds. The database keeps its download, upload and workflow totals; its favorite count drops.                                                                                                                                                                             |
| Asset created again, same id | It starts with no favorites and no counters.                                                                                                                                                                                                                                                                                                                     |

The cleanup runs from the asset table's change stream and repeats safely; an asset that many thousands of users favorited is cleaned in bounded runs a few seconds apart: each run removes the favorites eight at a time (about 40 seconds for 20,000 favorites, estimated at 10 to 20 milliseconds per removal, not measured on AWS), stops 20 seconds before its five-minute limit and continues where it stopped, because the rows already removed no longer appear in the index. The asset's favorite count is exact. The database's favorite count is a best-effort roll-up that the usage metrics aggregator applies in batches (it is not part of the favorite's own write), The database's download, upload and workflow counts are history: a permanent delete of an asset leaves them unchanged, as a file delete does, and only the database's favorite count drops by the favorites removed. Two things leave the database favorite count off by one until the reconcile tool recomputes it: the roll-up event could not be sent to the queue (the favorite itself is saved), and a write that was saved but answered with a service error (the call is repeated, finds the favorite already added or removed and answers success without sending an event). The reconcile tool, which a release needs, repairs both; the asset's own count, the user's count and the limit stay exact in both cases. A lost event or a failure between two steps can also leave a database count off, and a count is never shown below zero. A favorite added in the same instant the asset is permanently deleted can be left behind; the list omits it and the reconcile tool removes it. An asset created again with the same ID while the cleanup runs is not cleaned: the cleanup checks before every page that the asset is still gone, and it keeps every favorite and counter row written after the delete (the stream time of the delete is the cutoff). Old rows written in the same second as the delete, or in the few milliseconds between a page's read and its delete, can be left behind, and the reconcile tool repairs them. A database favorite count is never left below zero by a roll-up.

## Limits under heavy use

Every favorite add or remove updates the asset's own counter row together with the user's rows, so the exact favorite count of one asset is serialized on that row. Practical ceiling: a few hundred favorite changes per second on one asset (an estimate, not measured on AWS). Writes beyond it are retried for about three seconds and then answer `429` with `Retry-After`. The exact count is a deliberate choice: the count shown for an asset and the per-user limit never drift. A per-asset write rate above the ceiling is not expected for a personal preference such as a favorite.

## Switch and counts

Favorites follow `app.usageMetrics.enabled` (the `USAGEMETRICS` feature switch). With it off all three routes answer `404` and are left out of the route listings, and the tables and their rows stay. The permanent-delete cleanup is built either way, so favorites of an asset that is permanently deleted while the switch is off are removed too and never count against the per-user limit. `includeMetrics=true` returns each asset's metric counts (no actors) to any caller who holds `/favorites`, whether or not the caller holds the metrics routes.

After `app.usageMetrics.enabled` is turned off and on again, favorites of assets that were permanently deleted while it was off stay in the table: the list hides them, but they count toward their owner's limit and toward the asset's favorite count until the reconcile tool runs. Run it after turning the switch back on.
