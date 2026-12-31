/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Bucket Management (#1735), on the Tailwind + Radix kit. The page lists every registration
 * GET /buckets answers with showInactive=true, a page at a time with Load more. Without the
 * RUNTIMEBUCKETS switch it is read-only and says so; with it Register and the row actions appear, each
 * offered from the switch, the API's route listing and the row's state, and hidden only by a per-row
 * decision the API sent. Every mutation is confirmed with a toast and a refusal is shown inline with
 * the API's message and as a toast. No Cloudscape component is rendered.
 */

import React from "react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { RuntimeConfigContext } from "../context/RuntimeConfigContext";
import BucketManagement from "./BucketManagement";
import {
    accessPolicyOf,
    ACTIVE_ROW,
    ALL_ALLOWED,
    DISABLED_ROW,
    DISCONNECTED_ROW,
    PASSED_RUN,
    PENDING_ROW,
    shownText,
    spokenBy,
    STATIC_ROW,
} from "../features/buckets/bucketRegistrations.testdata";

jest.mock("../services/APIService", () => ({
    fetchBucketRegistrations: jest.fn(),
    fetchBucketRegistration: jest.fn(),
    registerBucket: jest.fn(),
    updateBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
    deleteBucketRegistration: jest.fn(),
    fetchAllDatabases: jest.fn(),
    fetchBucketAccessPolicy: jest.fn(),
}));

let mockRoutes: {
    loading: boolean;
    failed: boolean;
    allow: (method: string, path: string) => boolean;
} = { loading: false, failed: false, allow: () => true };
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: mockRoutes.loading,
        failed: mockRoutes.failed,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            !mockRoutes.loading && mockRoutes.allow(method, path),
    }),
}));

const mockToast = {
    success: jest.fn(),
    error: jest.fn(),
    info: jest.fn(),
    warning: jest.fn(),
    notify: jest.fn(),
    dismiss: jest.fn(),
    dismissAll: jest.fn(),
    toasts: [],
};
jest.mock("../features/orchestration/components/ToastProvider", () => ({
    ...jest.requireActual("../features/orchestration/components/ToastProvider"),
    useToast: () => mockToast,
}));

const api = jest.requireMock("../services/APIService");

/** A promise the test answers when it chooses. */
const deferred = () => {
    let resolve: (value: unknown) => void = () => undefined;
    const promise = new Promise((done) => {
        resolve = done;
    });
    return { promise, resolve };
};

const ON = ["RUNTIMEBUCKETS"];

const renderPage = (featuresEnabled: string[], path = "/buckets/") =>
    render(
        <MemoryRouter initialEntries={[path]}>
            <RuntimeConfigContext.Provider value={{ featuresEnabled }}>
                <BucketManagement />
            </RuntimeConfigContext.Provider>
        </MemoryRouter>
    );

const openActionsFor = async (user: ReturnType<typeof userEvent.setup>, label: string) => {
    screen.getByLabelText(`Actions for ${label}`).focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("menu");
};
const menuLabels = () => screen.getAllByRole("menuitem").map((item) => item.textContent);
const chooseAction = async (
    user: ReturnType<typeof userEvent.setup>,
    location: string,
    action: string
) => {
    await openActionsFor(user, location);
    await user.click(screen.getByRole("menuitem", { name: action }));
    return screen.findByRole("dialog");
};
/** The registration with a latest run that passed for its current settings, as `GET /buckets/{id}` answers. */
const withPassedRun = (row: Record<string, unknown>) => [
    true,
    {
        ...row,
        validation: {
            runId: "run-1",
            state: "passed",
            current: true,
            finishedAt: "2027-01-05T09:02:00Z",
            checks: [],
        },
    },
];
/** The Enable dialog's confirm, once the dialog has read the registration's latest run. */
const enableConfirm = async (dialog: HTMLElement) => {
    const confirm = within(dialog).getByTestId("confirm-enable-bucket-button");
    await waitFor(() => expect(confirm).not.toHaveAttribute("aria-disabled"));
    return confirm;
};

beforeEach(() => {
    jest.clearAllMocks();
    mockRoutes = { loading: false, failed: false, allow: () => true };
    api.fetchBucketRegistrations.mockResolvedValue([
        true,
        { Items: [STATIC_ROW, PENDING_ROW, DISABLED_ROW], NextToken: null },
    ]);
    api.fetchAllDatabases.mockResolvedValue([{ databaseId: "lidar" }]);
    api.fetchBucketRegistration.mockResolvedValue([true, { ...PENDING_ROW, validation: null }]);
});

