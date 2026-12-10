/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { expect, Locator, Page, test } from "@playwright/test";
import { isLiveTopLevelFile } from "./treePaths";

/**
 * Reusable Playwright harness for the VAMS orchestration UI.
 *
 * Environment-agnostic by design: nothing here assumes a particular pipeline, workflow, or
 * execution exists. Helpers either work against whatever the environment happens to contain, or
 * skip the test when a precondition is genuinely absent. That makes the specs built on this
 * harness safe to run against any sandbox — empty, freshly seeded, or long-lived.
 *
 * The selector helpers are the durable value here: they encode where the app's controls actually
 * live, which is what breaks when markup changes.
 */

/** Orchestration pages are scoped under `.orchestration-root`; the global nav also has a Search. */
export function orchestrationRoot(page: Page): Locator {
    return page.locator(".orchestration-root");
}

/** The orchestration filter-bar search input, found by its label (not its placeholder); NOT the global search. */
export function searchBox(page: Page): Locator {
    return orchestrationRoot(page).getByLabel("Search", { exact: true }).first();
}

/** A native <select> facet, e.g. "Status", "Execution Type", "Database", "Group by". */
export function facet(page: Page, label: string): Locator {
    return page.getByLabel(label, { exact: true });
}

/** Rows currently rendered in the page's data table. */
export function tableRows(page: Page): Locator {
    return page.locator("table tbody tr");
}

/** The execute dialog's step rail — one navigation landmark, present on every step of the dialog. */
export function wizardRail(page: Page): Locator {
    return page.getByRole("navigation", { name: "Execution steps" });
}

/**
 * Navigate to an orchestration page and wait for it to finish its first load. Waits on the page's
 * own heading — never on specific data — so an empty environment is a valid state.
 */
export async function gotoOrchestration(
    page: Page,
    route: "pipelines" | "workflows" | "executions",
    heading: RegExp | string
): Promise<void> {
    // Leave the previous page first (see gotoEdh): a deep link from a fresh document.
    await page.goto("about:blank");
    await page.goto(`/#/${route}/`, { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: heading, level: 1 })).toBeVisible({
        timeout: 60_000,
    });
    // The list issues its first request after mount; settle before asserting on content.
    await page.waitForLoadState("networkidle").catch(() => undefined);
}

/** The deployment's feature list: the same reader as `featureSwitches`, under its older name. */
export async function cachedFeaturesEnabled(page: Page): Promise<string[]> {
    return featureSwitches(page);
}

/**
 * The id of the first card in a card list (pipelines / workflows), or null when the environment has
 * none. Cards expose an "Actions for {id}" button, which is the stable way to read their identity.
 */
export async function firstCardId(page: Page): Promise<string | null> {
    const actions = page.getByRole("button", { name: /Actions for/i }).first();
    if ((await actions.count()) === 0) return null;
    const label = (await actions.getAttribute("aria-label")) || "";
    const m = label.match(/Actions for\s+(.+)$/i);
    return m ? m[1].trim() : null;
}

/**
 * The tooltip of the "System" badge a system pipeline or workflow card carries (PipelinesPage /
 * WorkflowsPage). A system record is read-only except `enabled`: its menu offers View instead of
 * Edit, and Archive stays listed but disabled with its reason.
 */
export const SYSTEM_RECORD_BADGE_TITLE = "Shipped with the deployment; read-only except Enabled";

/** One card of a pipeline or workflow list: the name its "Actions for" button carries, and whether
 * it is a system record. */
export interface CardSummary {
    name: string;
    system: boolean;
    /** The card's database, from its "Pipeline Database:" or "Workflow Database:" line. */
    databaseId?: string;
}

/** The cards the list shows (its first page), in order, each marked system or not by its badge. */
export async function cardSummaries(page: Page): Promise<CardSummary[]> {
    const actions = page.getByRole("button", { name: /Actions for/i });
    const cards: CardSummary[] = [];
    for (const action of await actions.all()) {
        const label = (await action.getAttribute("aria-label")) || "";
        const m = label.match(/Actions for\s+(.+)$/i);
        if (!m) continue;
        const card = action.locator("xpath=ancestor::div[contains(@class,'orch-outline')][1]");
        const system = (await card.locator(`[title="${SYSTEM_RECORD_BADGE_TITLE}"]`).count()) > 0;
        // The card's metadata line holds inline spans whose innerText runs together
        // ("Pipeline Database: GLOBALCategory: …"), so read the database span on its own.
        const databaseSpan = card
            .locator("span")
            .filter({ hasText: /^(?:Pipeline|Workflow) Database:/ })
            .first();
        const databaseText = (await databaseSpan.count()) ? await databaseSpan.innerText() : "";
        const database = databaseText.match(/Database:\s*(\S+)\s*$/);
        cards.push({ name: m[1].trim(), system, databaseId: database?.[1] });
    }
    return cards;
}

/** The database of the card whose actions button is "Actions for {name}", or undefined. */
export async function cardDatabaseId(page: Page, name: string): Promise<string | undefined> {
    return (await cardSummaries(page)).find((card) => card.name === name)?.databaseId;
}

/**
 * The name of the first card that is (or is not) a system record, or null when the list has none.
 * A spec about Edit or Archive picks an ordinary card; a system record offers neither.
 */
export async function firstCardName(
    page: Page,
    { system }: { system: boolean }
): Promise<string | null> {
    return (await cardSummaries(page)).find((card) => card.system === system)?.name ?? null;
}

/** One API route the signed-in role may call: the shape `GET /auth/routes/api/allowed` answers. */
export interface AllowedApiRoute {
    path: string;
    methods: string[];
}

/**
 * The API routes the signed-in role may call, from `GET /auth/routes/api/allowed` — the same list the
 * app's own permission check (`useAllowedRoutes`) reads to show or hide an action, so a spec expects
 * an action exactly when the API allows it to this role. Pass the `scope` the page reads with: the
 * asset page and its tabs read the listing for their database and asset, the pipeline, template,
 * workflow and trigger pages and a database's assets list for their database, and a Pipelines or
 * Workflows card for the card's own database (`cardDatabaseId`). Null without an API context or when
 * the call fails.
 */
export async function allowedApiRoutes(
    page: Page,
    scope?: { databaseId?: string | null; assetId?: string | null }
): Promise<AllowedApiRoute[] | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const params = new URLSearchParams();
    if (scope?.databaseId) {
        params.set("databaseId", scope.databaseId);
        if (scope.assetId) params.set("assetId", scope.assetId);
    }
    const query = params.toString() ? `?${params.toString()}` : "";
    const response = await page.request.get(`${ctx.base}/auth/routes/api/allowed${query}`, {
        headers: { Authorization: `Bearer ${ctx.token}` },
    });
    if (!response.ok()) return null;
    const body = await response.json().catch(() => null);
    const routes = (body?.message ?? body)?.routes;
    return Array.isArray(routes) ? (routes as AllowedApiRoute[]) : null;
}

/**
 * Whether `routes` allows `method` on `pathTemplate`, matched as the app matches them
 * (`useAllowedRoutes.pathsMatch`): segment by segment, a `{param}` in a granted route matching any
 * segment, and a `{param}` in the queried template matching only a granted `{param}`.
 */
export function routeAllowed(
    routes: AllowedApiRoute[],
    method: string,
    pathTemplate: string
): boolean {
    const wanted = pathTemplate.split("/");
    return routes.some((route) => {
        if (!route.methods.map((m) => m.toUpperCase()).includes(method.toUpperCase())) return false;
        const granted = route.path.split("/");
        return (
            granted.length === wanted.length &&
            granted.every(
                (segment, i) =>
                    (segment.startsWith("{") && segment.endsWith("}")) || segment === wanted[i]
            )
        );
    });
}

/** The heading of the panel the app renders instead of a page the signed-in role may not open. */
export const NO_ACCESS_HEADING = "You do not have access to this page";

/**
 * Load `route` (a `/#/...` hash route) as a new document, so the app reads the route at start.
 *
 * Changing only the hash of a page whose app is still starting — `cachedFeaturesEnabled`,
 * `featuresEnabled` and `apiContext` load `/` first when the page has no URL yet — can leave it on
 * Home with the new hash in the address bar: the hash change lands while the app shell is mounting
 * and the router never renders it (seen on most attempts on a test deployment, D135). Loading
 * `about:blank` first makes the route a fresh load, as `openViewerFile` does for the file route.
 */
export async function gotoFresh(page: Page, route: string): Promise<void> {
    await page.goto("about:blank");
    await page.goto(route, { waitUntil: "domcontentloaded" });
}

/**
 * Wait until a page shows its heading or the app's "no access" panel, and say which: true when the
 * role may open the page. A spec skips with the reason on false rather than waiting for a heading the
 * role never sees.
 */
export async function pageAllowed(page: Page, heading: RegExp | string): Promise<boolean> {
    const shown = page.getByRole("heading", { name: heading }).first();
    const denied = page.getByText(NO_ACCESS_HEADING, { exact: true }).first();
    await expect(shown.or(denied)).toBeVisible({ timeout: 30_000 });
    return !(await denied.isVisible());
}

/**
 * Open a card's actions menu, filtering the list down to it first so a server-paginated list
 * (pageSize 50) does not hide the target. Returns the menu items locator.
 */
export async function openCardMenu(page: Page, cardId: string): Promise<Locator> {
    await searchBox(page).fill(cardId);
    await expect(page.getByText(cardId, { exact: false }).first()).toBeVisible({ timeout: 45_000 });
    const card = page
        .locator("div", { hasText: cardId })
        .filter({ has: page.getByRole("button", { name: /Actions for/i }) })
        .last();
    await card.scrollIntoViewIfNeeded();
    await card.getByRole("button", { name: /Actions for/i }).click();
    return page.getByRole("menuitem");
}

/**
 * The floating surface a menu item belongs to, reached from the item rather than from `[role="menu"]`.
 *
 * A page carries a dozen or more zero-size Cloudscape `<ul role="menu">` option lists (every closed
 * Select/ButtonDropdown keeps one in the DOM), and they precede the portalled Radix menu in document
 * order — so `page.locator('[role="menu"]').first()` resolves to a hidden one with a transparent
 * background. Walking up from a visible item picks the surface that is actually open.
 */
