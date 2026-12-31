/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The one navigation registry. Every page link in the web app is declared here (core), in
 * addons/addonNavigation.ts (add-on lane) or in custom/customNavigation.ts (fork lane, shipped
 * empty), and each top-level entry renders in one placement:
 *
 * - `side` (the default): the side navigation (layout/Navigation.tsx);
 * - `profile`: the top-bar profile menu (layout/useProfileMenuItems.ts, rendered by App.tsx).
 *
 * Within each placement the order is core, then add-on, then custom. In the side navigation the
 * add-on lane has two slots: `addonNavMainSections` after the core "Orchestrate & Automate" section
 * (ahead of the divider) and `addonNavAdminSections` after the core "Admin - ..." sections; the
 * fork's entries come after both. In the profile menu the add-on entries of both lists follow the
 * core profile entries, then the fork's.
 *
 * Both placements are filtered by the same `web`-constraint check (`checkWebRoutesAllowed`, one
 * batched `auth/routes` call), so the client derives no permission of its own. A link may also name
 * `requiresApiRoute`: it is then shown only when the API's allowed-routes listing
 * (`GET /auth/routes/api/allowed`, cached by the auth flow) allows that method and path. The link is
 * hidden while the listing is unknown or failed (fail closed); it is advisory only, and the API still
 * enforces every call. Any entry (section, link or group) may also carry
 * `featuresEnabledRestriction`, the deployment's feature switches (the `featuresEnabled` list of the
 * secure config) that must all be on for it to exist; an entry whose switches are off is dropped and
 * its routes are not sent to the check. The switches say which pages a deployment has, not who may
 * open them.
 */

import Synonyms from "../synonyms";
import { addonNavAdminSections, addonNavMainSections } from "../addons/addonNavigation";
import { customNavSections } from "../custom/customNavigation";
import { isApiRouteAllowed } from "../common/constants/authRoutes";
import { featuresEnabled } from "../common/constants/featuresEnabled";
import { DOWNLOAD_QUEUE_PAGE_TITLE } from "../components/zipDownloads/zipDownloads";
import { TRANSFERS_PAGE_TITLE } from "../transfers/copy";
import type { WebRouteCheck } from "../services/webRoutesCheck";
import { API_KEYS_ADMIN_NAV_HREF, API_KEYS_USER_NAV_HREF } from "./activeNavHref";

/** Where a top-level navigation entry renders. */
export type NavPlacement = "side" | "profile";

/** An API route a link needs, checked against the API's allowed-routes listing. */
export interface ApiRouteRequirement {
    method: string;
    path: string;
}

/**
 * A navigation entry: the Cloudscape SideNavigation item shape (`link`, `section`,
 * `expandable-link-group`, `divider`) plus three optional registry fields, which are stripped before
 * an entry reaches Cloudscape.
 *
 * - `placement` applies to a top-level entry; nested items follow their parent. A `profile` entry
 *   is a top-level `link` or a `section` of links (rendered as a menu group headed by its `text`);
 *   other shapes are skipped with a console warning.
 * - `requiresApiRoute` applies to a link.
 * - `featuresEnabledRestriction` applies to any entry: every switch it lists must be enabled.
 *
 * A link's href is its route path with a leading `#` and a trailing `/`; it may carry a `?query`,
 * which the route check ignores.
 */
export interface NavEntry {
    type: "link" | "section" | "expandable-link-group" | "divider" | string;
    text?: string;
    href?: string;
    items?: NavEntry[];
    placement?: NavPlacement;
    requiresApiRoute?: ApiRouteRequirement;
    featuresEnabledRestriction?: string[];
    [key: string]: any;
}

/** The core main-menu entries, above the divider. */
function coreMainNavEntries(): NavEntry[] {
    return [
        {
            type: "link",
            text: "Home",
            href: "#/",
        },
        {
            type: "section",
            text: "Manage",
            items: [
                { type: "link", text: Synonyms.Databases, href: "#/databases/" },
                { type: "link", text: `${Synonyms.Assets} and Files`, href: "#/assets/" },
                { type: "link", text: `Create ${Synonyms.Asset}`, href: "#/upload/" },
            ],
        },
        {
            type: "section",
            text: "Orchestrate & Automate",
            items: [
                { type: "link", text: "Pipelines", href: "#/pipelines/" },
                { type: "link", text: "Workflows", href: "#/workflows/" },
                { type: "link", text: "Executions", href: "#/executions/" },
            ],
        },
    ];
}