describe("Bucket Management list", () => {
    it("lists every registration, inactive ones included, with source, status and history", async () => {
        renderPage(ON);
        await screen.findByText("scans");
        expect(api.fetchBucketRegistrations).toHaveBeenCalledWith(
            expect.objectContaining({ pageSize: 100 })
        );
        const table = screen.getByTestId("bucket-table");
        expect(within(table).getAllByText("Added at run time").length).toBe(2);
        expect(within(table).getByText("Deployment configuration")).toBeInTheDocument();
        expect(within(table).getByText("Pending")).toBeInTheDocument();
        expect(within(table).getByText("Disabled")).toBeInTheDocument();
        expect(
            within(table)
                .getAllByTestId("bucket-history")
                .map((line) => line.textContent)
        ).toContain("Registered on 2027-01-05");
    });

    it("renders no Cloudscape component: the page is built on the Tailwind kit", async () => {
        const { container } = renderPage(ON);
        await screen.findByText("scans");
        expect(container.querySelector("[class*='awsui_']")).toBeNull();
        // The orchestration page shell: its root class carries the kit's typography and spacing.
        expect(screen.getByTestId("bucket-management")).toHaveClass(
            "orchestration-root",
            "orchestration-page"
        );
        expect(
            screen.getByRole("heading", { level: 1, name: "Bucket Management (3)" })
        ).toBeInTheDocument();
        expect(screen.getByRole("table", { name: "Buckets" })).toBeInTheDocument();
    });

    it("shows the count in parentheses after the title, as the other list pages' headers do", async () => {
        renderPage(ON);
        await screen.findByText("scans");
        // Inside the h1, as a Cloudscape Header counter is (the Databases page), so the heading's
        // name carries it, in the Header counter's colour and weight.
        const heading = screen.getByRole("heading", { level: 1 });
        expect(heading).toHaveAccessibleName("Bucket Management (3)");
        const counter = within(heading).getByTestId("bucket-counter");
        expect(counter).toHaveTextContent("(3)");
        expect(counter).toHaveClass("font-normal", "text-text-counter");
        // The visible counter is not a live region; the count in words is a hidden polite status.
        expect(heading.closest("[role='status'], [aria-live]")).toBeNull();
        expect(within(heading).queryByRole("status")).toBeNull();
        const announcement = screen.getByTestId("bucket-count-announcement");
        expect(announcement).toHaveAttribute("role", "status");
        expect(announcement).toHaveClass("sr-only");
        expect(announcement).toHaveTextContent("3 buckets");
        // The separate count line is gone, and no paging note shows without more pages.
        expect(screen.queryByTestId("bucket-count")).not.toBeInTheDocument();
        expect(screen.queryByTestId("bucket-paging-note")).not.toBeInTheDocument();
    });

    it("shows no count while the first page loads, after a failed load or with no rows", async () => {
        let answer: (value: unknown) => void = () => undefined;
        api.fetchBucketRegistrations.mockImplementation(
            () =>
                new Promise((resolve) => {
                    answer = resolve;
                })
        );
        const { unmount } = renderPage(ON);
        expect(await screen.findByTestId("bucket-loading")).toBeInTheDocument();
        expect(screen.getByRole("heading", { level: 1 })).toHaveAccessibleName("Bucket Management");
        expect(screen.queryByTestId("bucket-counter")).not.toBeInTheDocument();
        expect(screen.getByTestId("bucket-count-announcement")).toHaveTextContent("");
        await act(async () => answer([true, { Items: [], NextToken: null }]));
        expect(await screen.findByTestId("bucket-empty")).toBeInTheDocument();
        expect(screen.queryByTestId("bucket-counter")).not.toBeInTheDocument();
        expect(screen.getByTestId("bucket-count-announcement")).toHaveTextContent("");
        unmount();

        api.fetchBucketRegistrations.mockResolvedValue([false, "Not Authorized", 403]);
        renderPage(ON);
        expect(await screen.findByTestId("bucket-load-error")).toBeInTheDocument();
        expect(screen.getByRole("heading", { level: 1 })).toHaveAccessibleName("Bucket Management");
        expect(screen.queryByTestId("bucket-counter")).not.toBeInTheDocument();
        expect(screen.getByTestId("bucket-count-announcement")).toHaveTextContent("");
    });

    it("counts the matches over the loaded rows, with + while more pages remain", async () => {
        // Answered by the token, so a failed step leaves no queued answer for the next test.
        api.fetchBucketRegistrations.mockImplementation(
            async ({ startingToken }: { startingToken?: string }) =>
                startingToken
                    ? [true, { Items: [DISABLED_ROW], NextToken: null }]
                    : [true, { Items: [STATIC_ROW, PENDING_ROW], NextToken: "token-2" }]
        );
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const heading = () => screen.getByRole("heading", { level: 1 });
        expect(heading()).toHaveAccessibleName("Bucket Management (2+)");
        await user.type(screen.getByRole("textbox", { name: "Search buckets" }), "scan");
        expect(heading()).toHaveAccessibleName("Bucket Management (1/2+)");
        expect(screen.getByTestId("bucket-count-announcement")).toHaveTextContent(
            "1 of 2 buckets match (more to load)"
        );
        // The note that the search, filters and sorting cover the loaded rows sits by Load more.
        const loadMore = screen.getByRole("button", { name: "Load more" });
        expect(loadMore.parentElement).toContainElement(screen.getByTestId("bucket-paging-note"));
        await user.clear(screen.getByRole("textbox", { name: "Search buckets" }));
        await user.click(loadMore);
        await screen.findByText("photos");
        expect(heading()).toHaveAccessibleName("Bucket Management (3)");
        expect(screen.queryByTestId("bucket-paging-note")).not.toBeInTheDocument();
    });

    it("announces the count in words when a search or a filter changes it", async () => {
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const announcement = screen.getByTestId("bucket-count-announcement");
        expect(announcement).toHaveTextContent("3 buckets");
        await user.selectOptions(screen.getByRole("combobox", { name: "Source" }), "static");
        // The same polite status element, with the new count in it.
        expect(screen.getByTestId("bucket-count-announcement")).toBe(announcement);
        expect(announcement).toHaveTextContent("1 of 3 buckets match");
        expect(screen.getByTestId("bucket-counter")).toHaveTextContent("(1/3)");
        await user.selectOptions(screen.getByRole("combobox", { name: "Source" }), "");
        expect(announcement).toHaveTextContent("3 buckets");
        expect(screen.getByTestId("bucket-counter")).toHaveTextContent("(3)");
        // A search that every loaded row matches hides nothing: the plain count, as the Databases
        // table shows it.
        await user.type(screen.getByRole("textbox", { name: "Search buckets" }), "s");
        expect(announcement).toHaveTextContent("3 of 3 buckets match");
        expect(screen.getByTestId("bucket-counter")).toHaveTextContent(/^\(3\)$/);
    });

    it("is read-only without the switch, says why in one line and makes no run-time call", async () => {
        renderPage([]);
        await screen.findByText("scans");
        expect(screen.getByTestId("bucket-read-only")).toHaveTextContent(
            "Run-time bucket registration is not turned on for this deployment"
        );
        expect(screen.queryByTestId("register-bucket-button")).not.toBeInTheDocument();
        expect(screen.queryByLabelText("Actions for scans/lidar/")).not.toBeInTheDocument();
        expect(screen.queryByRole("columnheader", { name: "Actions" })).not.toBeInTheDocument();
        for (const call of [
            "registerBucket",
            "updateBucketRegistration",
            "validateBucketRegistration",
            "deleteBucketRegistration",
            "fetchBucketRegistration",
            "fetchBucketAccessPolicy",
        ]) {
            expect(api[call]).not.toHaveBeenCalled();
        }
    });

    it("offers Register and the row actions with the switch, and keeps configuration rows read-only", async () => {
        renderPage(ON);
        await screen.findByText("scans");
        expect(screen.queryByTestId("bucket-read-only")).not.toBeInTheDocument();
        expect(screen.getByTestId("register-bucket-button")).not.toHaveAttribute("aria-disabled");
        expect(screen.getByText("Defined in the deployment configuration")).toBeInTheDocument();
        expect(screen.queryByLabelText("Actions for vams-assets/")).not.toBeInTheDocument();
        expect(screen.getByLabelText("Actions for scans/lidar/")).toBeInTheDocument();
    });

    it("greys Register with the route listing's reason, and shows the loading state while the check loads", async () => {
        mockRoutes.allow = (method, path) => !(method === "POST" && path === "/buckets/register");
        const { unmount } = renderPage(ON);
        await screen.findByText("scans");
        // Greyed with a reason, it stays focusable (aria-disabled) and is announced with the reason.
        const register = screen.getByTestId("register-bucket-button");
        expect(register).toHaveAttribute("aria-disabled", "true");
        expect(register).toHaveAttribute(
            "aria-description",
            "Your role does not allow registering buckets."
        );
        unmount();
        mockRoutes = { loading: true, failed: false, allow: () => true };
        const loading = renderPage(ON);
        await screen.findByText("scans");
        // While the listing loads: no greyed button that reads as a refusal, but the kit's busy
        // skeleton in its place, named with the site's loading text.
        expect(screen.queryByTestId("register-bucket-button")).not.toBeInTheDocument();
        const pending = screen.getByTestId("register-bucket-loading");
        expect(pending).toHaveAttribute("aria-busy", "true");
        expect(pending).toHaveAttribute("role", "status");
        expect(pending).toHaveAccessibleName("Checking your permissions.");
        // Once the listing answers, the button takes its place.
        mockRoutes = { loading: false, failed: false, allow: () => true };
        loading.rerender(
            <MemoryRouter initialEntries={["/buckets/"]}>
                <RuntimeConfigContext.Provider value={{ featuresEnabled: ON }}>
                    <BucketManagement />
                </RuntimeConfigContext.Provider>
            </MemoryRouter>
        );
        expect(await screen.findByTestId("register-bucket-button")).not.toHaveAttribute(
            "aria-disabled"
        );
        expect(screen.queryByTestId("register-bucket-loading")).not.toBeInTheDocument();
        // A failed listing still greys it with the reason to try again.
        mockRoutes = { loading: false, failed: true, allow: () => false };
        loading.rerender(
            <MemoryRouter initialEntries={["/buckets/"]}>
                <RuntimeConfigContext.Provider value={{ featuresEnabled: ON }}>
                    <BucketManagement />
                </RuntimeConfigContext.Provider>
            </MemoryRouter>
        );
        expect(screen.getByTestId("register-bucket-button")).toHaveAttribute(
            "aria-description",
            expect.stringContaining("could not be checked")
        );
    });

    it("lines the filter row up with the cards at a tablet width the side navigation narrows", async () => {
        // The content measures 447 px (a 768 px tablet with the navigation open): the list shows
        // cards, and the search row and the two filters in two equal halves span its width.
        const original = (globalThis as any).ResizeObserver;
        (globalThis as any).ResizeObserver = class {
            private callback: (entries: unknown[]) => void;
            constructor(callback: (entries: unknown[]) => void) {
                this.callback = callback;
            }
            observe() {
                this.callback([{ contentRect: { width: 447 } }]);
            }
            unobserve() {
                return undefined;
            }
            disconnect() {
                return undefined;
            }
        };
        try {
            renderPage(ON);
            await screen.findByText("scans");
            // The stacked toolbar and the filters in two equal halves are measured in the browser by
            // the tracked look case of e2e/buckets.spec.ts.
            expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", "cards");
            expect(screen.getByTestId("bucket-toolbar")).toBeInTheDocument();
            expect(
                within(screen.getByTestId("bucket-filters")).getAllByRole("combobox")
            ).toHaveLength(2);
        } finally {
            (globalThis as any).ResizeObserver = original;
        }
    });

    it("shows a restricted role only the actions the API allows on each row", async () => {
        const NONE = { update: false, validate: false, delete: false };
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            {
                Items: [
                    { ...PENDING_ROW, permissions: NONE },
                    { ...DISABLED_ROW, permissions: { ...NONE, delete: true } },
                    // A row answered without per-row decisions offers nothing either.
                    {
                        ...PENDING_ROW,
                        bucketId: "dddddddd-4444-4444-8444-444444444444",
                        bucketName: "drafts",
                        permissions: undefined,
                    },
                ],
            },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        expect(screen.queryByLabelText("Actions for scans/lidar/")).not.toBeInTheDocument();
        expect(screen.queryByLabelText("Actions for drafts/lidar/")).not.toBeInTheDocument();
        await openActionsFor(user, "photos/");
        expect(menuLabels()).toEqual(["Delete"]);
    });

    it("hides a row action only when the API's per-row decision refuses it", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            {
                Items: [
                    PENDING_ROW,
                    {
                        ...DISABLED_ROW,
                        permissions: { update: true, validate: true, delete: false },
                    },
                ],
            },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await openActionsFor(user, "scans/lidar/");
        expect(menuLabels()).toEqual([
            "Edit settings",
            "Validate",
            "Access policy",
            "Enable",
            "Disable",
            "Delete",
        ]);
        await user.keyboard("{Escape}");
        await openActionsFor(user, "photos/");
        expect(menuLabels()).toEqual(["Edit settings", "Validate", "Enable", "Disable"]);
    });

    it("greys what the row's state does not take, with the reason the API would answer", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            { Items: [ACTIVE_ROW, DISCONNECTED_ROW] },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("renders");
        await openActionsFor(user, "renders/out/");
        const reasonOf = (name: string) =>
            screen.getByRole("menuitem", { name }).getAttribute("aria-description");
        expect(reasonOf("Enable")).toBe("The bucket is already enabled.");
        expect(reasonOf("Delete")).toBe("Disable the bucket before you delete it.");
        expect(reasonOf("Disable")).toBeNull();
        await user.keyboard("{Escape}");
        await openActionsFor(user, "archive/old/");
        expect(reasonOf("Edit settings")).toBe(
            "This registration was deleted. Register the same bucket and prefix again to bring it back."
        );
        // A greyed item does nothing.
        await user.click(screen.getByRole("menuitem", { name: "Edit settings" }));
        expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });

    it("shows the settings as chips: accelerated and the KMS key id with its ARN", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([true, { Items: [STATIC_ROW, ACTIVE_ROW] }]);
        renderPage(ON);
        await screen.findByText("renders");
        expect(screen.getByText("VAMS default")).toBeInTheDocument();
        expect(screen.getByText("Accelerated")).toBeInTheDocument();
        // The id truncates inside its chip; the chip carries the full ARN as its title.
        expect(
            screen.getByText("KMS key 0a1b2c3d-1111-4222-8333-444455556666").closest("[title]")
        ).toHaveAttribute("title", ACTIVE_ROW.bucketKmsKeyArn);
    });

    it("shows the API's message when the list cannot be loaded, and Retry reads it again", async () => {
        api.fetchBucketRegistrations.mockResolvedValueOnce([false, "Not Authorized", 403]);
        const user = userEvent.setup();
        renderPage(ON);
        const error = await screen.findByTestId("bucket-load-error");
        expect(error).toHaveTextContent("Could not load the buckets: Not Authorized");
        expect(within(error).getByRole("alert")).toBeInTheDocument();
        await user.click(within(error).getByRole("button", { name: "Retry" }));
        await screen.findByText("scans");
        expect(screen.queryByTestId("bucket-load-error")).not.toBeInTheDocument();
    });

    it("filters by text, source and status, says when nothing matches and clears", async () => {
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.type(screen.getByRole("textbox", { name: "Search buckets" }), "photo");
        expect(screen.queryByText("scans")).not.toBeInTheDocument();
        expect(screen.getByText("photos")).toBeInTheDocument();
        expect(screen.getByTestId("bucket-counter")).toHaveTextContent("(1/3)");
        expect(screen.getByTestId("bucket-count-announcement")).toHaveTextContent(
            "1 of 3 buckets match"
        );
        await user.clear(screen.getByRole("textbox", { name: "Search buckets" }));
        await user.selectOptions(screen.getByRole("combobox", { name: "Source" }), "static");
        expect(screen.getByText("vams-assets")).toBeInTheDocument();
        expect(screen.queryByText("photos")).not.toBeInTheDocument();
        await user.selectOptions(screen.getByRole("combobox", { name: "Status" }), "pending");
        expect(await screen.findByTestId("bucket-no-match")).toHaveTextContent("No matches");
        await user.click(within(screen.getByTestId("bucket-no-match")).getByRole("button"));
        expect(screen.getByText("photos")).toBeInTheDocument();
        expect(screen.getByRole("combobox", { name: "Source" })).toHaveValue("");
    });

    it("loads the next page with the server's token and appends it", async () => {
        api.fetchBucketRegistrations
            .mockResolvedValueOnce([true, { Items: [PENDING_ROW], NextToken: "token-2" }])
            .mockResolvedValueOnce([true, { Items: [DISABLED_ROW], NextToken: null }]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        expect(screen.getByTestId("bucket-counter")).toHaveTextContent("(1+)");
        expect(screen.getByTestId("bucket-count-announcement")).toHaveTextContent(
            "1 bucket (more to load)"
        );
        expect(screen.getByTestId("bucket-paging-note")).toHaveTextContent(
            "cover the buckets loaded so far"
        );
        await user.click(screen.getByRole("button", { name: "Load more" }));
        await screen.findByText("photos");
        // The rows already loaded stay; the control leaves with the last page.
        expect(screen.getByText("scans")).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Load more" })).not.toBeInTheDocument();
        expect(api.fetchBucketRegistrations).toHaveBeenLastCalledWith({
            pageSize: 100,
            startingToken: "token-2",
        });
    });

    it("refresh restarts the listing from the first page", async () => {
        api.fetchBucketRegistrations
            .mockResolvedValueOnce([true, { Items: [PENDING_ROW], NextToken: "token-2" }])
            .mockResolvedValueOnce([true, { Items: [DISABLED_ROW], NextToken: null }]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.click(screen.getByRole("button", { name: "Refresh buckets" }));
        await screen.findByText("photos");
        expect(screen.queryByText("scans")).not.toBeInTheDocument();
        expect(api.fetchBucketRegistrations).toHaveBeenLastCalledWith({
            pageSize: 100,
            startingToken: undefined,
        });
    });

    it("says when no registration is visible", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([true, { Items: [] }]);
        renderPage(ON);
        expect(await screen.findByTestId("bucket-empty")).toHaveTextContent(
            "No bucket registration is visible to your role."
        );
    });

    it("keeps long names and unicode whole and lets them break inside the cell", async () => {
        const long = `${"a".repeat(60)}-x`;
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            {
                Items: [
                    {
                        ...PENDING_ROW,
                        bucketName: long,
                        baseAssetsPrefix: "測試/données/scan-ü/",
                        defaultSyncDatabaseId: "datenbank-ü",
                    },
                ],
            },
        ]);
        renderPage(ON);
        // That the long name wraps inside its cell is measured in the browser (no sideways scroll).
        expect(await screen.findByText(long)).toBeInTheDocument();
        const prefix = screen
            .getAllByTestId("bucket-path-value")
            .find((value) => shownText(value) === "測試/données/scan-ü/");
        expect(prefix).toBeDefined();
        expect(spokenBy(prefix!)).toHaveAccessibleName("測試/données/scan-ü/");
        expect(
            screen.getByLabelText(`Actions for ${long}/測試/données/scan-ü/`)
        ).toBeInTheDocument();
    });
});