export function menuSurface(items: Locator): Locator {
    return items.first().locator('xpath=ancestor::*[@role="menu"][1]');
}

/**
 * The value cell of a label/value row in a detail or quick-view panel. Rows render the label and its
 * value as adjacent spans, so the value is the label's next sibling — scoping to it keeps an assertion
 * about one field from matching text anywhere else on the page.
 */
export function rowValue(page: Page, label: string): Locator {
    return page.getByText(label, { exact: true }).first().locator("xpath=following-sibling::*[1]");
}

/** Collect uncaught page errors for the duration of a test (crash-regression assertions). */
export function collectPageErrors(page: Page): string[] {
    const errors: string[] = [];
    page.on("pageerror", (e) => errors.push(e.message));
    return errors;
}

/**
 * Assert a table either has rows or shows its empty state — never that specific data exists. Use
 * this to prove a page renders in ANY environment. `emptyState` is the page's own empty-state copy
 * when it does not read "No … found".
 */
export async function expectTableRendered(
    page: Page,
    emptyState: RegExp = /no .*found/i
): Promise<number> {
    const rows = tableRows(page);
    await expect
        .poll(
            async () => (await rows.count()) > 0 || (await page.getByText(emptyState).count()) > 0,
            {
                timeout: 60_000,
            }
        )
        .toBe(true);
    return rows.count();
}

// ---------------------------------------------------------------------------------------------
// Search page
// ---------------------------------------------------------------------------------------------

/**
 * The feature switches the app cached from /api/secure-config after login. Reading them from the
 * app's own cache lets a spec assert what the deployment implies instead of assuming a fixture.
 * `null` when nothing is cached yet; `[]` when the cache holds a config with no switches.
 */
export async function readFeaturesEnabled(page: Page): Promise<string[] | null> {
    return page.evaluate(() => {
        const raw = window.localStorage.getItem("vams_cache_config");
        if (!raw) return null;
        const config = JSON.parse(raw);
        const value = config?.featuresEnabled;
        if (Array.isArray(value)) return value.filter((v: unknown) => typeof v === "string");
        if (typeof value === "string") {
            return value
                .split(",")
                .map((v: string) => v.trim())
                .filter(Boolean);
        }
        return [];
    });
}

/**
 * The search page's view switch in its title row: a Cloudscape SegmentedControl, so a `toolbar`
 * named by its label holding one `aria-pressed` button per view. Exact, because the results'
 * "Result view" toolbar contains the same word. Absent when only one view is available.
 */
export function searchViewSwitch(page: Page): Locator {
    return page.getByRole("toolbar", { name: "Page view", exact: true });
}

/** One view's segment in the view switch, by its label (`Search`, or `/list$/i` for the asset list). */
export function searchViewSegment(page: Page, name: string | RegExp): Locator {
    return searchViewSwitch(page).getByRole("button", {
        name,
        ...(typeof name === "string" ? { exact: true } : {}),
    });
}

/**
 * The result-count badge beside the search page h1: "23 results", "1 result", or "9+ results" when
 * the count is a minimum. Matches any count, with or without the "+", so an absence check catches
 * both; assert what it says with `searchCountBadgeText`.
 */
export function searchCountBadge(page: Page): Locator {
    return page.getByText(/^\d[\d,]*\+? results?$/);
}

/**
 * The badge text for a search answer's total: the count, a "+" only when the route reports the
 * total as a minimum (`hits.total.relation` "gte"), and "result" for exactly one. Anything else is
 * an exact count and must read as one.
 */
export function searchCountBadgeText(total: { value: number; relation?: string }): string {
    const minimum = total.relation === "gte";
    const noun = total.value === 1 && !minimum ? "result" : "results";
    return `${total.value.toLocaleString()}${minimum ? "+" : ""} ${noun}`;
}

/**
 * The Search view's Search notice: a dismissible Alert above the results holding the rare
 * natural-language warnings, one line each, in the page's own words. Absent for an answer without
 * one (the two window-full codes are stated under the results instead), for a keyword answer, and
 * once dismissed for the answer on screen. It is in the page, never a toast.
 */
export function searchNotice(page: Page): Locator {
    return page.getByTestId("search-notice");
}

/**
 * The search page h1, shared by every view: `<Assets> and Files`, or `<Assets> for <databaseId>` on
 * a database route. Matched on its tail so a deployment's asset synonym does not matter.
 */
export function searchPageHeading(page: Page, databaseId?: string): Locator {
    const tail = databaseId
        ? ` for ${databaseId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}$`
        : " and Files$";
    return page.getByRole("heading", { level: 1, name: new RegExp(tail) });
}

/**
 * Navigate to the search page — optionally database-locked and optionally straight to a view
 * (`?tab=`) — and wait for its h1 and the active view's body. Waits on structure, never on data:
 * the title row renders before the view's chunk loads, so the wait ends on the body's first
 * searchbox (the Search view's query box, or the asset list table's filter).
 */
export async function gotoSearch(
    page: Page,
    options: { databaseId?: string; tab?: string } = {}
): Promise<void> {
    const path = options.databaseId ? `/#/databases/${options.databaseId}/assets/` : "/#/assets/";
    const query = options.tab ? `?tab=${encodeURIComponent(options.tab)}` : "";
    await page.goto(`${path}${query}`, { waitUntil: "domcontentloaded" });
    await expect(searchPageHeading(page, options.databaseId)).toBeVisible({ timeout: 60_000 });
    await expect(page.getByRole("searchbox").first()).toBeVisible({ timeout: 60_000 });
    await page.waitForLoadState("networkidle").catch(() => undefined);
}

/**
 * Assert the active search view rendered rows or one of its empty states — the search table's
 * "No matches", its idle natural-language state ("Describe what you are looking for"), or the asset
 * list's "No assets to display." — never that specific data exists. `expectTableRendered`'s
 * `/no .*found/i` matches none of them, which is why this exists.
 */
export async function expectSearchRendered(page: Page): Promise<number> {
    const rows = tableRows(page);
    await expect
        .poll(
            async () =>
                (await rows.count()) > 0 ||
                (await page.getByText(/No matches/).count()) > 0 ||
                (await page
                    .getByText("Describe what you are looking for", { exact: true })
                    .count()) > 0 ||
                (await page.getByText(/^No .+ to display\.$/).count()) > 0,
            { timeout: 60_000 }
        )
        .toBe(true);
    return rows.count();
}

// ---------------------------------------------------------------------------------------------
// Responsive layout
// ---------------------------------------------------------------------------------------------

/** The widths the layout specs check: a phone, a tablet, and two common laptop widths. */
export const VIEWPORTS = {
    phone: { width: 390, height: 844 },
    tablet: { width: 768, height: 1024 },
    laptop: { width: 1280, height: 800 },
    desktop: { width: 1440, height: 900 },
} as const;

/**
 * How far the document is wider than its viewport, in pixels (0 when it fits). `clientWidth`
 * excludes a vertical scrollbar, so a page that only scrolls vertically reads 0.
 */
export async function pageOverflowX(page: Page): Promise<number> {
    return page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
}

/**
 * Assert the page does not scroll sideways. The failure message names the widest element so a
 * regression points at its cause rather than at the page.
 */
export async function expectNoPageOverflowX(page: Page, where: string): Promise<void> {
    const overflow = await pageOverflowX(page);
    if (overflow > 0) {
        const widest = await page.evaluate(() => {
            const limit = document.documentElement.clientWidth;
            let found = "";
            let right = limit;
            document.querySelectorAll("body *").forEach((el) => {
                const r = el.getBoundingClientRect();
                if (r.right > right + 0.5 && r.width > 0) {
                    right = r.right;
                    const cls = typeof el.className === "string" ? el.className : "";
                    found = `${el.tagName.toLowerCase()}.${cls.split(/\s+/).slice(0, 4).join(".")}`;
                }
            });
            return `${found} ends at ${Math.round(right)}px`;
        });
        expect(
            overflow,
            `${where}: page is ${overflow}px wider than the viewport (${widest})`
        ).toBe(0);
    }
}

/** Scroll a control into view and assert it then lies fully inside the viewport. */
export async function expectReachable(target: Locator, what: string): Promise<void> {
    await target.scrollIntoViewIfNeeded();
    const box = await target.boundingBox();
    const viewport = target.page().viewportSize();
    expect(box, `${what} has no box`).not.toBeNull();
    expect(viewport).not.toBeNull();
    expect(box!.x, `${what} starts left of the viewport`).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width, `${what} ends right of the viewport`).toBeLessThanOrEqual(
        viewport!.width + 0.5
    );
}

/** The reason a permission-gated action shows while the allowed-routes check is still running. */
const PERMISSIONS_CHECKING_REASON = "Checking your permissions.";

/**
 * The reason a Cloudscape Button gives for being disabled — the hidden text its `aria-describedby`
 * names — or `""` when it gives none. A permission-gated action reads "Checking your permissions."
 * while the page's allowed-routes check runs; this waits that out, so the answer is the role's:
 * `""` when the API allows the action, the role's refusal (e.g. "Your role does not allow …")
 * when it does not. The API still enforces every call; this only reads what the page shows.
 */
export async function actionDisabledReason(button: Locator): Promise<string> {
    const read = () =>
        button.evaluate((el) =>
            (el.getAttribute("aria-describedby") ?? "")
                .split(/\s+/)
                .filter(Boolean)
                .map((id) => document.getElementById(id)?.textContent?.trim() ?? "")
                .join(" ")
                .trim()
        );
    await expect
        .poll(read, { message: "the permission check did not settle", timeout: 30_000 })
        .not.toBe(PERMISSIONS_CHECKING_REASON);
    return read();
}

// ---------------------------------------------------------------------------------------------
// Asset file viewer
// ---------------------------------------------------------------------------------------------

/**
 * Click a locator, retrying when the element is present but not yet actionable.
 *
 * The asset page re-renders while its tree and detail panel settle, so a click can find its target and
 * still fail the actionability checks — Playwright reports `locator.click: Timeout 20000ms exceeded`
 * with no hint that the element was there all along. That produced intermittent failures in the viewer
 * specs on roughly one run in three, on a different case each time.
 *
 * Retrying is correct here rather than papering over a defect: the target is proven present by the
 * caller's own visibility assertion before this is reached.
 */
