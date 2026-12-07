/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset page's Subscribe / Subscribed toggle.
 *
 * A real subscription sends a confirmation e-mail to the signed-in user, so the default cases answer
 * `POST /check-subscription`, `POST /subscriptions` and `DELETE /unsubscribe` from the spec (as
 * `support/*Mocks.ts` do for other pages) and assert what the page sends and shows; nothing is
 * subscribed. The asset is a real scratch asset (`support/scratchData.ts`). One further case calls the
 * real API, only behind `E2E_SUBSCRIBE=1` (opt-in because of the e-mail); without it that case skips
 * with the reason.
 *
 * What the toggle offers follows the role: it is disabled, with a reason, when the API's allowed-route list
 * does not hold the route behind it. The cases read that list from the API and expect the toggle to match.
 *
 * Users: the scratch data is created and removed as the suite's signed-in user (`E2E_USERNAME` /
 * `E2E_PASSWORD`, an admin). The limited-role case signs in a second user from
 * `E2E_READONLY_USERNAME` / `E2E_READONLY_PASSWORD` (for example one with the shipped `basicReadOnly`
 * role) in its own browser context, checks the page as that user and that the API refuses its writes,
 * and skips with the reason without the variables. A scratch leftover fails the test.
 */

import { allowedApiRoutes, routeAllowed } from "./support/fixtures";
import { expect, LIMITED_ROLE_SKIP, test, uniqueSuffix } from "./support/scratchData";

interface Mock {
    posts: any[];
    deletes: any[];
    setSubscribed: (value: boolean) => void;
}

/** Answers the three subscription calls; the check call reports the state the spec holds. */
async function mockSubscriptionApi(
    page: any,
    options: { failSubscribeWith?: number } = {}
): Promise<Mock> {
    let subscribed = false;
    const mock: Mock = { posts: [], deletes: [], setSubscribed: (v) => (subscribed = v) };
    await page.route(/\/check-subscription$/, (route: any) =>
        route.fulfill({ status: 200, json: { message: subscribed ? "success" : "not subscribed" } })
    );
    await page.route(/\/subscriptions$/, (route: any) => {
        if (route.request().method() !== "POST") return route.fallback();
        mock.posts.push(route.request().postDataJSON());
        if (options.failSubscribeWith) {
            return route.fulfill({
                status: options.failSubscribeWith,
                json: { message: "e2e: refused" },
            });
        }
        subscribed = true;
        return route.fulfill({ status: 200, json: { message: "success" } });
    });
    await page.route(/\/unsubscribe$/, (route: any) => {
        if (route.request().method() !== "DELETE") return route.fallback();
        mock.deletes.push(route.request().postDataJSON());
        subscribed = false;
        return route.fulfill({ status: 200, json: { message: "success" } });
    });
    return mock;
}

async function openAsset(page: any, databaseId: string, assetId: string): Promise<void> {
    await page.goto(`/#/databases/${databaseId}/assets/${assetId}`, {
        waitUntil: "domcontentloaded",
    });
    await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({ timeout: 60_000 });
}

const toggle = (page: any) => page.getByRole("button", { name: /^(Subscribe|Subscribed)$/ });