/**
 * The core admin-area entries, below the divider. A function because `window.DISABLE_COGNITO` is
 * read at runtime, after the auth flow has loaded the deployment's configuration.
 */
function coreAdminNavEntries(): NavEntry[] {
    return [
        {
            type: "section",
            text: "Admin - Data",
            items: [
                { type: "link", text: "Metadata Schema", href: "#/metadataschema/" },
                { type: "link", text: "Tags Management", href: "#/auth/tags/" },
                // Shown on every deployment the web-route check allows (admins by seed); without the
                // RUNTIMEBUCKETS switch the page lists the buckets read-only.
                { type: "link", text: "Bucket Management", href: "#/buckets/" },
            ],
        },
        {
            type: "section",
            text: "Admin - Compliance",
            items: [
                { type: "link", text: "Compliance Schemas", href: "#/compliance/schemas/" },
                { type: "link", text: "Quarantine", href: "#/compliance/quarantine/" },
                { type: "link", text: "Cascade Approvals", href: "#/compliance/cascades/" },
                { type: "link", text: "Audit Log", href: "#/compliance/audit/" },
            ],
        },
        {
            type: "section",
            text: "Admin - Auth",
            items: [
                {
                    type: "link",
                    text: "Access Control Constraints",
                    href: "#/auth/constraints/",
                },
                { type: "link", text: "Roles", href: "#/auth/roles/" },
                { type: "link", text: "Users in Roles", href: "#/auth/userroles/" },
                ...(!window.DISABLE_COGNITO
                    ? [
                          {
                              type: "link",
                              text: "User Management",
                              href: "#/auth/cognitousers/",
                          },
                      ]
                    : []),
                // Shown when the deployment has Audit Log Search (the AUDITLOGSEARCH switch, on by
                // default) and the API's web-route decision allows the page (admins by seed, others
                // through the audit-reader template). The switch grants nothing.
                {
                    type: "link",
                    text: "Audit Log Search",
                    href: "#/auth/audit-log-search/",
                    featuresEnabledRestriction: [featuresEnabled.AUDITLOGSEARCH],
                },
                {
                    // The tenant-wide view of the API keys page. The web route is the same as the
                    // profile entry's, so the admin decision comes from the API listing.
                    type: "link",
                    text: "API Keys (all users)",
                    href: API_KEYS_ADMIN_NAV_HREF,
                    requiresApiRoute: { method: "GET", path: "/auth/api-keys" },
                },
            ],
        },
    ];
}

/** The core entries of the profile menu: the user's own pages. */
function coreProfileNavEntries(): NavEntry[] {
    return [
        {
            type: "section",
            text: "Your pages",
            placement: "profile",
            items: [
                {
                    // Download as Zip (Processed Download Queue): the deployment has the page only with the ZIPDOWNLOADS switch.
                    // Kept as its own entry (owner 2026-12-31): #/zipdownloads opens the queue on the Transfers page
                    // when the API allows /transfers, and otherwise shows it there, so a role with only this route keeps it.
                    type: "link",
                    text: DOWNLOAD_QUEUE_PAGE_TITLE,
                    href: "#/zipdownloads/",
                    featuresEnabledRestriction: [featuresEnabled.ZIPDOWNLOADS],
                },
                {
                    // Transfers (uploads, downloads, archives): the deployment has the page only with the UPLOADSESSIONS switch
                    type: "link",
                    text: TRANSFERS_PAGE_TITLE,
                    href: "#/transfers/",
                    featuresEnabledRestriction: [featuresEnabled.UPLOADSESSIONS],
                },
                {
                    type: "link",
                    text: "API Key Management",
                    href: API_KEYS_USER_NAV_HREF,
                },
            ],
        },
    ];
}

/** The core entries: main menu, divider, admin area, then the profile entries. */
export function coreNavEntries(): NavEntry[] {
    return [
        ...coreMainNavEntries(),
        { type: "divider" },
        ...coreAdminNavEntries(),
        ...coreProfileNavEntries(),
    ];
}

