# Subscriptions

Subscriptions provide email notifications when asset versions change. You can subscribe to specific assets and receive alerts when new files are uploaded, versions are created, or other significant changes occur.

## Subscription model

A subscription is made of three parts: the **event** to watch for, the **entity** to watch, and the **subscribers** to notify. The event is an asset version change, and the entity is a single asset, so one subscription monitors one asset for changes to its content.

Subscribers are named by user ID, and each user subscribes and unsubscribes only themselves. VAMS resolves a user's email address from their user profile when they subscribe, not when a notification is sent, so a user needs an email address on their profile at that moment. A later change to the profile email does not move an existing subscription: notifications keep going to the address that was subscribed.

For the field-level reference, see the [Subscriptions API](../api/subscriptions.md#create-a-subscription).

## How subscriptions work

```mermaid
sequenceDiagram
    participant U as User
    participant API as VAMS API
    participant SNS as Amazon SNS
    participant E as Email

    U->>API: Subscribe to asset
    API->>SNS: Create/update topic
    Note over API: Store subscription in DynamoDB

    Note over U: Later, asset changes...
    API->>SNS: Publish notification
    SNS->>E: Send email to subscribers
```

1. **Subscribe** -- You subscribe yourself to an asset. VAMS creates an Amazon Simple Notification Service (Amazon SNS) topic for the asset (if one does not already exist), subscribes your email address to it, and stores the subscription record. Amazon SNS sends a confirmation request to each new address and delivers nothing to it until it is confirmed.

2. **Trigger** -- When the monitored event occurs (for example, a new asset version is created or files are modified), VAMS publishes a notification to the asset's Amazon SNS topic.

3. **Notify** -- Amazon SNS delivers email notifications to all confirmed subscribed addresses.

## What a notification carries

Every notification names its asset in the subject and the body:

-   **Asset change** -- the subject is `[<asset name>] - File or Asset Changed (<version ID>)`, shortened to 99 characters, and the body gives the asset name and the asset's current version ID.
-   **Compliance** -- the asset's subscribers are also notified through its topic when the asset enters quarantine, when an automatic cascade from the asset waits for approval, and when a cascade from the asset completes (see [Compliance](compliance.md#quarantine)). The subject carries the asset name. The body carries the asset name, the database ID and the asset ID, with the schema name and up to 10 failed rules for a quarantine, or the cascade ID and counts of downstream assets for a cascade.

Each asset has its own Amazon SNS topic. VAMS creates it when the asset is created, and again when someone subscribes to an asset that has no topic. The topic is named `AssetTopic{databaseId}-{assetId}-{hash}` (see [Notification Subscriptions](../developer/backend.md#notification-subscriptions) for how the name is built). Some topics are named `AssetTopic{databaseId}-{assetId}`, without the hash, because VAMS does not rename a topic once it exists. Every topic name, and so every topic ARN, carries the database ID and the asset ID.

Amazon SNS also names the topic in the emails it sends. The subscription confirmation email carries the topic ARN, and the unsubscribe link in each notification carries the subscription ARN, which contains the topic ARN.

VAMS has no setting that turns subscription email off or leaves these values out of it. Each user subscribes only themselves, and a role without `POST` on `/subscriptions` cannot subscribe (see [Subscription routes](permissions-model.md#subscription-routes)).

### AWS GovCloud (US)

AWS guidance for Amazon SNS in AWS GovCloud (US) says that export-controlled data is not permitted in email notifications, or in topic metadata such as the topic name, the topic ARN and the subject. See [Export-controlled content](https://docs.aws.amazon.com/govcloud-us/latest/UserGuide/govcloud-sns.html#govcloud-sns-itar) in the AWS GovCloud (US) User Guide.

In VAMS, those fields carry the values listed above. A deployment whose asset names or IDs are export-controlled should not use subscriptions. Every asset's topic is also named with its database ID and asset ID, whether or not anyone subscribes to the asset.

## Managing subscriptions

You subscribe to and unsubscribe from an asset on its detail page, which also shows whether you are subscribed -- see the [Subscriptions User Guide](../user-guide/subscriptions.md) for the procedures. Each user manages only their own subscription: no user, administrators included, can subscribe, list, check, or remove another user, and a subscription's subscriber list cannot be edited or deleted as a whole.

The unsubscribe link in a notification email stops mail to that address but leaves the entry in the subscription, so the asset page still shows the user as subscribed. An entry that is not a user's ID, such as a resource account's address, cannot be removed through the subscription routes, which remove only the caller's own user ID; its confirmed address keeps receiving notifications until its owner uses that link.

The same operations are available programmatically for automation and custom integrations. See the [Subscriptions API](../api/subscriptions.md) reference.

## Subscription permissions

Subscription access is governed by the `asset` object type in the permissions model. To subscribe to, unsubscribe from, or check an asset, a user needs the subscription API route and `GET` permission on the asset itself (evaluated on the `databaseId`, `assetName`, `assetType`, and `tags` constraint fields). This ensures that users cannot subscribe to assets they are not authorized to view. Subscribing uses `POST /subscriptions` and unsubscribing uses `DELETE /unsubscribe`, so a role can hold one without the other: the read-only roles hold `DELETE /unsubscribe` but not `POST /subscriptions`, so their users can unsubscribe themselves but cannot subscribe.

## Related topics

-   [Assets](assets.md) -- the entities that subscriptions monitor
-   [Permissions Model](permissions-model.md) -- access control for subscriptions
-   [Subscriptions User Guide](../user-guide/subscriptions.md) -- step-by-step instructions for subscribing and unsubscribing