async function clickWhenActionable(target: Locator, what: string, attempts = 4): Promise<void> {
    let last: unknown;
    for (let attempt = 0; attempt < attempts; attempt++) {
        try {
            await target.scrollIntoViewIfNeeded().catch(() => undefined);
            await target.click({ timeout: 8_000 });
            return;
        } catch (err) {
            last = err;
            await target.page().waitForTimeout(1_500);
        }
    }
    throw new Error(
        `could not click ${what} after ${attempts} attempts: ${String(last).slice(0, 200)}`
    );
}

/**
 * Open one of an asset's files in the File Visualizer, the way a user does.
 *
 * The File Manager navigates to `.../assets/{id}/file` and passes the file through React Router
 * STATE; a direct `.../file/<encoded key>` link also opens a file, but this helper takes the path a
 * user takes. Three things about that page are easy to get wrong and cost a long detour each:
 *
 *  - Its own heading is an **h2**. The orchestration routes have an h1; this page does not, so waiting
 *    on `heading, level: 1` matches nothing and times out.
 *  - Files are **tree nodes, not table rows**, and need an EXACT text match — the panel repeats file
 *    names in its summary text, so a substring match resolves to a container.
 *  - **View File is hidden when the asset is not distributable.** A non-distributable asset therefore
 *    looks like a missing button rather than a permissions/flag condition.
 *
 * A render crash is also reported distinctly. The page's error boundary keeps the shell alive, so a
 * crash's only symptom is the heading never arriving — which otherwise reads as "the file is not
 * listed" and blames the data.
 */
export async function openAssetFile(
    page: Page,
    databaseId: string,
    assetId: string,
    filename: string
): Promise<void> {
    await openFileManager(page, databaseId, assetId);
    await selectTreePath(page, filename);

    const view = page.getByRole("button", { name: /view file/i }).first();
    await expect(view, "View File is absent — is the asset distributable?").toBeVisible({
        timeout: 30_000,
    });
    await clickWhenActionable(view, "the View File button");
    await page.waitForLoadState("networkidle").catch(() => undefined);
}

/**
 * Land on an asset's File Manager tab with its tree rendered. The first half of {@link openAssetFile};
 * on its own for specs that select files in the tree (multi-select, the detail panel's viewer icons)
 * rather than opening one in the File Visualizer.
 */
export async function openFileManager(
    page: Page,
    databaseId: string,
    assetId: string
): Promise<void> {
    await page.goto(`/#/databases/${databaseId}/assets/${assetId}`, {
        waitUntil: "domcontentloaded",
    });
    try {
        await expect(page.getByRole("heading", { level: 2 }).first()).toBeVisible({
            timeout: 60_000,
        });
    } catch (err) {
        if (await page.getByText(/Something went wrong on this page/i).count()) {
            throw new Error(
                `the asset detail page hit its error boundary for ${databaseId}/${assetId}. The ` +
                    `shell survived, but a component threw during render — React error boundaries ` +
                    `do not surface as 'pageerror', so check the console transcript and network log.`
            );
        }
        throw err;
    }
    await page.waitForLoadState("networkidle").catch(() => undefined);

    const tab = page.getByRole("tab", { name: /file manager/i }).first();
    if ((await tab.count()) && (await tab.getAttribute("aria-selected")) !== "true") {
        await tab.click();
    }

    // Wait for the tree itself, not just the network. `networkidle` resolves before the File Manager
    // has rendered its nodes, so clicking straight after it races an empty tree — which surfaces as
    // "<file> is not listed" and looks like missing data.
    await expect
        .poll(async () => await page.getByText(/Hold Ctrl or Shift to select/i).count(), {
            timeout: 60_000,
        })
        .toBeGreaterThan(0);
}

/**
 * Select a row of the File Manager tree by its asset-relative path, expanding folders on the way.
 * A file inside a folder is not visible until its folder is expanded, so walk the path segments and
 * click each one; passing "tileset/tileset.json" as a single label matches nothing.
 *
 * The last segment is a FILE unless `leaf: "folder"` says otherwise (#2075). An asset can hold a file
 * and a folder of one name, `/model.glb` beside `/model.glb/`, and a lookup by label alone picks the
 * folder, which renders first. A folder offers no "Download File", so a spec that selects a file by
 * its name timed out on such an asset. Every segment before the last is a folder to expand.
 *
 * Each segment is looked for inside the folder expanded just before it, so two rows that share a
 * name at different depths (`/a.txt/` and `/deep/a.txt/`) stay tellable apart.
 *
 * Pass `modifiers: ["Control"]` to ADD the leaf to the current selection (multi-select).
 *
 * Clicking a folder's NAME only selects it (SELECT_ITEM); the tree expands a folder solely through
 * its caret (`.tree-item-caret`, TOGGLE_EXPANDED). So a folder on the way down is expanded through
 * its caret when its children are not rendered yet. The presence check comes first because a folder
 * that is already expanded would collapse on a caret click.
 */
export async function selectTreePath(
    page: Page,
    filename: string,
    options: {
        modifiers?: Array<"Control" | "Shift">;
        /** What the last segment names. A path is a file unless the caller says it is a folder. */
        leaf?: "file" | "folder";
    } = {}
): Promise<void> {
    const segments = filename.split("/").filter(Boolean);
    // The children of the folder the walk is inside; undefined is the whole tree.
    let within: Locator | undefined;
    for (const [index, segment] of segments.entries()) {
        const isLeaf = index === segments.length - 1;
        const file = treeNode(page, segment, "file", within);
        const folder = treeNode(page, segment, "folder", within);
        // Wait for the NAME to be rendered, whichever kind it is, before choosing: a look taken
        // while the tree is still rendering could see the folder row and not yet the file beside it.
        // `.first()` is here because a file and a folder of one name can both be listed, and an
        // assertion on a locator with several matches is a strictness violation.
        await expect(
            file.or(folder).first(),
            `${segment} is not listed in the file tree`
        ).toBeVisible({
            timeout: 60_000,
        });
        // A path names a FILE unless the caller says its last segment is a folder, and every segment
        // before the last is a folder to expand. A file is chosen over a folder of the same name; a
        // name that is only a folder, such as the asset root, still resolves, as it did before.
        const wantsFile = isLeaf && options.leaf !== "folder";
        const node = wantsFile && (await file.count()) > 0 ? file : folder;
        const row = node.locator("xpath=ancestor::*[contains(@class, 'tree-item-content')][1]");
        if (isLeaf) {
            if (options.modifiers?.length) {
                await node.scrollIntoViewIfNeeded().catch(() => undefined);
                await node.click({ modifiers: options.modifiers, timeout: 8_000 });
            } else {
                await clickWhenActionable(node, `tree node "${segment}"`);
            }
            continue;
        }
        // The children of a folder are a sibling of its row, inside the folder's own `.tree-item`,
        // and are RENDERED ONLY WHILE IT IS EXPANDED. So "is it expanded?" is asked by looking for
        // its children container; an expanded folder would collapse on a caret click, so the caret
        // is clicked only when the container is absent. Only that container is the next segment's
        // scope: a deeper folder of the same name keeps its children in its own `.tree-item`.
        const children = row.locator(
            "xpath=following-sibling::*[contains(@class, 'tree-item-children')][1]"
        );
        if ((await children.count()) === 0) {
            await clickWhenActionable(
                row.locator(".tree-item-caret"),
                `caret of folder "${segment}"`
            );
        }
        await expect(children, `folder "${segment}" did not expand`).toHaveCount(1, {
            timeout: 15_000,
        });
        within = children.first();
    }
}

/**
 * The seed fixture the compare-mode specs read, or null when none is configured.
 *
 * `E2E_COMPARE_SEED` names the JSON that `tools/VamsCLI/examples/seed_compare_smoke.py` writes, so a
 * tracked spec never carries a seed id: the ids live in a generated, git-ignored file, and a spec skips
 * with a reason when the variable is unset or the file is gone.
 */
export interface CompareSeed {
    databases: string[];
    assets: {
        a: { databaseId: string; assetId: string; files: string[] };
        b: { databaseId: string; assetId: string; files: string[] };
    };
    textFile: string;
    jsonFile: string;
    markdownFile: string;
    binaryFile: string;
    versionedFile: string;
    versionedFileMinVersions: number;
}

export function compareSeed(): CompareSeed | null {
    const path = process.env.E2E_COMPARE_SEED;
    if (!path) return null;
    try {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const fs = require("fs") as typeof import("fs");
        return JSON.parse(fs.readFileSync(path, "utf8")) as CompareSeed;
    } catch {
        return null;
    }
}

/**
 * The seed fixture the viewer render cases read, or null when none is configured.
 *
 * `E2E_VIEWER_SAMPLES` names the JSON that `tools/VamsCLI/examples/seed_viewer_samples.py` writes after
 * uploading the public samples listed in `e2e/fixtures/viewer-samples.json` to one distributable asset.
 * Each sample is addressed by its manifest id, so a render case opens a known file with known content
 * rather than the first file of an extension, which in a shared environment may be anything.
 */
export interface ViewerSamples {
    databaseId: string;
    assetId: string;
    /** True when the seed ran with `--asset-version` (one snapshot, then a second README version). */
    assetVersion?: boolean;
    samples: Record<
        string,
        {
            key: string;
            viewer: string;
            /** Features the deployment must enable for this sample's viewer (may be empty). */
            requiresFeature?: string[];
            /** Free-form expectations the manifest entry carries for its case. */
            expect?: Record<string, any>;
        }
    >;
}

export function viewerSamples(): ViewerSamples | null {
    const path = process.env.E2E_VIEWER_SAMPLES;
    if (!path) return null;
    try {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        const fs = require("fs") as typeof import("fs");
        return JSON.parse(fs.readFileSync(path, "utf8")) as ViewerSamples;
    } catch {
        return null;
    }
}

