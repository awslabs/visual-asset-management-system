/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The route table is also the source of the web-route permission list (`POST /auth/routes`) and of the
 * constraint editor's path options, so every entry must address a page that can actually render at that
 * path — a path whose component needs a parameter the path does not declare renders an error page.
 *
 * The rendering tests below cover the two behaviours AppRoutes owns beyond the table itself: the
 * fail-open list used when the permission check is unavailable, and the per-page error boundary that
 * keeps a render error inside the layout instead of blanking the whole app. Pages load through
 * lazyWithRetry, so a page chunk that fails to download once is retried, and one that keeps failing
 * shows the could-not-be-downloaded panel.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { matchRoutes, MemoryRouter } from "react-router-dom";
import { routeTable, AppRoutes } from "./routes";
import { checkWebRoutesAllowed, WebRouteCheck } from "./services/webRoutesCheck";
import { CHUNK_RELOAD_GUARD_KEY } from "./utils/chunkLoadRecovery";

jest.mock("./services/webRoutesCheck", () => ({ checkWebRoutesAllowed: jest.fn() }));

// The layout is Cloudscape's; what matters here is which slot each thing lands in, so the
// navigation slot can be asserted to survive a page that throws.
jest.mock("@cloudscape-design/components/app-layout", () => ({
    __esModule: true,
    default: ({ content, navigation }: any) => (
        <div>
            <div data-testid="layout-navigation">{navigation}</div>
            <div data-testid="layout-content">{content}</div>
        </div>
    ),
}));

jest.mock("./layout/Navigation", () => ({
    Navigation: ({ activeHref }: any) => (
        <div data-testid="side-navigation" data-active-href={activeHref} />
    ),
}));

// Stands in for a page that picks its own highlighted side link (the API keys page does, from its
// resolved mode).
jest.mock("./pages/auth/ApiKeys", () => {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const { useActiveNavHref } = require("./layout/activeNavHref");
    function MockApiKeysPage() {
        useActiveNavHref("#/auth/api-keys/?mode=admin");
        return <div data-testid="api-keys-page" />;
    }
    return { __esModule: true, default: MockApiKeysPage };
});

let mockLandingThrows = false;
jest.mock("./pages/LandingPage", () => ({
    __esModule: true,
    default: () => {
        if (mockLandingThrows) {
            throw new Error("landing page render exploded");
        }
        return <div data-testid="landing-page" />;
    },
}));

jest.mock("./pages/PipelinesPage2", () => ({
    __esModule: true,
    default: () => <div data-testid="pipelines-page" />,
}));

// A page module whose factory throws is not cached by Jest, so each import() of it runs the
// factory again; that lets a test fail a page's "chunk download" a set number of times. Each
// page is used by one test only, because React.lazy keeps the first result it resolves.
const mockChunkError = (page: string) =>
    new TypeError(
        `Failed to fetch dynamically imported module: http://localhost/assets/${page}.js`
    );
let mockExecutionsChunkFailures = 0;
jest.mock("./pages/ExecutionsPage", () => {
    if (mockExecutionsChunkFailures > 0) {
        mockExecutionsChunkFailures -= 1;
        throw mockChunkError("ExecutionsPage-abc123");
    }
    return { __esModule: true, default: () => <div data-testid="executions-page" /> };
});
let mockDatabasesChunkFailures = 0;
jest.mock("./pages/Databases", () => {
    if (mockDatabasesChunkFailures > 0) {
        mockDatabasesChunkFailures -= 1;
        throw mockChunkError("Databases-abc123");
    }
    return { __esModule: true, default: () => <div data-testid="databases-page" /> };
});

const mockCheckWebRoutesAllowed = checkWebRoutesAllowed as jest.MockedFunction<
    typeof checkWebRoutesAllowed
>;

const pageFor = (path: string) => routeTable.find((route) => route.path === path)?.Page;

/** Names of the parameters a path declares, e.g. "/a/:b/c" -> ["b"]. */
const paramNames = (path: string) =>
    path
        .split("/")
        .filter((segment) => segment.startsWith(":"))
        .map((segment) => segment.slice(1));

/** A concrete URL for a path template, with a recognisable value per declared parameter. */
const concreteUrlFor = (path: string) =>
    path
        .split("/")
        .map((segment) => {
            if (segment.startsWith(":")) return `val-${segment.slice(1)}`;
            if (segment === "*") return "some/nested/file.glb";
            return segment;
        })
        .join("/");

