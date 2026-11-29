# Subscriptions

Subscriptions allow users to receive email notifications when changes occur to specific assets. When a subscribed asset is updated (for example, a new version is uploaded), all subscribers receive an email notification through Amazon Simple Notification Service (Amazon SNS).

---

## How subscriptions work

Subscriptions operate through the following mechanism:

1. A user subscribes themselves to an asset. Each user subscribes and unsubscribes only themselves.
2. VAMS creates an Amazon SNS topic for the asset (if one does not already exist) and subscribes the user's email address to the topic.
3. Subscribers receive a confirmation email from Amazon SNS that they must confirm before receiving notifications.
4. When the asset changes (for example, a new version is uploaded), Amazon SNS delivers an email notification to all confirmed subscribers.

:::tip[Confirm your subscription]
After you subscribe, check your email for a confirmation message from Amazon SNS. You must confirm the subscription before you will receive notifications.
:::

---

## Subscribing to an asset

You subscribe to an asset from its detail page:

1. On the asset detail page, select the **Subscribe** button in the details pane header.
2. A confirmation message appears indicating that a subscription has been created for the **Asset Version Change** event.
3. Check your email inbox for a subscription confirmation message and confirm the subscription.

The button changes to **Subscribed** (with a bell icon) when you have an active subscription.

:::info[Subscriber email resolution]
VAMS resolves your user ID to an email address using your user profile at the time you subscribe; a later change to the profile email does not change an existing subscription. If your user ID does not have an associated email, the user ID itself is used as the email address (it must be in valid email format).
:::

---

## Unsubscribing from an asset

You unsubscribe on the asset detail page: select the **Subscribed** button, and a confirmation message appears when the unsubscription succeeds. If VAMS refuses the request, the page shows an error and the button stays **Subscribed**. If another entry on the subscription still resolves to your email address, such as another user with the same profile email, that address keeps receiving notifications after you unsubscribe, until that entry is removed or you use the unsubscribe link in a notification email.

The **Subscribe** and **Subscribed** button is unavailable, with the reason shown, when your role does not allow the request it would make: `POST /subscriptions` to subscribe, or `DELETE /unsubscribe` to unsubscribe. Both also require read access to the asset. The read-only roles can unsubscribe but cannot subscribe.

:::note[The unsubscribe link in a notification email]
The unsubscribe link in a notification email stops the mail to that address, but it leaves the subscription listed, so the asset page still shows **Subscribed**. Select **Subscribed** on the asset page to remove the subscription.
:::

:::tip[CLI alternative]
Subscription operations can also be performed via the command line, if subscription commands are available. See the [CLI Command Reference](../cli/command-reference.md) for the latest list of supported commands.
:::