/**
 * A row in the asset File Manager's file tree, by name.
 *
 * Four facts make a plain `getByText(name, { exact: true })` wrong here, and each fails in a way that
 * does not look like a selector problem:
 *
 *  1. **The page mounts TWO trees.** The visible one is `.directory-tree` (rows `.tree-item-name`); a
 *     second, folder-only `.folder-tree-view` (rows `.folder-tree-item-name`) is mounted for the
 *     move/copy destination picker and sits inside a `display:none` ancestor. Its folder labels ARE
 *     exact matches, so `getByText` resolves to the hidden copy and the assertion fails as "not
 *     visible" — reading like absent data rather than the wrong element. The give-away is a rect of
 *     0×0 at x=0,y=0, which is what `getBoundingClientRect` returns inside `display:none`.
 *  2. **A folder row's label includes its child count** — the node for `3DTiles` reads `3DTiles(2)`.
 *     So exact matching cannot find a folder in the visible tree at all, whatever the scope.
 *  3. **A file and a folder can share a name** (#2075) — `/model.glb` beside `/model.glb/`. A lookup
 *     by label alone finds both and takes the folder, which renders first. So `kind` says which is
 *     meant, a file unless the caller names a folder, and the two are told apart by structure: only
 *     a folder row carries a `.tree-item-caret`. The label cannot decide it, see 4.
 *  4. **A FILE row can carry a bracketed suffix too** — its primary type, `model.glb(glTF)`. So the
 *     optional suffix is anything in brackets, not only a count.
 *
 * Scoping to `.directory-tree` and allowing the optional suffix handles all four. The row is matched
 * on `.tree-item-content`, which holds exactly one row's caret, icon and name: an expanded folder
 * renders its children inside its own `.tree-item`, so a name matched on that would also see every
 * descendant's label. Pass `within` to look in the children of one folder alone, so rows that share
 * a name at different depths stay tellable apart.
 *
 * Resolves to the row's `.tree-item-name`, so `locator("xpath=..")` is the row.
 */
export function treeNode(
    page: Page,
    name: string,
    kind: "file" | "folder" = "file",
    within?: Locator
): Locator {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    // e2e test helper: the tree-node name is escaped with the standard metacharacter escape before
    // it is interpolated into the RegExp below.
    const caret = page.locator(".tree-item-caret");
    const byName = (within ?? page.locator(".directory-tree"))
        .locator(".tree-item-content")
        .filter({
            has: page
                .locator(".tree-item-name")
                .filter({ hasText: new RegExp(`^\\s*${escaped}(\\([^)]*\\))?\\s*$`) }), // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
        });
    // A folder row carries a caret; a file row never does.
    return (kind === "folder" ? byName.filter({ has: caret }) : byName.filter({ hasNot: caret }))
        .locator(".tree-item-name")
        .first();
}

/**
 * Choose a viewer in the File Visualizer's picker, by KEYBOARD.
 *
 * When more than one viewer claims a file's extension the page deliberately selects none and shows
 * "Select viewer (required)" / "No Viewer Component Selected". That is correct behaviour, but it means
 * any assertion about such a file's rendered content has to make the selection first — and `.csv`,
 * `.json`, `.glb`, `.stp` and `.sog` all match two or more viewers.
 *
 * The selection mechanics live in `chooseSelectOption`; what is specific here is the confirmation. A
 * selection that silently failed would leave the page on its placeholder, and the caller's content
 * assertion would then fail for the wrong reason — blaming the viewer for a picker problem.
 */
export async function chooseViewer(page: Page, name: RegExp): Promise<void> {
    await chooseSelectOption(page, page.getByLabel(/select viewer/i), name, "the viewer picker");
    await expect
        .poll(async () => await page.getByText(/No Viewer Component Selected/i).count(), {
            timeout: 30_000,
        })
        .toBe(0);
}

/**
 * Choose an option in a Cloudscape Select, by KEYBOARD.
 *
 * The trigger is passed as a LOCATOR rather than a label, because these controls are not labelled
 * consistently: the viewer picker is reachable by label, while the File Manager's version selector is
 * only reachable by its button role/name. Requiring one lookup strategy would exclude the other.
 *
 * Mouse routes into these controls do not work. Recorded so they are not retried: a normal
 * `option.click()` races the dropdown's entry animation and its option-list re-render ("element is not
 * stable", then "detached from the DOM"); a forced click lands after the list has closed; dispatching
 * `.click()` on the option node in-page raises no error but never applies the selection; and a manual
 * `mouse.down()/up()` on the option's box likewise does nothing.
 *
 * The keyboard route works because the control implements the ARIA listbox pattern: opening it moves
 * focus to the listbox and highlights an option — the currently SELECTED one when the control has a
 * value, the first one otherwise. So move by INDEX — read the option texts, find where the highlight
 * starts, count ArrowDown presses from there, then Enter. Watching `aria-activedescendant` instead is
 * unreliable, because `document.querySelector("[aria-activedescendant]")` can land on another widget
 * entirely (the file tree carries one) and read an empty value while the listbox is perfectly healthy.
 *
 * Callers should confirm the selection took, in whatever terms their page expresses it — this helper
 * can only verify that an option matching `option` existed to be chosen.
 */
export async function chooseSelectOption(
    page: Page,
    trigger: Locator,
    option: RegExp,
    describeTrigger = "the select"
): Promise<void> {
    const picker = trigger.first();
    await expect(picker, `${describeTrigger} is absent`).toBeVisible({ timeout: 60_000 });

    // Open it, and RETRY if the option list is not there a moment later. The file page is still
    // re-rendering right after navigation — `networkidle` resolves before it settles — and a click that
    // lands mid-render opens the dropdown and then loses it, so the option list reads as empty and the
    // helper reports "no viewer option matching ..." with nothing offered.
    let texts: string[] = [];
    for (let attempt = 0; attempt < 5 && texts.length === 0; attempt++) {
        if (attempt > 0) await page.waitForTimeout(2000);
        if ((await page.locator('[role="option"]').count()) === 0) {
            await clickWhenActionable(picker, describeTrigger);
        }
        await page.waitForTimeout(800);
        texts = await page.locator('[role="option"]').allTextContents();
    }

    // Move by INDEX rather than by watching `aria-activedescendant`. Reading that attribute is not
    // reliable here: `document.querySelector("[aria-activedescendant]")` returns the first match in
    // document order, and the File Manager's own file tree carries one too, so the lookup can land on
    // the tree and read an empty value while the listbox is perfectly healthy. That produced an empty
    // "highlights walked" list and a false "no viewer option matching" failure.
    //
    // The walk starts from wherever the highlight lands on open, which is NOT always option 0: a Select
    // that already has a value opens with the highlight on that value (Cloudscape's `use-select`), and
    // ArrowDown wraps from the last option back to the first. Assuming 0 sent the compare differ's
    // context-lines picker (default "3 lines", index 2) four presses toward "10 lines" — 3, 4, 0, 1 —
    // and selected "1 line". So find the starting index first and walk the modular distance.
    //
    // The selected option is read from `aria-selected`, which Cloudscape sets from the same controlled
    // `selectedOption` it uses to place the highlight. The trigger's text is NOT a substitute: it can
    // be a placeholder, "1 line" is a prefix of "10 lines", and the highlighted option's textContent
    // carries a duplicate screen-reader announcement of its own label, so text equality fails for the
    // very option that matters. When nothing is marked selected the highlight is on option 0.
    const options = page.locator('[role="option"]');
    const index = texts.findIndex((t) => option.test(t));
    expect(
        index,
        `no option matching ${option} in ${describeTrigger}; offered: ` +
            texts.map((t) => t.slice(0, 34)).join(" | ")
    ).toBeGreaterThanOrEqual(0);
    const selected = await options.evaluateAll((nodes) =>
        nodes.findIndex((n) => n.getAttribute("aria-selected") === "true")
    );
    const start = selected >= 0 ? selected : 0;
    const presses = (index - start + texts.length) % texts.length;
    for (let i = 0; i < presses; i++) {
        await page.keyboard.press("ArrowDown");
        await page.waitForTimeout(200);
    }
    await page.keyboard.press("Enter");
}

// ---------------------------------------------------------------------------------------------
// Unified search: keyword / natural-language mode
// ---------------------------------------------------------------------------------------------

/**
 * Which engines the deployment offers, from the cached feature switches — the same derivation the
 * container makes (`searchMode.ts`): NOOPENSEARCH is the negative switch, VECTORSEARCH the positive
 * one. Specs derive their expected controls from this rather than assuming a fixture.
 */
export type SearchModeCase = "both" | "nlp-only" | "keyword-only" | "none";

export function searchModeCase(features: string[]): SearchModeCase {
    const vector = features.includes("VECTORSEARCH");
    const keyword = !features.includes("NOOPENSEARCH");
    if (vector && keyword) return "both";
    if (vector) return "nlp-only";
    if (keyword) return "keyword-only";
    return "none";
}

/**
 * The keyword / natural-language switch. Cloudscape renders SegmentedControl as a `toolbar` named by
 * its `label`, holding one `aria-pressed` button per option — so this is where the mode lives, not
 * under a `group` or `radiogroup`. Absent when only OpenSearch is on.
 */
export function modeToolbar(page: Page): Locator {
    return page.getByRole("toolbar", { name: "Search mode" });
}

/** The Search view's query box: an `Input type="search"`, so a `searchbox`, never a `textbox`. */
export function searchQueryBox(page: Page): Locator {
    return page.getByRole("searchbox").first();
}

/**
 * The Search view's Search button, in the query band. Scoped there because the view switch in the
 * title row has a `Search` segment, which is a button of the same name.
 */
export function searchSubmitButton(page: Page): Locator {
    return page.locator(".search-query-band").getByRole("button", { name: "Search", exact: true });
}

/** Press the mode segment and wait for the placeholder to confirm the container switched. */
export async function selectSearchMode(page: Page, mode: "keyword" | "nlp"): Promise<void> {
    const name = mode === "nlp" ? "Natural language" : "Keyword";
    await modeToolbar(page).getByRole("button", { name }).click();
    await expect(searchQueryBox(page)).toHaveAttribute(
        "placeholder",
        mode === "nlp" ? /Describe what you are looking for/ : /Search by keywords/
    );
}

/**
 * WCAG contrast ratio of an element's text against its effective background, walking up the tree
 * until an opaque background is found (Cloudscape leaves most containers transparent).
 */