/** Entries serving `page` from a path that does not declare every one of `params`. */
function pathsMissingParams(
    table: { path: string; Page: React.FC }[],
    page: React.FC | undefined,
    params: string[]
): string[] {
    return table
        .filter((route) => route.Page === page)
        .filter((route) => params.some((name) => !route.path.includes(`:${name}`)))
        .map((route) => route.path);
}

describe("routeTable", () => {
    it("highlights the Assets and Files navigation item on every search route", () => {
        // Navigation matches activeHref to a nav item href by string equality, so a search route
        // whose active value is "/" lights up Home while the search page is open.
        const searchPage = pageFor("/assets");
        const searchRoutes = routeTable.filter((route) => route.Page === searchPage);
        expect(searchRoutes.map((route) => route.path)).toEqual(
            expect.arrayContaining([
                "/search",
                "/search/:databaseId/assets",
                "/assets",
                "/databases/:databaseId/assets",
            ])
        );
        for (const route of searchRoutes) {
            expect(route.active).toBe("#/assets/");
        }
    });

    it("resolves /workflows/create to a page that needs no route parameters", () => {
        // Workflows are database-scoped: the builder reads :databaseId from the path and renders
        // "Missing Database ID" without one, so an unscoped create path must not point at it.
        const matched = matchRoutes([{ path: "/workflows/create" }], "/workflows/create");
        expect(matched?.[0].params).toEqual({});
        expect(pageFor("/workflows/create")).toBe(pageFor("/workflows"));
        expect(pageFor("/workflows/create")).not.toBe(
            pageFor("/databases/:databaseId/workflows/create")
        );
    });

    it("declares :databaseId on every path the workflow builder serves", () => {
        const builder = pageFor("/databases/:databaseId/workflows/create");
        for (const route of routeTable.filter((r) => r.Page === builder)) {
            expect(route.path).toContain(":databaseId");
        }
    });

    it.each(routeTable.filter((route) => route.path !== "*").map((route) => route.path))(
        "matches %s back to its own page with every declared parameter bound",
        (path) => {
            const matched = matchRoutes(routeTable as any, concreteUrlFor(path));
            expect(matched).not.toBeNull();
            const leaf = matched![matched!.length - 1];
            expect((leaf.route as any).Page).toBe(pageFor(path));
            for (const name of paramNames(path)) {
                expect(leaf.params[name]).toBe(`val-${name}`);
            }
        }
    );

    it.each([
        ["/databases/db1/pipelines/create", { databaseId: "db1" }],
        ["/databases/db1/pipelines/p1/templates/create", { databaseId: "db1", pipelineId: "p1" }],
        ["/databases/db1/workflows/create", { databaseId: "db1" }],
    ])("ranks the static create segment in %s above the id parameter", (url, expected) => {
        // Reordering the table so an :id route out-ranks its sibling "create" route would load
        // the edit page with id === "create" — the suite must not stay green for that.
        const matched = matchRoutes(routeTable as any, url as string);
        const leaf = matched![matched!.length - 1];
        expect(leaf.params).toEqual(expected);
    });

    it("serves the asset page only under a database", () => {
        // The asset page reads databaseId from the path; without it the page has no asset to load.
        expect(routeTable.map((route) => route.path)).not.toContain("/assets/:assetId");
        expect(pageFor("/databases/:databaseId/assets/:assetId")).toBeDefined();
    });

    it("routes /executions/:executionId to the execution detail page, not the board", () => {
        const matched = matchRoutes(routeTable as any, "/executions/exec-1");
        const leaf = matched![matched!.length - 1];
        expect((leaf.route as any).Page).toBe(pageFor("/executions/:executionId"));
        expect((leaf.route as any).Page).not.toBe(pageFor("/executions"));
        expect(leaf.params.executionId).toBe("exec-1");
    });

    // Each orchestration route shell renders a "Missing ..." panel when one of these is absent,
    // so no path may serve that shell without declaring them. Keyed by a sample path rather
    // than by component, because the components are lazy.
    it.each([
        ["/databases/:databaseId/pipelines/create", ["databaseId"]],
        ["/databases/:databaseId/pipelines/:pipelineId/templates", ["databaseId", "pipelineId"]],
        [
            "/databases/:databaseId/pipelines/:pipelineId/templates/create",
            ["databaseId", "pipelineId"],
        ],
        ["/databases/:databaseId/workflows/create", ["databaseId"]],
        ["/databases/:databaseId/workflows/:workflowId/triggers", ["databaseId", "workflowId"]],
        ["/executions/:executionId", ["executionId"]],
    ])("only serves the page behind %s from paths declaring %p", (samplePath, params) => {
        expect(
            pathsMissingParams(routeTable, pageFor(samplePath as string), params as string[])
        ).toEqual([]);
    });

    it("positive control: the parameter guard flags a path that omits a required parameter", () => {
        // Without this, an assertion of "no offending paths" would also pass if the filter
        // resolved nothing at all.
        const page = pageFor("/executions/:executionId");
        const badTable = [{ path: "/executions", Page: page as React.FC, active: "/" }];
        expect(pathsMissingParams(badTable, page, ["executionId"])).toEqual(["/executions"]);
    });
});