describe("Row action dialogs", () => {
    it("breaks a dialog title's location only after a '/', as the cards do", async () => {
        api.fetchBucketAccessPolicy.mockResolvedValue([true, accessPolicyOf("scans")]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        for (const [action, title] of [
            ["Validate", "Validate scans/lidar/"],
            ["Access policy", "Access policy of scans/lidar/"],
            ["Edit settings", "Edit settings of scans/lidar/"],
            ["Delete", "Delete scans/lidar/"],
        ]) {
            const dialog = await chooseAction(user, "scans/lidar/", action);
            // The title is the dialog's name, as written: the markup adds no space at a "/".
            expect(dialog).toHaveAccessibleName(title);
            const heading = within(dialog).getByRole("heading", { name: title });
            expect(shownText(heading)).toBe(title);
            // The words wrap as text; each "/"-segment of the location is one inline block, so a
            // segment that fits the line moves to the next one whole instead of breaking at a hyphen.
            expect(
                within(heading)
                    .getAllByTestId("bucket-path-segment")
                    .map((segment) => segment.textContent)
            ).toEqual(["scans/", "lidar/"]);
            expect(heading.querySelectorAll("wbr")).toHaveLength(1);
            await user.keyboard("{Escape}");
            await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        }
    });

    it("opens the access policy from the route, with copy buttons, and shows the API's refusal", async () => {
        api.fetchBucketAccessPolicy.mockResolvedValueOnce([true, accessPolicyOf("scans")]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Access policy");
        expect(
            within(dialog).getByRole("heading", { name: "Access policy of scans/lidar/" })
        ).toBeInTheDocument();
        expect(await within(dialog).findByTestId("bucket-policy")).toHaveTextContent(
            "VamsWriteObjects0a1b2c3d"
        );
        expect(api.fetchBucketAccessPolicy).toHaveBeenCalledWith({
            bucketId: PENDING_ROW.bucketId,
        });
        expect(
            within(dialog).getByRole("button", { name: "Copy bucket policy" })
        ).toBeInTheDocument();
        await user.click(within(dialog).getByRole("button", { name: "Close" }));
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        // Focus returns to the row's actions button.
        await waitFor(() =>
            expect(screen.getByLabelText("Actions for scans/lidar/")).toHaveFocus()
        );

        api.fetchBucketAccessPolicy.mockResolvedValueOnce([false, "Not Authorized", 403]);
        const refused = await chooseAction(user, "scans/lidar/", "Access policy");
        expect(await within(refused).findByTestId("access-policy-error")).toHaveTextContent(
            "Not Authorized"
        );
    });

    it("enables from a dialog that names the requirement, and confirms with a toast", async () => {
        api.updateBucketRegistration.mockResolvedValue([
            true,
            {
                message: "Bucket registration enabled",
                bucket: { ...DISABLED_ROW, status: "active" },
            },
        ]);
        api.fetchBucketRegistration.mockResolvedValue(withPassedRun(DISABLED_ROW));
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Enable");
        expect(within(dialog).getByTestId("enable-bucket-requirement")).toHaveTextContent(
            "a validation run of the current settings that passed in the last 24 hours"
        );
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();
        await user.click(await enableConfirm(dialog));
        expect(api.fetchBucketRegistration).toHaveBeenCalledWith({
            bucketId: DISABLED_ROW.bucketId,
        });
        await waitFor(() =>
            expect(api.updateBucketRegistration).toHaveBeenCalledWith({
                bucketId: DISABLED_ROW.bucketId,
                status: "active",
            })
        );
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        expect(mockToast.success).toHaveBeenCalledWith("Bucket enabled", {
            description: "photos/: Bucket registration enabled",
        });
        expect(api.fetchBucketRegistrations).toHaveBeenCalledTimes(2);
    });

    it("keeps the enable dialog open with the API's 403 inline and as a toast", async () => {
        api.updateBucketRegistration.mockResolvedValue([false, "Not Authorized", 403]);
        api.fetchBucketRegistration.mockResolvedValue(withPassedRun(DISABLED_ROW));
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Enable");
        await user.click(await enableConfirm(dialog));
        expect(await within(dialog).findByTestId("enable-bucket-error")).toHaveTextContent(
            "Not Authorized"
        );
        expect(within(dialog).getByRole("alert")).toHaveTextContent("Not Authorized");
        expect(mockToast.error).toHaveBeenCalledWith("Enable failed", {
            description: "photos/: Not Authorized",
        });
        expect(mockToast.success).not.toHaveBeenCalled();
    });

    it("suggests as fallback database only the databases on the registration being edited", async () => {
        api.fetchAllDatabases.mockResolvedValue([
            { databaseId: "on-this", defaultBucketId: DISABLED_ROW.bucketId },
            { databaseId: "elsewhere", defaultBucketId: "another-bucket" },
            { databaseId: "also-on-this", defaultBucketId: DISABLED_ROW.bucketId },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Edit settings");
        const field = within(dialog).getByLabelText("Fallback database");
        await waitFor(() => expect(field).toHaveAttribute("list"));
        const list = document.getElementById(field.getAttribute("list") as string)!;
        expect(Array.from(list.querySelectorAll("option")).map((option) => option.value)).toEqual([
            "also-on-this",
            "on-this",
        ]);
        expect(field).toHaveAccessibleDescription(
            /a database on this bucket, or for any other name a new database it creates on this bucket, named <name>-<8 hex characters>\. A database on another bucket is refused\./
        );
    });

    it("greys Enable until the latest run passed for the current settings, as the API answered it", async () => {
        const failed = {
            runId: "run-1",
            state: "failed",
            current: true,
            checks: [{ check: "layout", result: "fail", reason: "No VamsList statement" }],
        };
        for (const validation of [null, failed, { ...failed, state: "passed", current: false }]) {
            api.fetchBucketRegistration.mockResolvedValue([true, { ...DISABLED_ROW, validation }]);
            const user = userEvent.setup();
            const { unmount } = renderPage(ON);
            await screen.findByText("photos");
            const dialog = await chooseAction(user, "photos/", "Enable");
            expect(
                await within(dialog).findByTestId("enable-bucket-not-validated")
            ).toHaveTextContent(
                "The latest validation run of this bucket did not pass for its current settings."
            );
            const confirm = within(dialog).getByTestId("confirm-enable-bucket-button");
            expect(confirm).toHaveAttribute("aria-disabled", "true");
            expect(confirm).toHaveAttribute(
                "aria-description",
                "Run a validation that passes first."
            );
            await user.click(confirm);
            expect(api.updateBucketRegistration).not.toHaveBeenCalled();
            unmount();
        }
    });

    it("leaves Enable to the API when the latest run cannot be read", async () => {
        api.fetchBucketRegistration.mockResolvedValue([false, "Not Authorized", 403]);
        api.updateBucketRegistration.mockResolvedValue([
            true,
            { message: "Bucket registration enabled" },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Enable");
        await user.click(await enableConfirm(dialog));
        expect(within(dialog).queryByTestId("enable-bucket-not-validated")).not.toBeInTheDocument();
        await waitFor(() => expect(api.updateBucketRegistration).toHaveBeenCalledTimes(1));
    });

    it("disables after saying what happens to files written meanwhile; a 409 stays inline", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([true, { Items: [ACTIVE_ROW] }]);
        api.updateBucketRegistration
            .mockResolvedValueOnce([
                false,
                "This registration changed at the same time; try again",
                409,
            ])
            .mockResolvedValueOnce([true, { message: "Bucket registration disabled" }]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("renders");
        const dialog = await chooseAction(user, "renders/out/", "Disable");
        expect(within(dialog).getByTestId("disable-bucket-files-note")).toHaveTextContent(
            "Files written to the bucket while it is disabled are not added to VAMS and stay in the bucket; enabling it again does not add them. A file written into an existing asset's folder shows in that asset's file list once the bucket is enabled again, without metadata or a search entry."
        );
        await user.click(within(dialog).getByTestId("confirm-disable-bucket-button"));
        expect(await within(dialog).findByTestId("disable-bucket-error")).toHaveTextContent(
            "This registration changed at the same time; try again"
        );
        expect(mockToast.error).toHaveBeenCalledWith("Disable failed", {
            description: "renders/out/: This registration changed at the same time; try again",
        });
        await user.click(within(dialog).getByTestId("confirm-disable-bucket-button"));
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        expect(mockToast.success).toHaveBeenCalledWith("Bucket disabled", {
            description: "renders/out/: Bucket registration disabled",
        });
        expect(api.updateBucketRegistration).toHaveBeenLastCalledWith({
            bucketId: ACTIVE_ROW.bucketId,
            status: "disabled",
        });
    });

    it("edits only the changed settings, greyed while nothing changed", async () => {
        api.updateBucketRegistration
            .mockResolvedValueOnce([false, "The fallback database does not exist", 400])
            .mockResolvedValueOnce([true, { message: "Bucket registration changed" }]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Edit settings");
        const save = within(dialog).getByTestId("save-bucket-settings-button");
        expect(save).toHaveAttribute("aria-disabled", "true");
        expect(save).toHaveAttribute("aria-description", "Nothing changed.");
        await user.click(
            within(dialog).getByText("Tag each synced file version with its database and asset")
        );
        const changed = within(dialog).getByTestId("save-bucket-settings-button");
        expect(changed).not.toHaveAttribute("aria-disabled");
        await user.click(changed);
        await waitFor(() =>
            expect(api.updateBucketRegistration).toHaveBeenCalledWith({
                bucketId: PENDING_ROW.bucketId,
                tagSyncedObjects: false,
            })
        );
        expect(await within(dialog).findByTestId("edit-bucket-error")).toHaveTextContent(
            "The fallback database does not exist"
        );
        expect(mockToast.error).toHaveBeenCalledWith("Save failed", {
            description: "scans/lidar/: The fallback database does not exist",
        });
        await user.click(within(dialog).getByTestId("save-bucket-settings-button"));
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        expect(mockToast.success).toHaveBeenCalledWith("Bucket settings saved", {
            description: "scans/lidar/: Bucket registration changed",
        });
    });

    it("checks an edited KMS key and fallback database inline before sending", async () => {
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Edit settings");
        await user.type(within(dialog).getByLabelText("KMS key ARN - optional"), "not-an-arn");
        await user.click(within(dialog).getByTestId("save-bucket-settings-button"));
        expect(
            within(dialog).getByText(
                "A KMS key ARN (arn:<partition>:kms:<Region>:<account>:key/<key id>)."
            )
        ).toBeInTheDocument();
        expect(within(dialog).getByLabelText("KMS key ARN - optional")).toHaveAttribute(
            "aria-invalid",
            "true"
        );
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();
    });

    it("says a never-enabled registration is removed, asks for the name, and toasts the removal", async () => {
        api.deleteBucketRegistration.mockResolvedValue([
            true,
            { message: "ok", bucketId: PENDING_ROW.bucketId, action: "removed" },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Delete");
        expect(within(dialog).getByTestId("delete-bucket-outcome")).toHaveTextContent(
            "This registration was never enabled, so it is removed."
        );
        const confirm = within(dialog).getByTestId("confirm-delete-bucket-button");
        expect(confirm).toHaveAttribute("aria-disabled", "true");
        await user.click(confirm);
        expect(api.deleteBucketRegistration).not.toHaveBeenCalled();
        await user.type(within(dialog).getByLabelText("Type scans to confirm"), "scans");
        const ready = within(dialog).getByTestId("confirm-delete-bucket-button");
        expect(ready).not.toHaveAttribute("aria-disabled");
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            { Items: [STATIC_ROW, DISABLED_ROW] },
        ]);
        await user.click(ready);
        await waitFor(() =>
            expect(api.deleteBucketRegistration).toHaveBeenCalledWith({
                bucketId: PENDING_ROW.bucketId,
            })
        );
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        expect(mockToast.success).toHaveBeenCalledWith("Bucket removed", {
            description: "scans/lidar/",
        });
        // The row is gone, so focus goes to the search box the list keeps.
        await waitFor(() =>
            expect(screen.getByRole("textbox", { name: "Search buckets" })).toHaveFocus()
        );
    });

    it("says an enabled-before registration is disconnected, and shows the API's 409", async () => {
        api.deleteBucketRegistration.mockResolvedValue([
            false,
            "This registration changed at the same time; try again",
            409,
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Delete");
        expect(within(dialog).getByTestId("delete-bucket-outcome")).toHaveTextContent(
            "so it is disconnected, not removed"
        );
        await user.type(within(dialog).getByLabelText("Type photos to confirm"), "photos");
        await user.click(within(dialog).getByTestId("confirm-delete-bucket-button"));
        expect(await within(dialog).findByTestId("delete-bucket-error")).toHaveTextContent(
            "This registration changed at the same time; try again"
        );
        expect(mockToast.error).toHaveBeenCalledWith("Delete failed", {
            description: "photos/: This registration changed at the same time; try again",
        });
    });

    it("toasts a disconnect with the kept databases and assets", async () => {
        api.deleteBucketRegistration.mockResolvedValue([
            true,
            { message: "ok", bucketId: DISABLED_ROW.bucketId, action: "disconnected" },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Delete");
        await user.type(within(dialog).getByLabelText("Type photos to confirm"), "photos");
        await user.click(within(dialog).getByTestId("confirm-delete-bucket-button"));
        await waitFor(() =>
            expect(mockToast.success).toHaveBeenCalledWith("Bucket disconnected", {
                description: "photos/: its databases and assets are kept.",
            })
        );
    });

    it("shows the latest report, starts a run and confirms its start and its result", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: null }])
            .mockResolvedValue([true, { ...PENDING_ROW, validation: PASSED_RUN }]);
        api.validateBucketRegistration.mockResolvedValue([
            true,
            { message: "Validation requested", bucketId: PENDING_ROW.bucketId, runId: "run-1" },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Validate");
        expect(
            await within(dialog).findByText("No validation has run for this bucket yet.")
        ).toBeInTheDocument();
        await user.click(within(dialog).getByTestId("run-validation-button"));
        expect(await within(dialog).findByText("Bucket policy")).toBeInTheDocument();
        expect(within(dialog).getByText("Server access logging is off")).toBeInTheDocument();
        expect(mockToast.info).toHaveBeenCalledWith("Validation started", {
            description: "scans/lidar/",
        });
        expect(mockToast.success).toHaveBeenCalledWith("Validation passed", {
            description: "scans/lidar/",
        });
    });

    it("returns focus to the row's actions button after a run, and keeps it there once the list reloads", async () => {
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...PENDING_ROW, validation: null }])
            .mockResolvedValue([true, { ...PENDING_ROW, validation: PASSED_RUN }]);
        api.validateBucketRegistration.mockResolvedValue([
            true,
            { message: "Validation requested", bucketId: PENDING_ROW.bucketId, runId: "run-1" },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Validate");
        await user.click(await within(dialog).findByTestId("run-validation-button"));
        expect(await within(dialog).findByText("Bucket policy")).toBeInTheDocument();
        // The reload the close starts is still on its way when focus returns.
        const reload = deferred();
        api.fetchBucketRegistrations.mockReturnValue(reload.promise);
        await user.click(within(dialog).getAllByRole("button", { name: "Close" })[0]);
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        await waitFor(() =>
            expect(screen.getByLabelText("Actions for scans/lidar/")).toHaveFocus()
        );
        expect(screen.queryByTestId("bucket-loading")).not.toBeInTheDocument();
        expect(screen.getByRole("button", { name: "Refresh buckets" })).toHaveAttribute(
            "aria-busy",
            "true"
        );
        // The reload answers with the rows (new objects): the row's button keeps focus.
        await act(async () => {
            reload.resolve([
                true,
                {
                    Items: [STATIC_ROW, { ...PENDING_ROW, validation: PASSED_RUN }, DISABLED_ROW],
                    NextToken: null,
                },
            ]);
        });
        await waitFor(() =>
            expect(screen.getByRole("button", { name: "Refresh buckets" })).not.toHaveAttribute(
                "aria-busy"
            )
        );
        expect(screen.getByLabelText("Actions for scans/lidar/")).toHaveFocus();
    });

    it.each([
        ["Edit settings", "edit"],
        ["Disable", "disable"],
    ])("returns focus to the row's actions button after %s is answered", async (action, kind) => {
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            { Items: [STATIC_ROW, ACTIVE_ROW], NextToken: null },
        ]);
        api.updateBucketRegistration.mockResolvedValue([
            true,
            { message: "Bucket registration updated", bucket: ACTIVE_ROW },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("renders");
        const location = "renders/out/";
        const dialog = await chooseAction(user, location, action);
        const reload = deferred();
        api.fetchBucketRegistrations.mockReturnValue(reload.promise);
        if (kind === "edit") {
            await user.click(
                within(dialog).getByText("Tag each synced file version with its database and asset")
            );
            await user.click(within(dialog).getByTestId("save-bucket-settings-button"));
        } else {
            await user.click(within(dialog).getByTestId("confirm-disable-bucket-button"));
        }
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        await waitFor(() => expect(screen.getByLabelText(`Actions for ${location}`)).toHaveFocus());
        await act(async () => {
            reload.resolve([
                true,
                { Items: [STATIC_ROW, { ...ACTIVE_ROW, status: "disabled" }], NextToken: null },
            ]);
        });
        await waitFor(() =>
            expect(screen.getByRole("button", { name: "Refresh buckets" })).not.toHaveAttribute(
                "aria-busy"
            )
        );
        expect(screen.getByLabelText(`Actions for ${location}`)).toHaveFocus();
    });

    it("shows a refused run inline and as a toast", async () => {
        api.validateBucketRegistration.mockResolvedValue([
            false,
            "A validation run is already running",
            409,
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        const dialog = await chooseAction(user, "scans/lidar/", "Validate");
        await user.click(await within(dialog).findByTestId("run-validation-button"));
        expect(await within(dialog).findByTestId("validation-error")).toHaveTextContent(
            "A validation run is already running"
        );
        expect(mockToast.error).toHaveBeenCalledWith("Validation not started", {
            description: "scans/lidar/: A validation run is already running",
        });
    });

    it("greys Run validation in the dialog with the route listing's reason", async () => {
        mockRoutes.allow = (method, path) =>
            !(method === "POST" && path === "/buckets/{bucketId}/validate");
        api.fetchBucketRegistrations.mockResolvedValue([true, { Items: [PENDING_ROW] }]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        // The menu item itself is greyed; the report opens from the API's Tier 2 answer only when
        // the item may be chosen, so the item stays listed with the reason.
        await openActionsFor(user, "scans/lidar/");
        expect(
            screen.getByRole("menuitem", { name: "Validate" }).getAttribute("aria-description")
        ).toBe("Your role does not allow validating buckets.");
    });

    it("sends one request for a double press of a dialog's action", async () => {
        let answer: (value: unknown) => void = () => undefined;
        api.updateBucketRegistration.mockReturnValue(
            new Promise((resolve) => {
                answer = resolve;
            })
        );
        api.fetchBucketRegistration.mockResolvedValue(withPassedRun(DISABLED_ROW));
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        const dialog = await chooseAction(user, "photos/", "Enable");
        const confirm = await enableConfirm(dialog);
        await user.click(confirm);
        await user.click(confirm);
        expect(confirm).toHaveAttribute("aria-disabled", "true");
        expect(confirm).toHaveTextContent("Enabling...");
        // Escape does not close a dialog whose request is in flight.
        await user.keyboard("{Escape}");
        expect(screen.getByRole("dialog")).toBeInTheDocument();
        answer([true, { message: "ok" }]);
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        expect(api.updateBucketRegistration).toHaveBeenCalledTimes(1);
    });
});

describe("Permissions are the API's", () => {
    it("lists the row actions from the row's permissions only, not from the role's routes", async () => {
        // Every route allowed, but the row answers no decision: nothing is offered.
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            { Items: [{ ...PENDING_ROW, permissions: { update: "yes", delete: 1 } }] },
        ]);
        renderPage(ON);
        await screen.findByText("scans");
        expect(screen.queryByLabelText("Actions for scans/lidar/")).not.toBeInTheDocument();
    });

    it("keeps the action allowed by the row and greys it when the route listing failed", async () => {
        mockRoutes = { loading: false, failed: true, allow: () => false };
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            { Items: [{ ...PENDING_ROW, permissions: ALL_ALLOWED }] },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await openActionsFor(user, "scans/lidar/");
        expect(
            screen.getByRole("menuitem", { name: "Delete" }).getAttribute("aria-description")
        ).toBe(
            "Your permissions could not be checked. Select this button or return to this page to try again."
        );
    });
});

describe("the list's default order", () => {
    /** Rows of one bucket the API answers apart, and a page with more to load. */
    const at = (bucketName: string, baseAssetsPrefix: string) => ({
        ...PENDING_ROW,
        bucketId: `${bucketName}:${baseAssetsPrefix}`,
        bucketName,
        baseAssetsPrefix,
    });
    const API_ORDER = [at("d20", "web/"), at("main", "/"), at("d20", "/"), at("d20", "cfg/")];
    const SORTED = ["d20 /", "d20 cfg/", "d20 web/", "main /"];

    // A row's bucket name is its first medium-weight text; a card's is in its location block (the
    // status pill above it is medium-weight too).
    const locationsIn = (container: HTMLElement, item: string, name: string) =>
        within(container)
            .getAllByRole(item)
            .filter((element) => element.querySelector(name))
            .map(
                (element) =>
                    `${element.querySelector(name)?.textContent} ${
                        // The prefix: the row's first path value (the layout follows it).
                        within(element).getAllByTestId("bucket-path-shown")[0].textContent
                    }`
            );

    it("groups one bucket's prefixes, in the table and the cards, without asking the API for another order", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            { Items: API_ORDER, NextToken: "more" },
        ]);
        const callbacks: ((entries: { contentRect: { width: number } }[]) => void)[] = [];
        const original = (globalThis as any).ResizeObserver;
        (globalThis as any).ResizeObserver = class {
            constructor(
                private callback: (entries: { contentRect: { width: number } }[]) => void
            ) {}
            observe() {
                callbacks.push(this.callback);
            }
            unobserve() {
                // The test reports the widths itself.
            }
            disconnect() {
                // Nothing to release.
            }
        };
        try {
            renderPage(ON);
            await screen.findAllByText("d20");
            const table = screen.getByRole("table", { name: "Buckets" });
            expect(locationsIn(table, "row", ".font-medium")).toEqual(SORTED);
            // The default sort is a sort of the loaded rows, and the page says so while more remain.
            expect(screen.getByTestId("bucket-paging-note")).toBeInTheDocument();
            expect(
                screen.getByText(
                    "Sorted within the 4 buckets loaded so far. Load more to sort over the rest."
                )
            ).toBeInTheDocument();
            act(() => callbacks.forEach((callback) => callback([{ contentRect: { width: 500 } }])));
            const cards = screen.getByRole("list", { name: "Buckets" });
            expect(
                locationsIn(cards, "listitem", "[data-testid='bucket-card-location'] .font-medium")
            ).toEqual(SORTED);
            // The request carries no order of its own.
            for (const [request] of api.fetchBucketRegistrations.mock.calls) {
                expect(Object.keys(request ?? {})).not.toEqual(
                    expect.arrayContaining(["sort", "sortBy", "order"])
                );
            }
        } finally {
            (globalThis as any).ResizeObserver = original;
        }
    });
});
