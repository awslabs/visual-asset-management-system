# Subscriptions API

The Subscriptions API manages email notification subscriptions for asset events. Each user subscribes to an asset to receive notifications when specific events occur on it, such as when a new version is created, and unsubscribes to stop them.

:::info[Authorization]
All endpoints require a valid JWT token in the `Authorization` header. Subscription endpoints enforce Casbin authorization on the associated asset, evaluated for the database in the request: each endpoint needs its API route and `GET` on the asset.
:::

:::info[Every route acts only for the caller]
The caller is the signed-in user, identified by the user ID in the request's token. Every subscription route acts only for the caller, administrators included, and no permission lets a caller subscribe, list, check, or remove another user. `POST /subscriptions` and `DELETE /unsubscribe` take exactly one subscriber, the caller's own user ID. `GET /subscriptions` and `POST /check-subscription` report only the caller's own entries. `PUT /subscriptions` and `DELETE /subscriptions` are refused for every caller.
:::

The same asset ID can exist in more than one database, so a subscription names its asset by `databaseId` and `entityId` together. Every request that names one subscription carries both.

---

## List subscriptions

Retrieves the caller's own subscriptions: each subscription whose subscribers include the caller, with `subscribers` holding only the caller's user ID. A subscription is returned only when the caller can read (`GET`) its asset.

```
GET /subscriptions
```

### Query parameters

| Parameter       | Type   | Required | Default | Description                             |
| --------------- | ------ | -------- | ------- | --------------------------------------- |
| `maxItems`      | number | No       | `10000` | Maximum number of items to return       |
| `pageSize`      | number | No       | `10000` | Number of items per page                |
| `startingToken` | string | No       | `null`  | Pagination token from previous response |

### Response

```json
{
    "message": {
        "Items": [
            {
                "eventName": "Asset Version Change",
                "entityName": "Asset",
                "entityId": "my-asset-id",
                "entityValue": "Building Model",
                "databaseId": "architecture-db",
                "subscribers": ["user@example.com"]
            }
        ],
        "NextToken": null
    }
}
```

:::note
`databaseId` is the database of the subscribed asset, stored with the subscription. The `entityValue` field contains the asset name, resolved at query time from the asset record. `subscribers` lists only the caller, whoever else the subscription names.
:::

### Error responses

| Status | Description           |
| ------ | --------------------- |
| `403`  | Not authorized        |
| `500`  | Internal server error |

---

## Create a subscription

Subscribes the caller to an event on a specific entity. If the entity has no subscription for the event, one is created; otherwise the caller is added to it.

```
POST /subscriptions
```

### Request body

| Field         | Type   | Required | Description                                                                        |
| ------------- | ------ | -------- | ---------------------------------------------------------------------------------- |
| `eventName`   | string | Yes      | Event type. Must be `Asset Version Change`.                                        |
| `entityName`  | string | Yes      | Entity type. Must be `Asset`.                                                      |
| `databaseId`  | string | Yes      | Database ID of the asset to subscribe to                                           |
| `entityId`    | string | Yes      | Asset ID to subscribe to (any ID the asset API accepts, including dots and spaces) |
| `subscribers` | array  | Yes      | Array holding exactly one value, the caller's own user ID                          |

### Request body example

```json
{
    "eventName": "Asset Version Change",
    "entityName": "Asset",
    "databaseId": "architecture-db",
    "entityId": "building-model",
    "subscribers": ["user@example.com"]
}
```

