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

3. **Notify** -- VAMS checks that each subscriber can still view the asset, then Amazon SNS delivers the email notification to the confirmed subscribed addresses (see [Subscription permissions](#subscription-permissions)).

## What a notification carries

Every notification names its asset in the subject and the body:

-   **Asset change** -- the subject is `[<asset name>] - File or Asset Changed (<version ID>)`, shortened to 99 characters, and the body gives the asset name and the asset's current version ID.
-   **Compliance** -- the asset's subscribers are also notified through its topic when the asset enters quarantine, when an automatic cascade from the asset waits for approval, and when a cascade from the asset completes (see [Compliance](compliance.md#quarantine)). The subject is `<label> <asset name> - <reason>`, for example `[QUARANTINED] Turbine Blade - compliance failure`; a name too long for 99 characters is cut and ends in `...`. The body carries the full asset name, the database ID and the asset ID, with the schema name and up to 10 failed rules for a quarantine, or the cascade ID and counts of downstream assets for a cascade.

In both subjects the asset name reads as stored, except that each run of whitespace or control characters in it (a tab, a line break, a no-break or ideographic space, U+0085, U+2028, U+2029) becomes one space: Amazon SNS refuses a subject with a line break or control character. VAMS counts the 99-character bound in UTF-16 code units, so a character outside the Basic Multilingual Plane, such as an emoji, counts as two, and shortens a subject only between whole characters.

Each asset has its own Amazon SNS topic. VAMS creates it when someone first subscribes to the asset, so an asset nobody subscribed to has no topic and creating assets does not count against the account's Amazon SNS topic quota. Topics that already exist for an asset stay. The topic is named `AssetTopic{databaseId}-{assetId}-{digest}` (see [Notification Subscriptions](../developer/backend.md#notification-subscriptions) for how the name is built). The digest is taken over the deployment, the database ID and the asset ID together, so two assets, in one deployment or in two deployments of one account and Region, never get the same topic. Every topic name, and so every topic ARN, carries the database ID and the asset ID.

VAMS does not rename a topic once it exists, and every reader uses the topic stored on the asset. Topics created by earlier releases keep their names, and some of those names collide. An administrator gives each such asset its own topic with the [asset topic separation utility](../developer/utilities/overview.md). Amazon SNS then sends each subscriber of a moved asset a new confirmation email, and the subscriber receives the asset's notifications again only after confirming.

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

Access is checked again each time a notification is sent, for asset change emails and compliance notifications alike. Each subscriber who is a VAMS user (one with a user record or an assigned role) must still be allowed to open the asset: their roles must allow `GET` on both the asset's API route (`/database/{databaseId}/assets/{assetId}`) and the asset itself, as every asset route requires. All of their assigned roles count, including roles that require MFA. A role that grants the asset but not its API route, such as the shipped `compliance-admin` and `compliance-readonly` templates, does not let its holder open the asset, so it does not keep the notifications either. A subscriber who is not allowed is removed from the asset's notification topic and receives nothing; their subscription record is kept. To receive notifications again once they can open the asset, a subscriber whose role can subscribe (`POST /subscriptions`) unsubscribes and subscribes again. A subscriber whose role cannot subscribe, such as the read-only roles, should not unsubscribe, because they could not subscribe again; instead, an operator subscribes their address to the asset's Amazon SNS topic again, and since the subscription still lists them, the check keeps them once the address is confirmed. A recipient that is an email address with no user record and no role assignment is not checked; a subscriber ID that is not an email address is always checked. If the check cannot be completed, no notification is sent for that change or compliance event.

The topic holds email addresses, not users, so the removal is by address:

-   An address that a removed subscriber shares with another subscriber, for example a shared mailbox used as two users' profile email, is removed for everyone on it. This differs from an [unsubscribe](../api/subscriptions.md#unsubscribe), which keeps an address that another entry still resolves to. While the removed subscriber stays listed and cannot open the asset, the address is removed again at every notification, so subscribing again does not bring it back for the others on it until every subscriber listed with that address can open the asset.
-   Only email endpoints are considered; an endpoint of another protocol that an operator attached to the topic (Amazon SQS, AWS Lambda, HTTPS or application) is never removed. An email endpoint on the topic that no subscriber listed on the subscription resolves to is removed at the next notification. This covers an address confirmed after its subscriber unsubscribed (a pending confirmation cannot be removed while it is pending) and an address subscribed before a profile email change; after a profile email change, subscribe again. The check is skipped while a listed subscriber has no profile email and is not an email-only recipient, since that subscriber's address cannot be told from the topic; a subscriber who is not allowed is removed either way.
-   A VAMS user is recognised by a user record or by a role assignment. VAMS writes the user record when the user first signs in to the web interface, when the user signs in with `vamscli auth login` or `vamscli auth set-override` while their profile has no email address, and when the user sets their profile email with `POST /auth/loginProfile/{userId}`. A VamsCLI sign-in with a VAMS API key does not write it. A user who has done none of these, for example one who has used the API, VamsCLI or the MCP server only with an API key, has no user record, so once all of that user's roles are removed, a subscription stored as an email address is treated as an email-only recipient and is not checked. Such an address stops receiving notifications when its owner uses the unsubscribe link in a notification email, or when an operator removes that address's subscription from the asset's Amazon SNS topic.

## Related topics

-   [Assets](assets.md) -- the entities that subscriptions monitor
-   [Permissions Model](permissions-model.md) -- access control for subscriptions
-   [Subscriptions User Guide](../user-guide/subscriptions.md) -- step-by-step instructions for subscribing and unsubscribing
