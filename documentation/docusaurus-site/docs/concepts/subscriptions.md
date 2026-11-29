# Subscriptions

Subscriptions provide email notifications when asset versions change. You can subscribe to specific assets and receive alerts when new files are uploaded, versions are created, or other significant changes occur.

## Subscription model

A subscription is made of three parts: the **event** to watch for, the **entity** to watch, and the **subscribers** to notify. The event is an asset version change, and the entity is a single asset, so one subscription monitors one asset for changes to its content.

Subscribers are named by user ID. VAMS resolves each subscriber's email address from their user profile when the subscriber is added to the subscription (on create or update), not when a notification is sent, so a subscriber needs an email address on their profile at that moment. A later change to the profile email does not move an existing subscription: notifications keep going to the address that was subscribed.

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

1. **Subscribe** -- You choose an asset and name the subscribers to notify, by user ID (or by email address for a recipient without a user account). VAMS creates an Amazon Simple Notification Service (Amazon SNS) topic for the asset (if one does not already exist) and stores the subscription record.

2. **Trigger** -- When the monitored event occurs (for example, a new asset version is created or files are modified), VAMS publishes a notification to the asset's Amazon SNS topic.

3. **Notify** -- VAMS checks that each subscriber can still view the asset, then Amazon SNS delivers the email notification to the subscribed addresses (see [Subscription permissions](#subscription-permissions)).

## Managing subscriptions

You can create a subscription, review the subscriptions you have access to, change the subscribers on an existing subscription, check whether an asset is already monitored, and unsubscribe. Each of these is available from the web interface -- see the [Subscriptions User Guide](../user-guide/subscriptions.md) for the procedures.

The same operations are available programmatically for automation and custom integrations. See the [Subscriptions API](../api/subscriptions.md) reference.

## Subscription permissions

Subscription access is governed by the `asset` object type in the permissions model. To manage subscriptions for an asset, a user must have the appropriate permissions on the asset itself (including `databaseId`, `assetName`, `assetType`, and `tags` constraint fields). This ensures that users cannot subscribe to assets they are not authorized to view.

Access is checked again each time a notification is sent. Each subscriber who is a VAMS user (one with a user record or an assigned role) must still be allowed to view the asset, with all of their assigned roles counted, including roles that require MFA. A subscriber who is not allowed is removed from the asset's notification topic and receives nothing; their subscription record is kept. As when a subscriber is removed from a subscription, an address that was subscribed before a profile email change is not matched. A recipient that is an email address with no VAMS user is not checked. If the check cannot be completed, no notification is sent for that change. To receive notifications again once they can view the asset, the subscriber unsubscribes and subscribes again.

## Related topics

-   [Assets](assets.md) -- the entities that subscriptions monitor
-   [Permissions Model](permissions-model.md) -- access control for subscription management
-   [Subscriptions User Guide](../user-guide/subscriptions.md) -- step-by-step subscription management instructions