/**
 * Side navigation highlights a link only when a route's `active` value equals that link's href
 * exactly, and the nav hrefs are hash routes with a trailing slash ("#/", "#/assets/").
 */
describe("routeTable active highlight", () => {
    const activeFor = (path: string) => routeTable.find((route) => route.path === path)?.active;

    it.each([
        ["/", "#/"],
        ["/search", "#/assets/"],
        ["/databases/:databaseId/assets/:assetId", "#/assets/"],
        ["/databases/:databaseId/assets/:assetId/download", "#/assets/"],
        ["/metadataschema", "#/metadataschema/"],
        ["/metadataschema/:databaseId", "#/metadataschema/"],
    ])("highlights the matching nav link for %s", (path, href) => {
        expect(activeFor(path)).toBe(href);
    });

    it("uses a hash href for every routed page", () => {
        const notHash = routeTable
            .filter((route) => route.path !== "*")
            .filter((route) => !route.active.startsWith("#/"))
            .map((route) => route.path);
        expect(notHash).toEqual([]);
    });
});

describe("AppRoutes", () => {
    /** Resolve the permission check by allowing only the given route paths. */
    function allowRoutes(...allowedPaths: string[]) {
        mockCheckWebRoutesAllowed.mockImplementation(async (routes: WebRouteCheck[]) =>
            routes.filter((route) => allowedPaths.includes(route.route__path))
        );
    }

    function renderAt(pathname: string) {
        return render(
            <MemoryRouter initialEntries={[pathname]}>
                <AppRoutes navigationOpen={true} setNavigationOpen={jest.fn()} user={undefined} />
            </MemoryRouter>
        );
    }

    beforeEach(() => {
        jest.clearAllMocks();
        mockLandingThrows = false;
    });

    it("shows the could-not-check panel on a gated route when the permission check fails", async () => {
        const consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
        try {
            mockCheckWebRoutesAllowed.mockRejectedValue(new Error("routes check unavailable"));

            renderAt("/pipelines");

            await waitFor(() =>
                expect(screen.getByText("Page access could not be checked")).toBeInTheDocument()
            );
            // Neither the gated page nor a silent fall-through to the landing page.
            expect(screen.queryByTestId("pipelines-page")).not.toBeInTheDocument();
            expect(screen.queryByTestId("landing-page")).not.toBeInTheDocument();
            expect(screen.getByTestId("side-navigation")).toBeInTheDocument();
        } finally {
            consoleError.mockRestore();
        }
    });

    it("still renders the landing page at / when the permission check fails", async () => {
        const consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
        try {
            mockCheckWebRoutesAllowed.mockRejectedValue(new Error("routes check unavailable"));

            renderAt("/");

            await waitFor(() => expect(screen.getByTestId("landing-page")).toBeInTheDocument());
            expect(screen.queryByText("Page access could not be checked")).not.toBeInTheDocument();
        } finally {
            consoleError.mockRestore();
        }
    });

    it("Retry runs the check again and opens the page once it succeeds", async () => {
        const consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
        try {
            mockCheckWebRoutesAllowed.mockRejectedValueOnce(new Error("routes check unavailable"));
            allowRoutes("/pipelines");

            renderAt("/pipelines");

            fireEvent.click(await screen.findByText("Retry"));

            await waitFor(() => expect(screen.getByTestId("pipelines-page")).toBeInTheDocument());
            expect(screen.queryByText("Page access could not be checked")).not.toBeInTheDocument();
        } finally {
            consoleError.mockRestore();
        }
    });

    it("shows a no-access panel, not the landing page, for a route the role does not allow", async () => {
        allowRoutes("/databases");

        renderAt("/pipelines");

        await waitFor(() =>
            expect(screen.getByText("You do not have access to this page")).toBeInTheDocument()
        );
        expect(screen.queryByTestId("pipelines-page")).not.toBeInTheDocument();
        expect(screen.queryByTestId("landing-page")).not.toBeInTheDocument();
        expect(screen.getByText("Go to Home")).toBeInTheDocument();
    });

    it("shows a not-found panel for an unknown route", async () => {
        allowRoutes("/pipelines");

        renderAt("/no-such-page");

        await waitFor(() => expect(screen.getByText("Page not found")).toBeInTheDocument());
        expect(screen.queryByTestId("landing-page")).not.toBeInTheDocument();
    });

    it("shows the landing page at / for any role", async () => {
        allowRoutes(/* none */);

        renderAt("/");

        await waitFor(() => expect(screen.getByTestId("landing-page")).toBeInTheDocument());
        expect(screen.queryByText("You do not have access to this page")).not.toBeInTheDocument();
    });

    it("positive control: renders the gated page when the permission check allows it", async () => {
        // Proves the assertion above is about the fail-open list rather than about a harness
        // that never renders a gated page at all.
        allowRoutes("/pipelines");

        renderAt("/pipelines");

        await waitFor(() => expect(screen.getByTestId("pipelines-page")).toBeInTheDocument());
        expect(screen.queryByTestId("landing-page")).not.toBeInTheDocument();
    });

    it("contains a page render error inside the layout instead of blanking the app", async () => {
        const consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
        try {
            mockLandingThrows = true;
            allowRoutes("/");

            renderAt("/");

            await waitFor(() =>
                expect(screen.getByText("Something went wrong on this page")).toBeInTheDocument()
            );
            // The shell survives: the navigation slot is still populated, and there is a way out.
            expect(screen.getByTestId("side-navigation")).toBeInTheDocument();
            expect(screen.getByText("Go to Home")).toBeInTheDocument();
        } finally {
            consoleError.mockRestore();
        }
    });

    it("retries a page whose code chunk failed to download once and renders it", async () => {
        const consoleWarn = jest.spyOn(console, "warn").mockImplementation(() => {});
        try {
            mockExecutionsChunkFailures = 1;
            allowRoutes("/executions");

            renderAt("/executions");

            expect(
                await screen.findByTestId("executions-page", undefined, { timeout: 4000 })
            ).toBeInTheDocument();
            expect(mockExecutionsChunkFailures).toBe(0);
            expect(screen.queryByText("Something went wrong on this page")).not.toBeInTheDocument();
        } finally {
            consoleWarn.mockRestore();
        }
    });

    it("says the page could not be downloaded, with Reload, when its chunk keeps failing", async () => {
        const consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
        const consoleWarn = jest.spyOn(console, "warn").mockImplementation(() => {});
        try {
            // An automatic reload already happened moments ago, so the guard stops another one
            // and the failure reaches the page's error boundary.
            window.sessionStorage.setItem(CHUNK_RELOAD_GUARD_KEY, String(Date.now()));
            mockDatabasesChunkFailures = 100;
            allowRoutes("/databases");

            renderAt("/databases");

            expect(
                await screen.findByText("This page could not be downloaded", undefined, {
                    timeout: 4000,
                })
            ).toBeInTheDocument();
            expect(screen.queryByText("Something went wrong on this page")).not.toBeInTheDocument();
            expect(screen.getByTestId("side-navigation")).toBeInTheDocument();
            expect(screen.getByText("Go to Home")).toBeInTheDocument();

            // Reload clears the guard so the next chunk failure may reload again.
            fireEvent.click(screen.getByRole("button", { name: "Reload" }));
            expect(window.sessionStorage.getItem(CHUNK_RELOAD_GUARD_KEY)).toBeNull();
        } finally {
            mockDatabasesChunkFailures = 0;
            window.sessionStorage.removeItem(CHUNK_RELOAD_GUARD_KEY);
            consoleError.mockRestore();
            consoleWarn.mockRestore();
        }
    });

    it("highlights the side link a page chooses from its own state", async () => {
        allowRoutes("/auth/api-keys");

        renderAt("/auth/api-keys");

        await waitFor(() => expect(screen.getByTestId("api-keys-page")).toBeInTheDocument());
        await waitFor(() =>
            expect(screen.getByTestId("side-navigation")).toHaveAttribute(
                "data-active-href",
                "#/auth/api-keys/?mode=admin"
            )
        );
    });

    it("positive control: a page that chooses nothing keeps its route's active href", async () => {
        allowRoutes("/pipelines");

        renderAt("/pipelines");

        await waitFor(() => expect(screen.getByTestId("pipelines-page")).toBeInTheDocument());
        expect(screen.getByTestId("side-navigation")).toHaveAttribute(
            "data-active-href",
            "#/pipelines/"
        );
    });

    it("positive control: no error panel when the page renders normally", async () => {
        allowRoutes("/");

        renderAt("/");

        await waitFor(() => expect(screen.getByTestId("landing-page")).toBeInTheDocument());
        expect(screen.queryByText("Something went wrong on this page")).not.toBeInTheDocument();
    });
});