export async function textContrastRatio(target: Locator): Promise<number> {
    return target.evaluate((el) => {
        const parse = (c: string): [number, number, number, number] => {
            const m = c.match(/rgba?\(([^)]+)\)/);
            if (!m) return [255, 255, 255, 1];
            const p = m[1].split(",").map((v) => parseFloat(v.trim()));
            return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
        };
        const lum = ([r, g, b]: number[]) => {
            const f = (v: number) => {
                const s = v / 255;
                return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
            };
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
        };
        let node: HTMLElement | null = el as HTMLElement;
        let bg: [number, number, number, number] = [255, 255, 255, 0];
        while (node) {
            const c = parse(getComputedStyle(node).backgroundColor);
            if (c[3] > 0.99) {
                bg = c;
                break;
            }
            node = node.parentElement;
        }
        const fg = parse(getComputedStyle(el).color);
        const l1 = lum(fg);
        const l2 = lum(bg);
        const [hi, lo] = l1 > l2 ? [l1, l2] : [l2, l1];
        return (hi + 0.05) / (lo + 0.05);
    });
}

// ---------------------------------------------------------------------------------------------
// API subject lookup
// ---------------------------------------------------------------------------------------------

/** The app's API base and bearer token, read from what the running app itself holds.
 *
 * Two things had to be learned from the deployment rather than assumed:
 *
 * - **The API is NOT same-origin `/api/*`.** The app calls the API Gateway origin directly (which is
 *   why `connect-src` names it). A request to `https://<web-host>/api/database` reaches a path that
 *   expects SigV4 and answers 403 with "Invalid key=value pair ... in Authorization header", while an
 *   unknown path falls through to the S3 origin and answers AccessDenied. Both look like auth
 *   failures and neither is.
 * - **`page.request` carries no Authorization header**, and every route behind the custom authorizer
 *   answers 401 without one. The token the authorizer validates is the Cognito ID token.
 */
export async function apiContext(page: Page): Promise<{ base: string; token: string } | null> {
    if (!page.url().startsWith("http")) {
        await page.goto("/", { waitUntil: "domcontentloaded" });
    }
    const deadline = Date.now() + 20_000;
    for (;;) {
        const ctx = await page.evaluate(() => {
            let base: string | null = null;
            try {
                const raw = localStorage.getItem("vams_cache_config");
                if (raw) {
                    const parsed = JSON.parse(raw);
                    const config = parsed?.value ?? parsed ?? {};
                    base = config.api ?? null;
                }
            } catch {
                base = null;
            }
            const keys = Object.keys(localStorage);
            const idKey = keys.find((k) => /CognitoIdentityServiceProvider.*\.idToken$/.test(k));
            const token = (idKey && localStorage.getItem(idKey)) || null;
            return { base, token };
        });
        if (ctx.base && ctx.token) {
            return { base: ctx.base.replace(/\/+$/, ""), token: ctx.token };
        }
        if (Date.now() > deadline) return null;
        await page.waitForTimeout(1000);
    }
}

/** A file an asset holds, addressed the way the ViewFile route addresses it. */
export interface AssetFileRef {
    databaseId: string;
    assetId: string;
    /** Asset-relative key with a leading slash, e.g. `/BoomBox.glb`. */
    key: string;
}

export interface FindAssetFilesOptions {
    /** Search only this asset, written `databaseId/assetId`. */
    asset?: string;
    /** Skip assets not flagged distributable; the download API refuses their files. */
    distributableOnly?: boolean;
    /** Skip files larger than this many bytes. */
    maxBytes?: number;
    /** How many databases to scan, in listing order. */
    maxDatabases?: number;
    /** How many assets of each database to scan, in listing order. */
    maxAssetsPerDatabase?: number;
}

/**
 * The first file found for each of `extensions`, keyed by the lower-cased extension, or null when the
 * running app exposes no API base or ID token to look files up with.
 *
 * An extension with no file in the scanned assets is absent from the map, which is the caller's cue to
 * `test.skip` with a reason. The scan stops once every extension has a file and is bounded by
 * `maxDatabases` × `maxAssetsPerDatabase`, so a large environment costs a fixed number of requests.
 * Files are listed in basic mode, which skips the per-object enrichment a key match does not need.
 *
 * A named `asset` is listed without the scan's filters, and fails the calling test when its files
 * cannot be listed, so a mistyped or unreadable id does not pass for an asset with no such files.
 */
export async function findAssetFiles(
    page: Page,
    extensions: string[],
    options: FindAssetFilesOptions = {}
): Promise<Map<string, AssetFileRef> | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const asJson = async (path: string) => {
        const r = await page.request.get(`${ctx.base}${path}`, { headers });
        if (!r.ok()) return null;
        const b = await r.json().catch(() => null);
        return b?.message ?? b ?? null;
    };
    const itemsOf = (body: any): any[] => {
        const items = body?.Items ?? body?.items ?? body ?? [];
        return Array.isArray(items) ? items : [];
    };

    const wanted = Array.from(new Set(extensions.map((e) => e.toLowerCase())));
    const found = new Map<string, AssetFileRef>();
    const collect = async (databaseId: string, assetId: string, maxBytes = Infinity) => {
        const files = await asJson(
            `/database/${databaseId}/assets/${assetId}/listFiles?basic=true`
        );
        for (const f of itemsOf(files)) {
            const relative: string = f?.relativePath ?? f?.key ?? "";
            if (!relative || f.isFolder || Number(f.size) > maxBytes) continue;
            const lower = relative.toLowerCase();
            const ext = wanted.find((e) => !found.has(e) && lower.endsWith(e));
            if (ext) {
                const key = relative.startsWith("/") ? relative : `/${relative}`;
                found.set(ext, { databaseId, assetId, key });
            }
        }
        return files !== null;
    };

    if (options.asset) {
        const [databaseId, assetId] = options.asset.split("/");
        const listed = Boolean(databaseId && assetId) && (await collect(databaseId, assetId));
        expect(
            listed,
            `the files of ${options.asset} could not be listed; write it as ` +
                `<databaseId>/<assetId> and name an asset this user can read`
        ).toBe(true);
        return found;
    }

    const databases = itemsOf(await asJson("/database"));
    for (const db of databases.slice(0, options.maxDatabases ?? 8)) {
        if (found.size === wanted.length) break;
        const databaseId = db?.databaseId;
        if (!databaseId) continue;
        const assets = itemsOf(await asJson(`/database/${databaseId}/assets`));
        for (const asset of assets.slice(0, options.maxAssetsPerDatabase ?? 20)) {
            if (found.size === wanted.length) break;
            const assetId = asset?.assetId;
            if (!assetId) continue;
            if (options.distributableOnly && asset.isDistributable !== true) continue;
            await collect(databaseId, assetId, options.maxBytes);
        }
    }
    return found;
}

/** The File Manager tree's single-selected row label, in the visible tree (see `treeNode`). */
export function selectedTreeNode(page: Page): Locator {
    return page.locator(".directory-tree .tree-item-content.selected .tree-item-name").first();
}

/**
 * A file inside a folder. `storedKey` is the S3 key the asset bucket stores it under (the asset's
 * root key followed by `key`, no leading slash), set only when the listing holds the asset's root
 * entry, the listed prefix's own object, which is where the File Manager reads the root key from.
 */
export interface NestedAssetFileRef extends AssetFileRef {
    storedKey?: string;
}

/**
 * The first live file found inside a folder (an asset-relative key with two or more segments, e.g.
 * `/out/sub/model.glb`), or null when the scan finds none or the running app exposes no API context.
 * Scans the way `findAssetFiles` does and is bounded the same way; a named `asset`
 * (`databaseId/assetId`) is listed on its own.
 */
export async function findNestedAssetFile(
    page: Page,
    options: Pick<FindAssetFilesOptions, "asset" | "maxDatabases" | "maxAssetsPerDatabase"> = {}
): Promise<NestedAssetFileRef | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const asJson = async (path: string) => {
        const r = await page.request.get(`${ctx.base}${path}`, { headers });
        if (!r.ok()) return null;
        const b = await r.json().catch(() => null);
        return b?.message ?? b ?? null;
    };
    const itemsOf = (body: any): any[] => {
        const items = body?.Items ?? body?.items ?? body ?? [];
        return Array.isArray(items) ? items : [];
    };
    const nestedIn = async (
        databaseId: string,
        assetId: string
    ): Promise<NestedAssetFileRef | null> => {
        const files = itemsOf(
            await asJson(`/database/${databaseId}/assets/${assetId}/listFiles?basic=true`)
        );
        const rootEntry = files.find(
            (f) => f?.fileName === "" && (f?.relativePath === "/" || f?.relativePath === "")
        );
        const rootKey: string =
            typeof rootEntry?.key === "string" ? rootEntry.key.replace(/^\/+|\/+$/g, "") : "";
        for (const f of files) {
            const relative: string = f?.relativePath ?? "";
            if (!relative || f.isFolder || f.isArchived || relative.endsWith("/")) continue;
            const key = relative.startsWith("/") ? relative : `/${relative}`;
            if (key.split("/").filter(Boolean).length >= 2) {
                const storedKey =
                    rootKey && f.key === `${rootKey}${key}` ? (f.key as string) : undefined;
                return { databaseId, assetId, key, storedKey };
            }
        }
        return null;
    };

    if (options.asset) {
        const [databaseId, assetId] = options.asset.split("/");
        return databaseId && assetId ? nestedIn(databaseId, assetId) : null;
    }
    const databases = itemsOf(await asJson("/database"));
    for (const db of databases.slice(0, options.maxDatabases ?? 8)) {
        const databaseId = db?.databaseId;
        if (!databaseId) continue;
        const assets = itemsOf(await asJson(`/database/${databaseId}/assets`));
        for (const asset of assets.slice(0, options.maxAssetsPerDatabase ?? 20)) {
            const assetId = asset?.assetId;
            if (!assetId) continue;
            const found = await nestedIn(databaseId, assetId);
            if (found) return found;
        }
    }
    return null;
}

/**
 * Up to `count` distributable assets, each with one live top-level file, or null when the running
 * app exposes no API context. Assets are taken in listing order across databases and the scan is
 * bounded like `findAssetFiles`, so fewer than `count` come back when the environment has fewer.
 */