test.describe("Asset subscription toggle", () => {
    test("subscribes and unsubscribes with the body the API expects", async ({ page, scratch }) => {
        const routes = await allowedApiRoutes(page);
        test.skip(!routes, "The role's allowed routes could not be read");
        const assetId = await scratch.createAsset(`e2e-sub-${uniqueSuffix()}`);
        const mock = await mockSubscriptionApi(page);
        await openAsset(page, scratch.databaseId, assetId);

        const button = toggle(page);
        await expect(button).toHaveText("Subscribe", { timeout: 30_000 });
        if (!routeAllowed(routes!, "POST", "/subscriptions")) {
            // The role may not subscribe: the control says so and sends nothing.
            await expect(button).toBeDisabled();
            expect(mock.posts).toHaveLength(0);
            return;
        }
        await expect(button).toBeEnabled();

        await button.click();
        await expect(page.getByText(/successfully signed up for receiving updates/i)).toBeVisible();
        await expect(toggle(page)).toHaveText("Subscribed");
        expect(mock.posts).toHaveLength(1);
        expect(mock.posts[0]).toMatchObject({
            eventName: "Asset Version Change",
            entityName: "Asset",
            entityId: assetId,
            databaseId: scratch.databaseId,
        });
        expect(mock.posts[0].subscribers).toHaveLength(1);

        // A reload asks the API again and shows the state it answers.
        await page.reload({ waitUntil: "domcontentloaded" });
        await expect(toggle(page)).toHaveText("Subscribed", { timeout: 30_000 });

        if (!routeAllowed(routes!, "DELETE", "/unsubscribe")) {
            await expect(toggle(page)).toBeDisabled();
            return;
        }
        await toggle(page).click();
        await expect(page.getByText(/successfully unsubscribed/i)).toBeVisible();
        await expect(toggle(page)).toHaveText("Subscribe");
        expect(mock.deletes).toHaveLength(1);
        expect(mock.deletes[0]).toMatchObject({
            entityId: assetId,
            databaseId: scratch.databaseId,
        });
        expect(mock.deletes[0].subscribers).toEqual(mock.posts[0].subscribers);
    });

    test("a refused subscribe says so and leaves the toggle on Subscribe", async ({
        page,
        scratch,
    }) => {
        const routes = await allowedApiRoutes(page);
        test.skip(
            !routes || !routeAllowed(routes, "POST", "/subscriptions"),
            "Role may not subscribe"
        );
        const assetId = await scratch.createAsset(`e2e-sub-${uniqueSuffix()}`);
        const mock = await mockSubscriptionApi(page, { failSubscribeWith: 400 });
        await openAsset(page, scratch.databaseId, assetId);
        await expect(toggle(page)).toHaveText("Subscribe", { timeout: 30_000 });
        await toggle(page).click();
        await expect(page.getByText(/Failed to subscribe/i)).toBeVisible();
        await expect(toggle(page)).toHaveText("Subscribe");
        expect(mock.posts).toHaveLength(1);
    });

    test("an archived asset offers no subscription call", async ({ page, scratch }) => {
        const assetId = await scratch.createAsset(`e2e-sub-${uniqueSuffix()}`);
        const archived = await scratch.api.del(
            `/database/${scratch.databaseId}/assets/${assetId}/archiveAsset`,
            { confirmArchive: true, reason: "e2e archived subscription" }
        );
        test.skip(archived.status >= 400, `The asset could not be archived (${archived.status})`);
        const mock = await mockSubscriptionApi(page);
        const checks: string[] = [];
        page.on("request", (r) => {
            if (/\/check-subscription$/.test(r.url())) checks.push(r.url());
        });
        await openAsset(page, scratch.databaseId, assetId);
        await expect(page.getByText(/is archived/i).first()).toBeVisible({ timeout: 60_000 });
        await expect(toggle(page)).toHaveCount(0);
        expect(checks, "check-subscription for an archived asset").toHaveLength(0);
        expect(mock.posts).toHaveLength(0);
    });

    test("subscribes and unsubscribes against the real API", async ({ page, scratch }) => {
        test.skip(
            process.env.E2E_SUBSCRIBE !== "1",
            "Set E2E_SUBSCRIBE=1 to subscribe for real (it sends a confirmation e-mail)"
        );
        const routes = await allowedApiRoutes(page);
        test.skip(
            !routes ||
                !routeAllowed(routes, "POST", "/subscriptions") ||
                !routeAllowed(routes, "DELETE", "/unsubscribe"),
            "Role may not subscribe and unsubscribe"
        );
        const assetId = await scratch.createAsset(`e2e-sub-${uniqueSuffix()}`);
        const checkBody = page.waitForRequest(/\/check-subscription$/);
        await openAsset(page, scratch.databaseId, assetId);
        const check = (await checkBody).postDataJSON();
        const body = {
            eventName: "Asset Version Change",
            entityName: "Asset",
            entityId: assetId,
            databaseId: scratch.databaseId,
            subscribers: [check.userId],
        };
        scratch.onCleanup("unsubscribe", () => scratch.api.del("/unsubscribe", body));

        await expect(toggle(page)).toHaveText("Subscribe", { timeout: 30_000 });
        await toggle(page).click();
        await expect(toggle(page)).toHaveText("Subscribed", { timeout: 30_000 });
        const state = await scratch.api.post("/check-subscription", {
            userId: check.userId,
            assetId,
            databaseId: scratch.databaseId,
        });
        expect(state.body?.message).toBe("success");

        await toggle(page).click();
        await expect(toggle(page)).toHaveText("Subscribe", { timeout: 30_000 });
        const after = await scratch.api.post("/check-subscription", {
            userId: check.userId,
            assetId,
            databaseId: scratch.databaseId,
        });
        expect(after.body?.message).not.toBe("success");
    });
});

test.describe("Asset subscription toggle — limited role", () => {
    test("a limited role gets a disabled toggle with the reason, and the API refuses", async ({
        scratch,
        limited,
    }) => {
        test.skip(!limited, LIMITED_ROLE_SKIP);
        test.skip(
            routeAllowed(limited!.routes, "POST", "/subscriptions"),
            "The limited role may subscribe, so there is no denial to check"
        );
        const assetId = await scratch.createAsset(`e2e-sub-${uniqueSuffix()}`);
        const page = limited!.page;
        const posts: string[] = [];
        page.on("request", (r) => {
            if (r.method() === "POST" && /\/subscriptions$/.test(r.url())) posts.push(r.url());
        });
        await openAsset(page, scratch.databaseId, assetId);
        // The disabled button carries its reason in its accessible text.
        const button = page.getByRole("button", { name: /^Subscribe/ });
        await expect(button).toContainText("Your role cannot subscribe to notifications.", {
            timeout: 30_000,
        });
        await expect(button).toHaveAttribute("aria-disabled", "true");
        await button.click({ force: true });
        expect(posts).toHaveLength(0);

        const res = await limited!.api.post("/subscriptions", {
            eventName: "Asset Version Change",
            entityName: "Asset",
            entityId: assetId,
            databaseId: scratch.databaseId,
            subscribers: [process.env.E2E_READONLY_USERNAME],
        });
        expect(res.status).toBe(403);
    });
});
