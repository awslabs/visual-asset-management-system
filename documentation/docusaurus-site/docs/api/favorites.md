# Favorites API

The Favorites API lets a user mark assets as favorites, remove the mark, and list their own favorites. A favorite belongs to one user. Marking an asset changes nothing for anyone else, except that the asset's favorite count (a usage metric, see [Assets](assets.md)) goes up by one.

:::info[Authorization]
All endpoints require a valid JWT token in the `Authorization` header. Each endpoint needs its API route. `PUT` and `DELETE` also need `GET` on the asset, the check the asset GET makes, and a caller who may not read the asset gets the same `404` as for a missing asset. `GET /favorites` checks `GET` on every asset it returns and leaves out the ones the caller may not read. The decision is made by the API; clients show or hide a star from what the API returns.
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

| Status | Meaning                                                                                                                                           |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `200`  | The asset is a favorite.                                                                                                                          |
| `400`  | The database or asset id is not valid.                                                                                                            |
| `403`  | The caller may not use the route.                                                                                                                 |
| `404`  | The asset does not exist, or the caller may not read it.                                                                                          |
| `409`  | The caller already holds the most favorites a user may hold (5000 by default, `app.usageMetrics.maxFavoritesPerUser`). Remove one to add another. |
| `500`  | The write failed. Nothing was changed.                                                                                                            |

## Remove a favorite

```
DELETE /database/{databaseId}/assets/{assetId}/favorite
```

Removes the asset from the caller's favorites. Repeating the call answers `200` with `changed` set to `false`. The caller can remove a favorite of an archived or deleted asset too, so a favorite the list no longer shows never keeps a place under the limit.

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

| Event                        | Effect                                                                                                |
| ---------------------------- | ----------------------------------------------------------------------------------------------------- |
| Asset archived               | The favorite stays, is left out of the list and the count, and comes back when the asset is restored. |
| Database deleted             | Its favorites stay hidden in the same way and return if the database is restored.                     |
| Asset permanently deleted    | Every user's favorite of the asset and the asset's usage counters are removed within seconds.         |
| Asset created again, same id | It starts with no favorites and no counters.                                                          |

The cleanup runs from the asset table's change stream and repeats safely. The database's favorite and usage counts drop by what the asset held; a failure between two steps can leave a database count too high until the reconcile tool recomputes it, and a count never goes below zero.