export async function findAssetsWithFiles(
    page: Page,
    count: number,
    options: Pick<FindAssetFilesOptions, "maxDatabases" | "maxAssetsPerDatabase"> = {}
): Promise<AssetFileRef[] | null> {
    const ctx = await apiContext(page);
    if (!ctx) return null;
    const headers = { Authorization: `Bearer ${ctx.token}` };
    const asJson = async (path: string) => {
        const r = await page.request.get(`${ctx.base}${path}`, { headers });
        if (!r.ok()) return null;
        const b = await r.json().catch(() => null);
        return b?.message ?? b ?? null;
    };
    const itemsOf = (body: any): any[] => {
        const items = body?.Items ?? body?.items ?? body ?? [];
        return Array.isArray(items) ? items : [];
    };

    const found: AssetFileRef[] = [];
    const databases = itemsOf(await asJson("/database"));
    for (const db of databases.slice(0, options.maxDatabases ?? 8)) {
        const databaseId = db?.databaseId;
        if (!databaseId) continue;
        const assets = itemsOf(await asJson(`/database/${databaseId}/assets`));
        for (const asset of assets.slice(0, options.maxAssetsPerDatabase ?? 20)) {
            if (found.length >= count) return found;
            const assetId = asset?.assetId;
            if (!assetId || asset.isDistributable !== true) continue;
            const files = itemsOf(
                await asJson(`/database/${databaseId}/assets/${assetId}/listFiles?basic=true`)
            );
            // `//q.glb` is not top-level: the tree shows it inside the folder named `/`.
            const file = files.find(isLiveTopLevelFile);
            if (file) {
                const relative: string = file.relativePath;
                const key = relative.startsWith("/") ? relative : `/${relative}`;
                found.push({ databaseId, assetId, key });
            }
        }
    }
    return found;
}

// ---------------------------------------------------------------------------------------------
// Viewer render proof: pixels, Content Security Policy violations and the hosts a page reaches.
// ---------------------------------------------------------------------------------------------

/** What a canvas shows, measured from a screenshot of it alone. */
export interface CanvasStats {
    width: number;
    height: number;
    /** Distinct colours after quantizing each channel to 4 bits. */
    distinctColours: number;
    /** Share of pixels that differ clearly from the most common (background) colour. */
    foregroundFraction: number;
    /** Standard deviation of the pixels' luminance, 0-255. */
    luminanceStdDev: number;
}

/**
 * The largest visible `<canvas>` in `scope`, the viewer's rendering surface. Viewers add small
 * canvases of their own (colour pickers, mini-maps, overlays), so the first one found is not
 * necessarily the scene.
 */
export async function largestCanvas(scope: Page | Locator): Promise<Locator> {
    const canvases = scope.locator("canvas");
    // One in-page read of every canvas's box: per-element `boundingBox()` calls wait on the
    // renderer and can time out while a heavy scene keeps a software-rendered page busy.
    const areas = await canvases.evaluateAll((elements) =>
        elements.map((element) => {
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            const hidden = style.visibility === "hidden" || style.display === "none";
            return hidden ? 0 : rect.width * rect.height;
        })
    );
    let best = -1;
    let bestArea = 0;
    areas.forEach((area, i) => {
        if (area > bestArea) {
            best = i;
            bestArea = area;
        }
    });
    expect(best, "no visible <canvas> to measure").toBeGreaterThanOrEqual(0);
    return canvases.nth(best);
}

/** How long each way of capturing a canvas may take, in milliseconds. */
export interface CaptureTimeouts {
    /** The element screenshot, tried first. */
    element?: number;
    /** The page screenshot clipped to the canvas box, tried when the element one times out. */
    clip?: number;
}

const ONLY_CANVASES =
    "* { visibility: hidden !important; } canvas { visibility: visible !important; }";

/** The first line of an error, for a combined failure message. */
const firstLine = (error: unknown): string => String(error).split("\n")[0];

/**
 * A PNG of `canvas` with every other element hidden. An element screenshot waits for the element
 * to be stable and scrolls it into view, which under software rendering (SwiftShader, no GPU) can
 * outlast any timeout on a heavy scene that keeps the page busy. When it times out, the canvas box
 * is read once in the page and a page screenshot is clipped to it, which needs no stability wait.
 * Both are bounded, and a failure of both names the likely cause rather than a bare timeout.
 */
export async function captureCanvas(
    page: Page,
    canvas: Locator,
    timeouts: CaptureTimeouts = {}
): Promise<Buffer> {
    const elementTimeout = timeouts.element ?? 15_000;
    const clipTimeout = timeouts.clip ?? 30_000;
    try {
        return await canvas.screenshot({
            animations: "disabled",
            style: ONLY_CANVASES,
            timeout: elementTimeout,
        });
    } catch (elementError) {
        try {
            const box = await canvas.evaluate(
                (element) => {
                    element.scrollIntoView({ block: "center", inline: "center" });
                    const rect = element.getBoundingClientRect();
                    return { x: rect.x, y: rect.y, width: rect.width, height: rect.height };
                },
                undefined,
                { timeout: clipTimeout }
            );
            const viewport = page.viewportSize();
            const x = Math.max(0, box.x);
            const y = Math.max(0, box.y);
            const width = Math.min(box.width, (viewport?.width ?? x + box.width) - x);
            const height = Math.min(box.height, (viewport?.height ?? y + box.height) - y);
            if (width < 1 || height < 1) {
                throw new Error(`the canvas box ${JSON.stringify(box)} is outside the viewport`);
            }
            return await page.screenshot({
                animations: "disabled",
                style: ONLY_CANVASES,
                clip: { x, y, width, height },
                timeout: clipTimeout,
            });
        } catch (clipError) {
            throw new Error(
                `could not capture the canvas: the element screenshot did not finish in ` +
                    `${elementTimeout} ms (${firstLine(elementError)}), and the page screenshot ` +
                    `clipped to its box did not finish in ${clipTimeout} ms (${firstLine(
                        clipError
                    )}). ` +
                    `A heavy scene under software rendering can keep the page this busy; rerun on a ` +
                    `GPU host or with a smaller sample.`
            );
        }
    }
}

/**
 * Pixel statistics of `canvas`, from a screenshot of it (`captureCanvas`) taken with every other
 * element hidden, so an overlay (a HUD, a toolbar) is not measured as scene content. Reading the canvas itself
 * would not work: WebGL viewers draw without `preserveDrawingBuffer`, so `toDataURL()` comes back
 * blank. The PNG is decoded in the page with `createImageBitmap`, from bytes passed in, so the
 * decode fetches nothing the Content Security Policy could refuse.
 */
export async function canvasStats(
    page: Page,
    canvas: Locator,
    timeouts: CaptureTimeouts = {}
): Promise<CanvasStats> {
    const png = await captureCanvas(page, canvas, timeouts);
    return await pngStats(page, png);
}

/**
 * The same pixel statistics as `canvasStats`, for any PNG (an element screenshot of an `<img>`, say).
 * The PNG is decoded in the page from bytes passed in, so nothing is fetched.
 */