/**
 * Every entry, in registry order. Filtering this list by placement gives each placement's order:
 * the core profile entries lead (they render only in the profile menu, ahead of the add-on and
 * custom ones), then the side navigation's core main menu, the add-on main-menu sections, the
 * divider, the core admin area, the add-on admin sections, and the fork's entries last.
 */
export function allNavEntries(): NavEntry[] {
    return [
        ...coreProfileNavEntries(),
        ...coreMainNavEntries(),
        ...addonNavMainSections,
        { type: "divider" },
        ...coreAdminNavEntries(),
        ...addonNavAdminSections,
        ...customNavSections,
    ];
}

function placementOf(entry: NavEntry): NavPlacement {
    return entry.placement === "profile" ? "profile" : "side";
}

/**
 * Recursively drops the entries whose `featuresEnabledRestriction` names a switch that is not in
 * `enabledFeatures`; an entry stays only when every switch it lists is on. The field is stripped
 * from the entries kept.
 */
function restrictByFeatures(entries: NavEntry[], enabledFeatures: string[]): NavEntry[] {
    const result: NavEntry[] = [];
    for (const { featuresEnabledRestriction, ...entry } of entries) {
        const restriction = Array.isArray(featuresEnabledRestriction)
            ? featuresEnabledRestriction
            : [];
        if (!restriction.every((feature) => enabledFeatures.includes(feature))) continue;
        result.push(
            Array.isArray(entry.items)
                ? { ...entry, items: restrictByFeatures(entry.items, enabledFeatures) }
                : (entry as NavEntry)
        );
    }
    return result;
}

/**
 * Profile entries already reported as unsupported, so a re-render does not repeat the warning.
 * Keyed by the entry's shape rather than its object, since the feature filter copies entries.
 */
const warnedProfileEntries = new Set<string>();

function warnOnce(entry: NavEntry, parent: string, message: string): void {
    const key = `${parent}|${entry.type}|${entry.text ?? ""}|${entry.href ?? ""}`;
    if (warnedProfileEntries.has(key)) return;
    warnedProfileEntries.add(key);
    console.warn(message);
}

function isSupportedProfileEntry(entry: NavEntry): boolean {
    if (entry.type === "link" && entry.href) return true;
    if (entry.type === "section") return true;
    warnOnce(
        entry,
        "",
        `Navigation entry "${
            entry.text ?? entry.type
        }" is skipped: the profile placement supports a link or a section of links, not "${
            entry.type
        }".`
    );
    return false;
}

/**
 * The registry's top-level entries for a placement, before any check, in registry order, without
 * the entries whose feature switches are not all enabled.
 */
function rawEntriesFor(placement: NavPlacement, enabledFeatures: string[]): NavEntry[] {
    return restrictByFeatures(
        allNavEntries().filter((entry) => placementOf(entry) === placement),
        enabledFeatures
    );
}

/** Whether the API listing allows a link's `requiresApiRoute`; unknown counts as not allowed. */
function apiRequirementMet(entry: NavEntry): boolean {
    if (!entry.requiresApiRoute) return true;
    const { method, path } = entry.requiresApiRoute;
    return isApiRouteAllowed(path, method) === true;
}

/** Drop links whose API requirement is not met and strip the registry-only fields. */
function prepare(entry: NavEntry): NavEntry | null {
    if (entry.type === "link" && !apiRequirementMet(entry)) return null;
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    const { placement, requiresApiRoute, ...rest } = entry;
    if (Array.isArray(entry.items)) {
        rest.items = entry.items.map(prepare).filter((child): child is NavEntry => child !== null);
    }
    return rest;
}

/** A profile section renders as a menu group of links; any other child is skipped with a warning. */
function profileLinksOnly(entry: NavEntry): NavEntry {
    if (entry.type !== "section") return entry;
    const items = (entry.items ?? []).filter((child) => {
        if (child.type === "link" && child.href) return true;
        warnOnce(
            child,
            entry.text ?? "",
            `Navigation entry "${child.text ?? child.type}" in profile section "${
                entry.text
            }" is skipped: a profile section holds links only.`
        );
        return false;
    });
    return { ...entry, items };
}

