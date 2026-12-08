# Subscriptions

Subscriptions allow users to receive email notifications when changes occur to specific assets. When a subscribed asset is updated (for example, a new version is uploaded), each subscriber who can still open the asset receives an email notification through Amazon Simple Notification Service (Amazon SNS).

---

## How subscriptions work

Subscriptions operate through the following mechanism:

1. A user subscribes themselves to an asset. Each user subscribes and unsubscribes only themselves.
2. VAMS creates an Amazon SNS topic for the asset (if one does not already exist) and subscribes the user's email address to the topic.
3. Subscribers receive a confirmation email from Amazon SNS that they must confirm before receiving notifications.
4. When the asset changes (for example, a new version is uploaded), VAMS checks that each subscriber can still open the asset and removes any who cannot from the asset's topic. Amazon SNS then delivers the email notification to the remaining confirmed subscribers. Compliance notifications for the asset (quarantine and cascades) are checked the same way.

:::note[Who keeps receiving notifications]
A subscriber whose roles no longer let them open the asset is removed from the asset's notification topic at the next notification and receives nothing; they stay listed on the subscription. When you can open the asset again and your role can subscribe, unsubscribe and subscribe again. If your role cannot subscribe (the read-only roles can only unsubscribe), do not unsubscribe, because you could not subscribe again; ask an operator to subscribe your address to the asset's Amazon SNS topic again. You are still listed, so you receive notifications again once you confirm that subscription. Removal is by email address, unlike an unsubscribe: an address shared with a removed subscriber (for example a shared mailbox) is removed for everyone on it, and subscribing again does not bring it back while that subscriber is listed and cannot open the asset. An email address confirmed on the topic after its subscriber unsubscribed, or left from before a profile email change (subscribe again after changing it), is removed at the next notification. An email-only recipient with no VAMS user is not checked, and neither is a user who has never signed in to the web interface or with `vamscli auth login` or `vamscli auth set-override` (a VamsCLI sign-in with an API key does not count) and has never set their profile email through the API, once all of their roles are removed; such an address stops receiving notifications through the unsubscribe link in an email, or when an operator removes its subscription from the asset's Amazon SNS topic. See [Subscription permissions](../concepts/subscriptions.md#subscription-permissions).
:::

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