export async function pngStats(page: Page, png: Buffer): Promise<CanvasStats> {
    return await page.evaluate(async (base64: string) => {
        const binary = atob(base64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
        const surface = new OffscreenCanvas(bitmap.width, bitmap.height);
        const context = surface.getContext("2d")!;
        context.drawImage(bitmap, 0, 0);
        const { data } = context.getImageData(0, 0, bitmap.width, bitmap.height);
        const pixels = data.length / 4;
        const counts = new Map<number, number>();
        let sum = 0;
        let sumSquares = 0;
        for (let p = 0; p < data.length; p += 4) {
            const quantized =
                ((data[p] >> 4) << 8) | ((data[p + 1] >> 4) << 4) | (data[p + 2] >> 4);
            counts.set(quantized, (counts.get(quantized) ?? 0) + 1);
            const luminance = 0.2126 * data[p] + 0.7152 * data[p + 1] + 0.0722 * data[p + 2];
            sum += luminance;
            sumSquares += luminance * luminance;
        }
        let background = 0;
        let backgroundCount = -1;
        counts.forEach((count, colour) => {
            if (count > backgroundCount) {
                background = colour;
                backgroundCount = count;
            }
        });
        const [br, bg, bb] = [(background >> 8) & 15, (background >> 4) & 15, background & 15];
        let foreground = 0;
        for (let p = 0; p < data.length; p += 4) {
            const far =
                Math.abs((data[p] >> 4) - br) > 1 ||
                Math.abs((data[p + 1] >> 4) - bg) > 1 ||
                Math.abs((data[p + 2] >> 4) - bb) > 1;
            if (far) foreground += 1;
        }
        const mean = sum / pixels;
        return {
            width: bitmap.width,
            height: bitmap.height,
            distinctColours: counts.size,
            foregroundFraction: foreground / pixels,
            luminanceStdDev: Math.sqrt(Math.max(0, sumSquares / pixels - mean * mean)),
        };
    }, png.toString("base64"));
}

/** Thresholds a rendered scene clears and a cleared (empty) canvas does not. */
export interface RenderThresholds {
    minForegroundFraction?: number;
    minDistinctColours?: number;
}

/**
 * Asserts that `canvas` shows content rather than its clear colour, polling until it does: a
 * viewer draws the model some frames after the canvas appears. Returns the last measurement so
 * the caller can log it beside the baseline run.
 */
export async function expectCanvasRendered(
    page: Page,
    canvas: Locator,
    what: string,
    thresholds: RenderThresholds = {},
    timeout = 90_000,
    capture: CaptureTimeouts = {}
): Promise<CanvasStats> {
    const minForeground = thresholds.minForegroundFraction ?? 0.01;
    const minColours = thresholds.minDistinctColours ?? 8;
    let last: CanvasStats | null = null;
    await expect(async () => {
        last = await canvasStats(page, canvas, capture);
        expect(
            last.foregroundFraction >= minForeground && last.distinctColours >= minColours,
            `${what} shows no rendered content: ${JSON.stringify(last)}`
        ).toBe(true);
    }).toPass({ timeout, intervals: [1_000, 2_000, 5_000] });
    return last!;
}

/** One Content Security Policy violation a document reported. */
export interface CspViolation {
    directive: string;
    blockedURI: string;
    sourceFile: string;
    frameUrl: string;
}

/**
 * Records every `securitypolicyviolation` event in the page and its frames from the first script
 * on. Call before navigating. `violations()` reads them back; compare them against an exact
 * allow-list of the violations the development baseline already shows, so only NEW ones fail.
 */
export async function watchCspViolations(page: Page) {
    await page.addInitScript(() => {
        const store: any[] = ((window as any).__vamsCspViolations = []);
        document.addEventListener("securitypolicyviolation", (event) => {
            store.push({
                directive: event.effectiveDirective || event.violatedDirective,
                blockedURI: event.blockedURI,
                sourceFile: event.sourceFile,
            });
        });
    });
    return {
        async violations(): Promise<CspViolation[]> {
            const all: CspViolation[] = [];
            for (const frame of page.frames()) {
                const found = await frame
                    .evaluate(() => ((window as any).__vamsCspViolations ?? []) as any[])
                    .catch(() => [] as any[]);
                for (const v of found) all.push({ ...v, frameUrl: frame.url() });
            }
            return all;
        },
    };
}

/** The violations in `violations` that no pattern in `allowed` matches. */
export function unexpectedCspViolations(
    violations: CspViolation[],
    allowed: RegExp[] = []
): string[] {
    return violations
        .map(
            (v) =>
                `${v.directive} blocked ${v.blockedURI || "(inline)"} in ${
                    v.sourceFile || v.frameUrl
                }`
        )
        .filter((line) => !allowed.some((pattern) => pattern.test(line)));
}

/** Fails the test with each recorded violation that no pattern in `allowed` matches. */
export async function expectNoNewCspViolations(
    csp: { violations(): Promise<CspViolation[]> },
    allowed: RegExp[] = [],
    what = "the page"
): Promise<void> {
    const unexpected = unexpectedCspViolations(await csp.violations(), allowed);
    expect(unexpected, `new CSP violations for ${what}:\n${unexpected.join("\n")}`).toEqual([]);
}

/**
 * Records the host of every request the page, its frames and its workers make. `thirdParty()`
 * lists the hosts outside the deployment: anything but the app origin, the API host, Amazon S3,
 * Amazon Cognito and other AWS endpoints (`amazonaws.com`, `amazonaws.com.cn`, `amazonaws.eu`).
 * That is how a viewer that reaches out to a public CDN at run time (unpkg, jsDelivr) fails, which
 * air-gapped and GovCloud deployments cannot serve. `options.extraHosts` adds hosts a case legitimately reaches, and `E2E_EXTRA_HOSTS`
 * (comma-separated) adds a deployment's own custom domains.
 */
export function watchRequestHosts(page: Page, options: { extraHosts?: string[] } = {}) {
    const hosts = new Set<string>();
    const onRequest = (request: { url(): string }) => {
        try {
            const url = new URL(request.url());
            if (url.protocol === "http:" || url.protocol === "https:") hosts.add(url.host);
        } catch {
            // data:, blob: and about: URLs carry no host.
        }
    };
    page.context().on("request", onRequest);
    return {
        async thirdParty(): Promise<string[]> {
            page.context().off("request", onRequest);
            const ctx = await apiContext(page);
            const allowed = new Set<string>([new URL(page.url()).host]);
            if (ctx) allowed.add(new URL(ctx.base).host);
            [...(options.extraHosts ?? []), ...(process.env.E2E_EXTRA_HOSTS ?? "").split(",")]
                .map((host) => host.trim())
                .filter(Boolean)
                .forEach((host) => allowed.add(host));
            // amazonaws.eu is the AWS European Sovereign Cloud partition (aws-eusc).
            const awsEndpoint =
                /(^|\.)(amazonaws\.com|amazonaws\.com\.cn|amazonaws\.eu|amazoncognito\.com)$/i;
            return [...hosts]
                .filter((host) => !allowed.has(host) && !awsEndpoint.test(host.split(":")[0]))
                .sort();
        },
    };
}

// ---------------------------------------------------------------------------------------------
// Viewer cases: opening a file, the deployment's features, console and page errors.
// ---------------------------------------------------------------------------------------------

/**
 * Console and page-error text that is benign noise for a viewer case (network aborts on teardown,
 * favicon, React DevTools, the app-shell config refresh). Pass your own list to
 * `watchConsoleErrors` to extend it: `[...CONSOLE_ERROR_IGNORE, /my noise/]`.
 */
export const CONSOLE_ERROR_IGNORE: RegExp[] = [
    /favicon/i,
    /Failed to load resource.*404/i,
    /net::ERR_ABORTED/i,
    /ResizeObserver loop/i,
    /Download the React DevTools/i,
    // App-shell config bootstrap, not a viewer. Auth.tsx re-fetches amplify-config and secure-config
    // on every page load and logs these three when the request fails at the network layer, keeping the
    // cached config so the page still renders — which is why the heading and the viewer surface both
    // appear. Those requests share the connection with a multi-MB asset download, so late in a long
    // run the edge rejects one, and the case that catches it is whichever happens to be running:
    // gramophone.usdz one round, Ifc4_CubeAdvancedBrep.ifc the next. Attributing an app-shell fetch
    // failure to the viewer under test made an environmental condition look asset-specific. A viewer's
    // own init errors are still fatal here, and a genuine config outage fails the heading assertion
    // above rather than reaching this list.
    /getAmplifyConfig: Fetch error/i,
    /Failed to refresh amplify-config/i,
    /Error getting secure-config/i,
];

/**
 * Records `console.error` messages and uncaught page errors not matched by `ignore`. Call before
 * navigating; assert the returned array is empty at the end of the case.
 */
export function watchConsoleErrors(page: Page, ignore: RegExp[] = CONSOLE_ERROR_IGNORE): string[] {
    const errors: string[] = [];
    page.on("console", (msg) => {
        if (msg.type() === "error") {
            const t = msg.text();
            if (!ignore.some((re) => re.test(t))) errors.push(`console: ${t}`);
        }
    });
    page.on("pageerror", (err) => {
        const t = err.message || String(err);
        if (!ignore.some((re) => re.test(t))) errors.push(`pageerror: ${t}`);
    });
    return errors;
}

/**
 * Opens a file on the ViewFile route as a fresh page load, as a deep link does, and waits for the
 * file's heading.
 *
 * Changing only the hash of a page that is still starting (after `featuresEnabled` loaded "/", say)
 * sometimes leaves the app on Home: its start-up navigation wins over the new hash. Loading
 * `about:blank` first makes the file route a new document, which the app routes on start. If the
 * heading still does not appear, the route is loaded once more before the case fails.
 */
export async function openViewerFile(
    page: Page,
    subject: AssetFileRef,
    timeout = 60_000
): Promise<void> {
    // Stored file keys are asset-relative with a leading slash (e.g. /BoomBox.glb); ViewFile
    // parses the segment after /file/ as the key, so it must carry that leading slash.
    const route =
        `/#/databases/${subject.databaseId}/assets/${subject.assetId}` +
        `/file/${encodeURIComponent(subject.key)}`;
    const fileName = subject.key.split("/").filter(Boolean).pop() ?? subject.key;
    // A plain substring match, not a constructed RegExp: a file name carries regex metacharacters.
    const heading = page.getByRole("heading", { name: fileName, exact: false });
    for (let attempt = 1; ; attempt++) {
        await page.goto("about:blank");
        await page.goto(route, { waitUntil: "domcontentloaded" });
        const shown = await heading
            .waitFor({ state: "visible", timeout: attempt === 1 ? timeout / 2 : timeout })
            .then(() => true)
            .catch(() => false);
        if (shown) return;
        if (attempt === 2) {
            throw new Error(
                `the file page for ${subject.key} did not show its heading after two fresh loads ` +
                    `of ${route}; the browser is on ${page.url()}`
            );
        }
    }
}

/** The deployment's feature list: the same reader as `featureSwitches`, under its older name. */
export async function featuresEnabled(page: Page): Promise<string[]> {
    return featureSwitches(page);
}

/** The entries of `required` (one feature or a list) that `features` lacks. */
export function missingFeatures(features: string[], required: string | string[]): string[] {
    return (typeof required === "string" ? [required] : required).filter(
        (feature) => !features.includes(feature)
    );
}

/**
 * The Columnar Data Viewer's grid: the react-data-grid root (`.rdg`, `role="grid"`). The file page
 * also shows the asset-versions table, so a page-wide `columnheader` or `row` query reads that table.
 */
export function dataGrid(scope: Page | Locator): Locator {
    return scope.locator('.rdg[role="grid"]').first();
}

/** `text` as a RegExp source matching it literally. */
export function escapeRegExp(text: string): string {
    return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Asserts that the viewer named `expected` (its `name` in the viewer config, e.g.
 * "Gaussian Splat Viewer (PlayCanvas)") is the one the file page selected. The viewer picker's
 * trigger shows the selected viewer's name first, then its description; it is rendered whenever at
 * least one viewer is offered, so this holds for a file only one viewer handles too.
 */
export async function expectViewerSelected(page: Page, expected: string): Promise<void> {
    const trigger = page.getByLabel(/select viewer/i).first();
    await expect(trigger, `no viewer picker on the page; expected ${expected}`).toBeVisible({
        timeout: 60_000,
    });
    // The pattern is the escaped viewer name, so it matches the name literally.
    const named = new RegExp(`^\\s*${escapeRegExp(expected)}`); // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    await expect(trigger, `the file opened in another viewer than ${expected}`).toHaveText(named, {
        timeout: 30_000,
    });
    await expect(page.getByText(/No Viewer Component Selected/i)).toHaveCount(0);
}

/**
 * Makes `expected` the file's viewer and asserts it was: when the page asks for a choice (an
 * extension several viewers claim), choose the option matching `select` (default: `expected`
 * literally), then check the selection in every case. A case therefore fails, rather than passing
 * on whichever viewer happened to open, when its viewer is not offered or another one loaded.
 */
export async function pickViewerIfAsked(
    page: Page,
    expected: string,
    select?: RegExp
): Promise<void> {
    const placeholder = page.getByText(/No Viewer Component Selected/i);
    const asked = await placeholder
        .waitFor({ state: "visible", timeout: 10_000 })
        .then(() => true)
        .catch(() => false);
    const option = select ?? new RegExp(escapeRegExp(expected)); // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
    if (asked) await chooseViewer(page, option);
    await expectViewerSelected(page, expected);
}

// ---------------------------------------------------------------------------------------------
// Top-bar profile menu (the user's own pages from the navigation registry, then Sign out)
// ---------------------------------------------------------------------------------------------

/** The signed-in user's name as the top bar shows it (the `user` entry the auth flow stores). */
export async function profileMenuName(page: Page): Promise<string | null> {
    return page.evaluate(() => {
        try {
            const user = JSON.parse(localStorage.getItem("user") ?? "null");
            return typeof user?.username === "string" && user.username ? user.username : null;
        } catch {
            return null;
        }
    });
}