:::note[Subscriber email resolution]
VAMS subscribes the email address on the caller's user profile. If the profile has no email and the deployment uses Amazon Cognito with its Lambda functions outside the VPC, VAMS uses the `email` attribute of the caller's Amazon Cognito user, so a user created with `vamscli user cognito create` can subscribe before signing in anywhere. With every Lambda function in the VPC (`useGlobalVpc.useForAllLambdas`) this lookup is skipped, because VAMS creates no Amazon Cognito VPC endpoint. If neither has an email, the user ID itself is used when it is in email format; otherwise the request is rejected. Amazon SNS sends a confirmation request to each new address. A caller whose token carries no email claim, such as an API key, sets its profile email with [`POST /auth/loginProfile/{userId}`](authentication.md#update-user-login-profile).
:::

### Response

```json
{
    "message": "success"
}
```

### Error responses

| Status | Description                                                                                                                                                            |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Invalid fields, more than one subscriber (`Exactly one subscriber is accepted: your own user ID.`), the caller is already subscribed, or the caller has no valid email |
| `403`  | The subscriber is not the caller's own user ID (`You can only subscribe or unsubscribe your own user ID.`), or the caller may not call the route or read the asset     |
| `404`  | Asset not found                                                                                                                                                        |
| `500`  | Internal server error                                                                                                                                                  |

---

## Update a subscription

Refused for every caller, administrators included. The request is refused once the route is authorized, before its body is read.

```
PUT /subscriptions
```

### Response

```json
{
    "message": "Subscriber lists cannot be edited or deleted. Each user subscribes and unsubscribes themselves."
}
```

### Error responses

| Status | Description                                                                                                                  |
| ------ | ---------------------------------------------------------------------------------------------------------------------------- |
| `403`  | Refused for every caller (`Subscriber lists cannot be edited or deleted. Each user subscribes and unsubscribes themselves.`) |
| `500`  | Internal server error                                                                                                        |

To subscribe yourself, use [Create a subscription](#create-a-subscription); to remove yourself, use [Unsubscribe](#unsubscribe).

---

## Delete a subscription

Refused for every caller, administrators included, with the same response as [Update a subscription](#update-a-subscription). The request is refused once the route is authorized, before its body is read.

```
DELETE /subscriptions
```

### Error responses

| Status | Description                                                                                                                  |
| ------ | ---------------------------------------------------------------------------------------------------------------------------- |
| `403`  | Refused for every caller (`Subscriber lists cannot be edited or deleted. Each user subscribes and unsubscribes themselves.`) |
| `500`  | Internal server error                                                                                                        |

To remove yourself from a subscription, use [Unsubscribe](#unsubscribe).

---

## Check subscription status

Checks whether the caller is subscribed to a specific asset's version change events.

```
POST /check-subscription
```

### Request body

| Field        | Type   | Required | Description                       |
| ------------ | ------ | -------- | --------------------------------- |
| `userId`     | string | Yes      | The caller's own user ID          |
| `databaseId` | string | Yes      | Database ID of the asset to check |
| `assetId`    | string | Yes      | Asset ID to check                 |

### Request body example

```json
{
    "userId": "user@example.com",
    "databaseId": "architecture-db",
    "assetId": "building-model"
}
```

### Response (subscribed)

```json
{
    "message": "success"
}
```

### Response (not subscribed)

```json
{
    "message": "Subscription doesn't exists."
}
```

### Error responses

| Status | Description                                                                                                                                    |
| ------ | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `400`  | Missing or invalid `userId`, `databaseId` or `assetId`                                                                                         |
| `403`  | `userId` is not the caller's own user ID (`You can only check your own subscription.`), or the caller may not call the route or read the asset |
| `404`  | Asset not found                                                                                                                                |
| `500`  | Internal server error                                                                                                                          |

---

## Unsubscribe

Removes the caller's own entry from an asset's subscription and releases the caller's address on the asset's Amazon SNS topic. Other subscribers stay subscribed: an address that another entry still resolves to (another user's profile email, or an entry's own value) stays on the topic, so when two entries share one address, that address keeps receiving notifications until the last of them unsubscribes.

```
DELETE /unsubscribe
```

### Request body

| Field         | Type   | Required | Description                                               |
| ------------- | ------ | -------- | --------------------------------------------------------- |
| `eventName`   | string | Yes      | Event type                                                |
| `entityName`  | string | Yes      | Entity type                                               |
| `databaseId`  | string | Yes      | Database ID of the asset                                  |
| `entityId`    | string | Yes      | Asset ID                                                  |
| `subscribers` | array  | Yes      | Array holding exactly one value, the caller's own user ID |

### Request body example

```json
{
    "eventName": "Asset Version Change",
    "entityName": "Asset",
    "databaseId": "architecture-db",
    "entityId": "building-model",
    "subscribers": ["user@example.com"]
}
```

### Response

```json
{
    "message": "success"
}
```

### Error responses

| Status | Description                                                                                                                                                        |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `400`  | Invalid fields, more than one subscriber (`Exactly one subscriber is accepted: your own user ID.`), or the asset has no subscription for the event                 |
| `403`  | The subscriber is not the caller's own user ID (`You can only subscribe or unsubscribe your own user ID.`), or the caller may not call the route or read the asset |
| `404`  | Asset not found                                                                                                                                                    |
| `500`  | Internal server error                                                                                                                                              |

:::note
The unsubscribe link in a notification email stops mail to that address, but it leaves the entry in the subscription, so `POST /check-subscription` still reports the caller as subscribed until the caller calls `DELETE /unsubscribe`.
:::

---

## Related resources

-   [Assets API](assets.md) -- Manage the assets that subscriptions monitor
-   [Asset Versions API](asset-versions.md) -- Version change events trigger subscription notifications
-   [Authorization API](auth.md) -- Configure permissions for subscription operations