/**
 * The entries for one placement, in registry order (core, add-on, custom), ready for Cloudscape:
 * entries whose feature switches are not all in `enabledFeatures` are dropped, links whose
 * `requiresApiRoute` the cached API listing does not allow are dropped (an unknown listing drops
 * them too), unsupported profile shapes are skipped with a warning, and the registry-only fields are
 * stripped. Evaluated on every call, so a listing cached after the first render is picked up on the
 * next one (the side navigation and the profile menu render again when a listing is cached).
 */
export function entriesFor(placement: NavPlacement, enabledFeatures: string[] = []): NavEntry[] {
    const raw = rawEntriesFor(placement, enabledFeatures);
    const entries =
        placement === "profile" ? raw.filter(isSupportedProfileEntry).map(profileLinksOnly) : raw;
    return entries.map(prepare).filter((entry): entry is NavEntry => entry !== null);
}

/**
 * A nav href as the route path the router checks: "#/databases/" becomes "/databases" and
 * "#/auth/api-keys/?mode=user" becomes "/auth/api-keys". The root "/" keeps its slash.
 */
export function normaliseHref(href: string): string {
    const path = href.replace("#", "").split("?")[0];
    return path.length > 1 ? path.replace(/\/+$/, "") : path;
}

/**
 * Recursively collects all link hrefs from navigation items,
 * supporting both flat items arrays and nested expandable-link-group items.
 */
export function collectRoutes(items: any[]): WebRouteCheck[] {
    const routes: WebRouteCheck[] = [];
    for (const item of items) {
        if (item.type === "link" && item.href) {
            routes.push({
                method: "GET",
                route__path: normaliseHref(item.href),
            });
        }
        if (item.type === "expandable-link-group" && item.items) {
            routes.push(...collectRoutes(item.items));
        }
        if (item.type === "section" && item.items) {
            routes.push(...collectRoutes(item.items));
        }
    }
    return routes;
}

/**
 * The `web` routes to check for the given placements, collected from every registry entry of those
 * placements whose feature switches are all in `enabledFeatures` (whatever their
 * `requiresApiRoute`), without duplicates. A page the deployment does not have is not checked.
 */
export function webRouteChecksFor(
    placements: NavPlacement[],
    enabledFeatures: string[] = []
): WebRouteCheck[] {
    const seen = new Set<string>();
    const routes: WebRouteCheck[] = [];
    for (const placement of placements) {
        for (const route of collectRoutes(rawEntriesFor(placement, enabledFeatures))) {
            const key = `${route.method} ${route.route__path}`;
            if (!seen.has(key)) {
                seen.add(key);
                routes.push(route);
            }
        }
    }
    return routes;
}

/**
 * Recursively filters navigation items based on allowed routes.
 * A section or expandable-link-group keeps only its allowed items, at any depth, and is removed
 * when none remain. A link is kept if its href is allowed; Home ("/") always is, as the router
 * always allows it.
 */
export function filterNavItems(items: any[], allowedRoutes: any[]): any[] {
    const result: any[] = [];
    for (const item of items) {
        if (item.type === "divider") {
            result.push(item);
            continue;
        }
        if (item.type === "section" || item.type === "expandable-link-group") {
            const filteredChildren = filterNavItems(item.items || [], allowedRoutes);
            if (filteredChildren.some((child) => child.type !== "divider")) {
                result.push({ ...item, items: filteredChildren });
            }
            continue;
        }
        if (item.type === "link" && item.href) {
            const path = normaliseHref(item.href);
            if (path === "/" || allowedRoutes.includes(path)) {
                result.push(item);
            }
            continue;
        }
        // Keep other item types as-is
        result.push(item);
    }

    // Remove trailing dividers and dividers before nothing
    return result.filter((item, index, arr) => {
        if (item.type !== "divider") return true;
        // Remove divider if it's the last item or the next non-divider item doesn't exist
        const remaining = arr.slice(index + 1);
        return remaining.some((r) => r.type !== "divider");
    });
}

/** The entries of a placement the API allowed: `entriesFor` filtered by the allowed `web` paths. */
export function allowedEntriesFor(
    placement: NavPlacement,
    allowedPaths: string[],
    enabledFeatures: string[] = []
): NavEntry[] {
    return filterNavItems(entriesFor(placement, enabledFeatures), allowedPaths);
}