/**
 * The profile menu's trigger in the top bar: the button named with the user's name, or "Profile
 * menu" when the top bar has no name to show. Settings never collapses. At phone widths (320-390
 * px) the trigger stays in the top bar as the user icon; only at about 280 px does TopNavigation
 * move it into the "More" overflow menu, so use `openProfileMenu` to reach it at any width.
 */
export async function profileMenuTrigger(page: Page): Promise<Locator> {
    const name = await profileMenuName(page);
    return page
        .locator("#headerWrapper")
        .getByRole("button", { name: name ?? "Profile menu", exact: true });
}

/**
 * Open the profile menu by keyboard (focus, then Enter) and return how it was reached: `menu` when
 * the trigger is in the top bar (including the user icon at phone widths), `overflow` when
 * TopNavigation collapsed it into "More" (about 280 px and below), where the user's entry opens a
 * submenu view. Page links are `a[href="#/..."]` in both.
 */
export async function openProfileMenu(page: Page): Promise<"menu" | "overflow"> {
    const header = page.locator("#headerWrapper");
    const trigger = await profileMenuTrigger(page);
    if (await trigger.isVisible()) {
        await trigger.focus();
        await page.keyboard.press("Enter");
        return "menu";
    }
    const more = header.getByRole("button", { name: "More", exact: true });
    await expect(
        more,
        "neither the profile menu nor the More menu is in the top bar"
    ).toBeVisible();
    await more.focus();
    await page.keyboard.press("Enter");
    const name = await profileMenuName(page);
    const entry = page.getByRole("button", { name: name ?? "Profile menu", exact: true }).last();
    await expect(entry, "the profile entry of the More menu").toBeVisible();
    await entry.focus();
    await page.keyboard.press("Enter");
    return "overflow";
}

/** A page link in the open profile menu, by its href (for example `#/auth/api-keys/?mode=user`). */
export function profileMenuLink(page: Page, href: string): Locator {
    return page.locator(`a[href="${href}"]`).filter({ visible: true });
}

/**
 * The side navigation: the `nav` landmark holding the app's hash-route links. The top bar's links
 * are outside any `nav`, and the phone toolbar's `nav` holds no links.
 */
export function sideNavigation(page: Page): Locator {
    return page.locator("nav").filter({ has: page.locator('a[href^="#/"]') });
}

// ---------------------------------------------------------------------------------------------
// SuperSplat Editor (iframe-embedded, WebGPU-only): the splat count and a pixel diff against the
// empty editor, because the editor's own grid and UI make an unloaded canvas look "rendered".
// ---------------------------------------------------------------------------------------------

/**
 * The violations the SuperSplat Editor's page raises under the production CSP on the development
 * baseline, none of which breaks the editor: the upstream inline service-worker block that must
 * stay blocked (#665), the `<base href>` that `base-uri 'none'` refuses, and the embedded `pc-icon`
 * data-URI font. Pass as a case's `cspAllowed`; any other violation fails.
 */
export const SUPERSPLAT_CSP_ALLOWED: RegExp[] = [
    /^script-src(-elem)? blocked inline in .*\/viewers\/supersplat\//,
    /^base-uri blocked .*\/viewers\/supersplat\/ in /,
    /^font-src blocked data in .*\/viewers\/supersplat\//,
];

/**
 * The browser's console copy of a CSP report. A case that lists its baseline violations exactly in
 * `cspAllowed` checks each one there, so its console copy is not counted a second time.
 */
export const CSP_CONSOLE_REPORT = /violates the following Content Security Policy directive/i;

/** Share of pixels that differ by more than 48 summed RGB levels between two same-size PNGs. */
export async function changedPixelFraction(page: Page, a: Buffer, b: Buffer): Promise<number> {
    return await page.evaluate(
        async ([first, second]) => {
            const decode = async (base64: string) => {
                const binary = atob(base64);
                const bytes = new Uint8Array(binary.length);
                for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
                const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
                const surface = new OffscreenCanvas(bitmap.width, bitmap.height);
                const context = surface.getContext("2d")!;
                context.drawImage(bitmap, 0, 0);
                return context.getImageData(0, 0, bitmap.width, bitmap.height);
            };
            const [x, y] = [await decode(first), await decode(second)];
            if (x.width !== y.width || x.height !== y.height) return -1;
            let changed = 0;
            for (let p = 0; p < x.data.length; p += 4) {
                const delta =
                    Math.abs(x.data[p] - y.data[p]) +
                    Math.abs(x.data[p + 1] - y.data[p + 1]) +
                    Math.abs(x.data[p + 2] - y.data[p + 2]);
                if (delta > 48) changed += 1;
            }
            return changed / (x.width * x.height);
        },
        [a.toString("base64"), b.toString("base64")] as const
    );
}

/**
 * Asserts the SuperSplat Editor in `iframe` drew the file: its status bar counts more than zero
 * splats, and its canvas differs from the empty editor's (the same page with no `?load=`, at the
 * iframe's size) on at least `minChangedFraction` of its pixels. The editor renders only through
 * WebGPU: without an adapter (headless Chromium without `E2E_WEBGPU=1`) the case skips with the
 * reason, unless `E2E_REQUIRE_WEBGPU=1` makes that a failure. Returns the splat count and changed
 * fraction for the log.
 */
export async function expectSuperSplatRendered(
    page: Page,
    iframe: Locator,
    what: string,
    minChangedFraction = 0.01
): Promise<{ splats: number; changedFraction: number }> {
    await expect(iframe).toBeVisible({ timeout: 60_000 });
    const frame = await (await iframe.elementHandle())?.contentFrame();
    expect(frame, "the SuperSplat iframe has no document").toBeTruthy();
    const hasAdapter = await frame!.evaluate(async () => {
        const gpu = (navigator as any).gpu;
        return !!gpu && !!(await gpu.requestAdapter().catch(() => null));
    });
    if (!hasAdapter) {
        expect(
            process.env.E2E_REQUIRE_WEBGPU,
            "E2E_REQUIRE_WEBGPU=1 but no WebGPU adapter"
        ).not.toBe("1");
        test.skip(true, "this browser has no WebGPU adapter, which the SuperSplat Editor requires");
    }

    // The first status-bar value is "Splats" (upstream src/ui/status-bar.ts).
    const splatCount = frame!.locator(".status-bar-stat-value").first();
    let splats = 0;
    await expect
        .poll(
            async () => {
                splats = Number(((await splatCount.textContent()) ?? "").replace(/\D/g, "")) || 0;
                return splats;
            },
            {
                message: `the SuperSplat status bar never counted the splats of ${what}`,
                timeout: 90_000,
            }
        )
        .toBeGreaterThan(0);
    await page.waitForTimeout(3_000); // let the camera settle on the loaded scene
    const loaded = await frame!.locator("canvas").first().screenshot();

    const box = await iframe.boundingBox();
    const src = (await iframe.getAttribute("src")) ?? "";
    const empty = await page.context().newPage();
    let baseline: Buffer;
    try {
        await empty.setViewportSize({
            width: Math.round(box!.width),
            height: Math.round(box!.height),
        });
        await empty.goto(new URL(src, page.url()).pathname, { waitUntil: "domcontentloaded" });
        await expect(empty.locator(".status-bar-stat-value").first()).toBeVisible({
            timeout: 60_000,
        });
        await empty.waitForTimeout(3_000);
        baseline = await empty.locator("canvas").first().screenshot();
    } finally {
        await empty.close();
    }
    const changedFraction = await changedPixelFraction(page, loaded, baseline!);
    expect(
        changedFraction,
        `${what}: the editor and the empty editor differ in size`
    ).toBeGreaterThanOrEqual(0);
    expect(
        changedFraction,
        `${what}: the SuperSplat canvas matches the empty editor`
    ).toBeGreaterThanOrEqual(minChangedFraction);
    return { splats, changedFraction };
}

// ---------------------------------------------------------------------------------------------
// Feature switches and a second signed-in user
// ---------------------------------------------------------------------------------------------

/**
 * The deployment's feature switches (`featuresEnabled`, a list or a comma-separated string), read
 * from the app's own cached config (localStorage `vams_cache_config`): what the running application
 * itself reads. Not `/api/secure-config` through `page.request`: that carries no bearer token,
 * answers 401, and every feature then reads as disabled. The entry is written after the app boots,
 * later than `page.goto` resolving, so it is polled to a short deadline while it is absent or
 * empty; an empty list after the deadline is returned as such. The harness's one reader of the
 * cached switches (`cachedFeaturesEnabled` and `featuresEnabled` call it).
 */
export async function featureSwitches(page: Page): Promise<string[]> {
    if (!page.url().startsWith("http")) {
        await page.goto("/", { waitUntil: "domcontentloaded" });
    }
    const deadline = Date.now() + 20_000;
    for (;;) {
        const switches = await page.evaluate(() => {
            try {
                const raw = localStorage.getItem("vams_cache_config");
                const parsed = raw ? JSON.parse(raw) : null;
                const config = parsed?.value ?? parsed ?? {};
                const value = config.featuresEnabled;
                if (Array.isArray(value))
                    return value.filter((v: unknown) => typeof v === "string");
                if (typeof value === "string")
                    return value
                        .split(",")
                        .map((v) => v.trim())
                        .filter(Boolean);
                return null;
            } catch {
                return null;
            }
        });
        if (switches && switches.length) return switches;
        if (Date.now() > deadline) return switches ?? [];
        await page.waitForTimeout(1000);
    }
}

/**
 * Sign a fresh page in through the Amplify Authenticator as another user (the admin state comes
 * from `auth.setup.ts`). Use with `test.use({ storageState: { cookies: [], origins: [] } })` or a
 * new browser context, and read the credentials from the environment, never from the spec.
 */
export async function signInAs(page: Page, username: string, password: string): Promise<void> {
    await page.goto("/", { waitUntil: "domcontentloaded" });
    const userField = page
        .locator('input[name="username"], input[autocomplete="username"], input[type="email"]')
        .first();
    await userField.waitFor({ state: "visible", timeout: 45_000 });
    await userField.fill(username);
    await page.locator('input[name="password"], input[type="password"]').first().fill(password);
    await page.getByRole("button", { name: /sign in/i }).click();
    await expect(page.getByRole("button", { name: username })).toBeVisible({ timeout: 45_000 });
}
