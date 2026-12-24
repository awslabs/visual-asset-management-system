/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The bucket list's layouts (#1735): the whole table from `BUCKET_COMPACT_TABLE_BELOW_PX` of content
 * width, the table without its Source, Settings and History columns (their values in the Bucket cell)
 * from `BUCKET_CARD_LAYOUT_BELOW_PX`, and one card per registration below it (the side navigation
 * narrows the content), with the same values, the status pill and the same row actions, so the
 * actions never need a sideways scroll. A prefix or layout breaks only after a `/`, a card's labels
 * keep to one line, and a duplicate row names the location it is a second record of.
 */

import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import BucketTable from "./BucketTable";
import { filterRowClasses } from "./bucketStyles";
import {
    BUCKET_CARD_FOUR_COLUMNS_FROM_PX,
    BUCKET_CARD_LAYOUT_BELOW_PX,
    BUCKET_COMPACT_TABLE_BELOW_PX,
} from "../constants";
import { BucketRegistration } from "../bucketRegistrations";
import {
    ACTIVE_ROW,
    PENDING_ROW,
    shownText,
    spokenBy,
    STATIC_ROW,
} from "../bucketRegistrations.testdata";

type Callback = (entries: { contentRect: { width: number } }[]) => void;
let observed: Callback[] = [];
const original = (globalThis as any).ResizeObserver;

beforeEach(() => {
    observed = [];
    (globalThis as any).ResizeObserver = class {
        private callback: Callback;
        constructor(callback: Callback) {
            this.callback = callback;
        }
        observe() {
            observed.push(this.callback);
        }
        unobserve() {}
        disconnect() {}
    };
});
afterEach(() => {
    (globalThis as any).ResizeObserver = original;
});

const resizeTo = (width: number) =>
    act(() => observed.forEach((callback) => callback([{ contentRect: { width } }])));

const ROUTES = { loading: false, failed: false, can: () => true };
const ROWS = [STATIC_ROW, PENDING_ROW, ACTIVE_ROW] as unknown as BucketRegistration[];

const renderTable = (onAction = jest.fn(), readOnly = false, rows = ROWS) =>
    render(
        <BucketTable
            rows={rows}
            readOnly={readOnly}
            enabledFeatures={["RUNTIMEBUCKETS"]}
            routes={ROUTES}
            onAction={onAction}
        />
    );

/** A column header's name as shown, without the sort arrow (aria-hidden) the sorted column carries. */
const headerName = (header: HTMLElement) => (header.textContent ?? "").replace(/[↑↓]/g, "").trim();

const headers = () =>
    within(screen.getByRole("table", { name: "Buckets" }))
        .getAllByRole("columnheader")
        .map(headerName);

/** The table row of a bucket (the table sorts by bucket, then prefix, so rows are found by name). */
const rowOf = (table: HTMLElement, bucketName: string) => {
    const found = within(table)
        .getAllByRole("row")
        .slice(1)
        .find((row) => within(row).queryByText(bucketName, { selector: ".font-medium" }));
    if (!found) throw new Error(`no row for ${bucketName}`);
    return found;
};

/** The compact detail (source, settings, history) of a bucket's row. */
const detailOf = (table: HTMLElement, bucketName: string) =>
    within(rowOf(table, bucketName)).getByTestId("bucket-compact-detail");

describe("BucketTable layouts", () => {
    it("shows every column from the compact threshold and wider", () => {
        renderTable();
        resizeTo(BUCKET_COMPACT_TABLE_BELOW_PX);
        expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", "table");
        expect(headers()).toEqual(
            expect.arrayContaining(["Source", "Settings", "History", "Fallback database"])
        );
        expect(screen.queryByTestId("bucket-compact-detail")).not.toBeInTheDocument();
    });

    it("gives a 1280 px laptop with the side navigation open (959 px of content) the table, and 900 px cards", () => {
        renderTable();
        resizeTo(959);
        expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", "compact");
        expect(screen.getByRole("table", { name: "Buckets" })).toBeInTheDocument();
        resizeTo(900);
        expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", "cards");
        expect(screen.queryByRole("table")).not.toBeInTheDocument();
    });

    it("leaves out Source, Settings and History between the two thresholds, keeping their values", () => {
        renderTable();
        for (const width of [BUCKET_CARD_LAYOUT_BELOW_PX, BUCKET_COMPACT_TABLE_BELOW_PX - 1]) {
            resizeTo(width);
            expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", "compact");
            const shown = headers();
            expect(shown).not.toContain("Source");
            expect(shown).not.toContain("Settings");
            expect(shown).not.toContain("History");
            expect(shown).toEqual(
                expect.arrayContaining(["Bucket", "Region", "Status", "Layout", "Actions"])
            );
        }
        const table = screen.getByRole("table", { name: "Buckets" });
        expect(within(table).getAllByTestId("bucket-compact-detail")).toHaveLength(3);
        // A configuration row's note takes its source's place (its Actions cell holds a dash).
        expect(
            within(detailOf(table, "vams-assets")).getByText(
                "Defined in the deployment configuration"
            )
        ).toBeInTheDocument();
        expect(within(detailOf(table, "scans")).getByTestId("bucket-history")).toHaveTextContent(
            /^Registered on 2027-01-05$/
        );
        expect(within(detailOf(table, "renders")).getByText("Accelerated")).toBeInTheDocument();
        expect(screen.getByLabelText("Actions for scans/lidar/")).toBeInTheDocument();
    });

    it("sizes every compact column but Bucket to its content, so Bucket takes the rest", () => {
        const sized = ["Region", "Status", "Layout", "Fallback database", "Actions"];
        renderTable();
        resizeTo(1000);
        const table = screen.getByRole("table", { name: "Buckets" });
        const heads = within(table).getAllByRole("columnheader");
        const names = heads.map(headerName);
        for (const [index, name] of names.entries()) {
            const cells = within(table)
                .getAllByRole("row")
                .slice(1)
                .map((row) => within(row).getAllByRole("cell")[index]);
            for (const cell of [heads[index], ...cells]) {
                if (sized.includes(name)) expect(cell).toHaveClass("w-px");
                else expect(cell).not.toHaveClass("w-px");
            }
        }
        expect(names).toEqual(expect.arrayContaining(sized.concat("Bucket")));
        // The Bucket cell is not capped, and a layout breaks after its "/" as on a card.
        const bucketCell = within(rowOf(table, "scans")).getAllByRole("cell")[0];
        expect(bucketCell.firstElementChild).not.toHaveClass("max-w-xs");
        const layoutCell = within(rowOf(table, "scans")).getAllByRole("cell")[
            names.indexOf("Layout")
        ];
        expect(
            within(layoutCell)
                .getAllByTestId("bucket-path-segment")
                .map((segment) => segment.textContent)
        ).toEqual(["{databaseId}/", "{assetId}"]);
        // A configuration row: a dash for its actions, the note in its Bucket cell.
        const configRow = rowOf(table, "vams-assets");
        expect(within(configRow).getAllByRole("cell")[names.indexOf("Actions")]).toHaveTextContent(
            /^-$/
        );
        // The whole table keeps its columns as they were.
        resizeTo(1500);
        const wide = screen.getByRole("table", { name: "Buckets" });
        expect(wide.querySelectorAll(".w-px")).toHaveLength(0);
        expect(
            within(rowOf(wide, "vams-assets")).getByText("Defined in the deployment configuration")
        ).toBeInTheDocument();
    });

    it("keeps the source line of a configuration row in a read-only compact table", () => {
        renderTable(jest.fn(), true);
        resizeTo(1000);
        const table = screen.getByRole("table", { name: "Buckets" });
        expect(
            within(detailOf(table, "vams-assets")).getByText("Deployment configuration")
        ).toBeInTheDocument();
        expect(
            screen.queryByText("Defined in the deployment configuration")
        ).not.toBeInTheDocument();
    });

    it("shows one card per registration below it, with the values and the actions", async () => {
        const onAction = jest.fn();
        const user = userEvent.setup();
        renderTable(onAction);
        resizeTo(BUCKET_CARD_LAYOUT_BELOW_PX - 1);
        expect(screen.queryByRole("table")).not.toBeInTheDocument();
        const list = screen.getByRole("list", { name: "Buckets" });
        const cards = within(list).getAllByRole("listitem");
        expect(cards).toHaveLength(3);
        expect(within(cards[1]).getByText("scans")).toBeInTheDocument();
        expect(
            within(cards[1])
                .getAllByTestId("bucket-path-segment")
                .map((segment) => segment.textContent)
        ).toContain("lidar/");
        expect(within(cards[1]).getByText("Pending")).toBeInTheDocument();
        expect(
            within(cards[1])
                .getAllByTestId("bucket-path-value")
                .map((value) => shownText(value))
        ).toContain("{databaseId}/{assetId}");
        expect(within(cards[1]).getByTestId("bucket-history")).toHaveTextContent(
            /^Registered on 2027-01-05$/
        );
        expect(
            within(cards[0]).getByText("Defined in the deployment configuration")
        ).toBeInTheDocument();
        expect(within(cards[2]).getByText("Accelerated")).toBeInTheDocument();
        screen.getByLabelText("Actions for scans/lidar/").focus();
        await user.keyboard("{Enter}");
        await user.click(await screen.findByRole("menuitem", { name: "Validate" }));
        expect(onAction).toHaveBeenCalledWith(
            "validate",
            expect.objectContaining({ bucketName: "scans" })
        );
    });

    it("keeps the cards read-only without the switch", () => {
        renderTable(jest.fn(), true);
        resizeTo(600);
        expect(screen.getByRole("list", { name: "Buckets" })).toBeInTheDocument();
        expect(screen.queryByLabelText(/^Actions for /)).not.toBeInTheDocument();
        expect(
            screen.queryByText("Defined in the deployment configuration")
        ).not.toBeInTheDocument();
    });

    it("lays a card's values out in four columns on a wide card and in two on a narrow one", () => {
        renderTable();
        resizeTo(BUCKET_CARD_FOUR_COLUMNS_FROM_PX);
        const wide = within(screen.getByRole("list", { name: "Buckets" })).getAllByRole(
            "listitem"
        )[1];
        expect(wide.querySelector("dl")?.className).toContain("grid-cols-4");
        resizeTo(BUCKET_CARD_FOUR_COLUMNS_FROM_PX - 1);
        const narrow = within(screen.getByRole("list", { name: "Buckets" })).getAllByRole(
            "listitem"
        )[1];
        expect(narrow.querySelector("dl")?.className).toContain("grid-cols-2");
        // Each label keeps to one line, with the whole label as its title.
        for (const label of Array.from(narrow.querySelectorAll("dt"))) {
            expect(label.className).toContain("truncate");
            expect(label.getAttribute("title")).toBe(label.textContent);
        }
    });

    it("breaks a prefix or a layout only after a slash, never inside a placeholder", () => {
        renderTable();
        resizeTo(400);
        const card = within(screen.getByRole("list", { name: "Buckets" })).getAllByRole(
            "listitem"
        )[1];
        const values = within(card).getAllByTestId("bucket-path-value");
        const layout = values.find((value) => shownText(value) === "{databaseId}/{assetId}")!;
        expect(layout).toBeDefined();
        // A break opportunity after the slash; each segment, slash included, an inline block no wider
        // than the line, so it moves to the next line whole and wraps inside only when longer than
        // the line. Hidden from assistive technology, which reads the text as written beside it.
        expect(layout.innerHTML).toBe(
            '<span><span aria-hidden="true" data-testid="bucket-path-shown">' +
                '<span class="inline-block max-w-full" data-testid="bucket-path-segment">{databaseId}/</span>' +
                '<wbr><span class="inline-block max-w-full" data-testid="bucket-path-segment">{assetId}</span></span>' +
                '<span class="sr-only select-none" data-testid="bucket-path-spoken">{databaseId}/{assetId}</span></span>'
        );
        expect(layout.className).toContain("[overflow-wrap:break-word]");
        expect(layout.className).not.toContain("anywhere");
        const prefix = values.find((value) => shownText(value) === "lidar/")!;
        expect(
            within(prefix)
                .getAllByTestId("bucket-path-segment")
                .map((segment) => segment.textContent)
        ).toEqual(["lidar/"]);
    });

    it("puts a card's status and actions on a row of their own, above the location", () => {
        const duplicate = {
            ...PENDING_ROW,
            bucketId: "dddddddd-4444-4444-8444-444444444444",
            baseAssetsPrefix: "a-long-folder/with-hyphens/",
            duplicateOfBucketId: PENDING_ROW.bucketId,
        } as unknown as BucketRegistration;
        renderTable(jest.fn(), false, [duplicate]);
        resizeTo(310);
        const card = within(screen.getByRole("list", { name: "Buckets" })).getByRole("listitem");
        const header = within(card).getByTestId("bucket-card-header");
        const location = within(card).getByTestId("bucket-card-location");
        // The header holds the status and the actions and nothing of the location.
        expect(within(header).getByText("Pending")).toBeInTheDocument();
        expect(within(header).getByLabelText(/^Actions for /)).toBeInTheDocument();
        expect(header).not.toHaveTextContent("scans");
        // The location (name, prefix, duplicate note) follows it, a sibling, not beside it.
        expect(header.nextElementSibling).toBe(location);
        expect(within(location).getByText("scans")).toBeInTheDocument();
        expect(within(location).getByTestId("bucket-path-value")).toHaveTextContent(
            "a-long-folder/with-hyphens/"
        );
        expect(within(location).getByTestId("bucket-duplicate")).toHaveTextContent(
            "Second record of scans/a-long-folder/with-hyphens/"
        );
        expect(
            within(within(location).getByTestId("bucket-duplicate"))
                .getAllByTestId("bucket-path-segment")
                .map((segment) => segment.textContent)
        ).toEqual(["scans/", "a-long-folder/", "with-hyphens/"]);
    });

    it("names the location a duplicate row is a second record of, not the other row's ID", () => {
        const duplicate = {
            ...PENDING_ROW,
            bucketId: "dddddddd-4444-4444-8444-444444444444",
            duplicateOfBucketId: PENDING_ROW.bucketId,
        } as unknown as BucketRegistration;
        for (const width of [1500, 1000, 500]) {
            const { unmount } = renderTable(jest.fn(), false, [duplicate]);
            resizeTo(width);
            const note = screen.getByTestId("bucket-duplicate");
            expect(note).toHaveTextContent("Second record of scans/lidar/");
            expect(note.textContent).not.toContain(PENDING_ROW.bucketId);
            expect(note).toHaveAttribute("title", PENDING_ROW.bucketId);
            unmount();
        }
    });

    it("lays the filter row out by the list's band: stacked in equal halves beside cards, one row beside a table", () => {
        // Where the list shows cards (a phone, a tablet, a narrowed laptop) the search row and then
        // the two filters in two equal halves span the list's width, as the cards do.
        for (const width of [310, 447, 700, BUCKET_CARD_LAYOUT_BELOW_PX - 1]) {
            const classes = filterRowClasses(width);
            expect(classes.row).toContain("flex-col");
            expect(classes.search).toContain("w-full");
            expect(classes.searchInput).toContain("flex-1");
            expect(classes.filters).toContain("grid-cols-2");
            expect(classes.filters).toContain("[&>select]:w-full");
            // No viewport breakpoint: the content width alone decides.
            expect(Object.values(classes).join(" ")).not.toContain("sm:");
        }
        // Beside a table, one row: search on the left, the filters on the right.
        for (const width of [BUCKET_CARD_LAYOUT_BELOW_PX, 1599]) {
            const classes = filterRowClasses(width);
            expect(classes.row).toContain("justify-between");
            expect(classes.row).not.toContain("flex-col");
            expect(classes.filters).toContain("justify-end");
            expect(classes.filters).not.toContain("grid");
        }
        // Before the width is measured, the viewport decides (the stacked rows below `sm`).
        expect(filterRowClasses(null).filters).toContain("sm:flex");
    });

    it("returns to the table when the content widens again", () => {
        renderTable();
        resizeTo(500);
        expect(screen.queryByRole("table")).not.toBeInTheDocument();
        resizeTo(1500);
        expect(screen.getByRole("table", { name: "Buckets" })).toBeInTheDocument();
    });
});

describe("what assistive technology reads of a location", () => {
    const NESTED = "deeply/nested-folder/測試/données/ü/";
    const ROW = {
        ...PENDING_ROW,
        baseAssetsPrefix: NESTED,
        duplicateOfBucketId: STATIC_ROW.bucketId,
    } as unknown as BucketRegistration;

    it("is the location as written in the table, the compact table and the cards, the break points shown", () => {
        for (const width of [1500, 1000, 500]) {
            const { unmount } = renderTable(jest.fn(), false, [ROW]);
            resizeTo(width);
            const values = screen.getAllByTestId("bucket-path-value");
            const prefix = values.find((value) => shownText(value) === NESTED)!;
            expect(prefix).toBeDefined();
            // Read as written: no space at a "/".
            expect(spokenBy(prefix)).toHaveAccessibleName(NESTED);
            // The layout breaks after its "/" in the compact table and on a card (one line in the full
            // table, as plain text).
            const layout = values.find((value) => shownText(value) === "{databaseId}/{assetId}");
            expect(layout === undefined).toBe(width >= 1440);
            if (layout) expect(spokenBy(layout)).toHaveAccessibleName("{databaseId}/{assetId}");
            // The duplicate note: its words and the location it names, as written.
            const note = screen.getByTestId("bucket-duplicate");
            expect(spokenBy(note)).toHaveAccessibleName(`Second record of scans/${NESTED}`);
            expect(shownText(note)).toBe(`Second record of scans/${NESTED}`);
            // The break points are still there, hidden from assistive technology.
            expect(within(prefix).getAllByTestId("bucket-path-segment")).toHaveLength(5);
            expect(within(prefix).getByTestId("bucket-path-shown")).toHaveAttribute(
                "aria-hidden",
                "true"
            );
            // The copy it reads is visually hidden and not selectable, so a copy holds the text once.
            expect(within(prefix).getByTestId("bucket-path-spoken")).toHaveClass(
                "sr-only",
                "select-none"
            );
            unmount();
        }
    });

    it("names a compact Layout cell by its layout as written", () => {
        renderTable(jest.fn(), false, [ROW]);
        resizeTo(1000);
        const table = screen.getByRole("table", { name: "Buckets" });
        const names = within(table).getAllByRole("columnheader").map(headerName);
        const cell = within(within(table).getAllByRole("row")[1]).getAllByRole("cell")[
            names.indexOf("Layout")
        ];
        expect(cell).toHaveAccessibleName("{databaseId}/{assetId}");
    });
});

/** A run-time row deleted and brought back, enabled before: four dated steps. */
const REVIVED_ROW = {
    ...ACTIVE_ROW,
    bucketId: "eeeeeeee-5555-4555-8555-555555555555",
    status: "active",
    registeredAt: "2026-12-24T01:00:00Z",
    activatedAt: "2026-12-23T09:00:00Z",
    retiredAt: null,
    adoptedAt: null,
    transitions: [
        {
            at: "2026-12-24T01:00:00Z",
            from: "runtime:disconnected",
            to: "runtime:pending",
            by: "admin",
        },
        {
            at: "2026-12-24T00:30:00Z",
            from: "runtime:disabled",
            to: "runtime:disconnected",
            by: "admin",
        },
    ],
} as unknown as BucketRegistration;

const DAY = /\d{4}-\d{2}-\d{2}/g;

describe("the history line", () => {
    it("keeps every date on one line with the word before it, in the table, the compact table and the cards", () => {
        for (const [width, layout] of [
            [1500, "table"],
            [1000, "compact"],
            [500, "cards"],
        ] as const) {
            const { unmount } = renderTable(jest.fn(), false, [REVIVED_ROW]);
            resizeTo(width);
            expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", layout);
            const line = screen.getByTestId("bucket-history");
            expect(line).toHaveTextContent(
                /^Enabled on 2026-12-23, deleted on 2026-12-24, brought back at run time on 2026-12-24$/
            );
            const dates = within(line).getAllByTestId("bucket-history-date");
            expect(dates.map((date) => date.textContent)).toEqual([
                "on 2026-12-23",
                "on 2026-12-24",
                "on 2026-12-24",
            ]);
            for (const date of dates) expect(date).toHaveClass("whitespace-nowrap");
            // Every date of the line is inside one of them: none can break at its hyphens.
            expect(dates.flatMap((date) => date.textContent?.match(DAY) ?? [])).toEqual(
                line.textContent?.match(DAY)
            );
            unmount();
        }
    });

    it("does not repeat the source of a run-time row in any layout", () => {
        for (const width of [1500, 1000, 500]) {
            const { unmount } = renderTable(jest.fn(), false, [
                PENDING_ROW as unknown as BucketRegistration,
            ]);
            resizeTo(width);
            const line = screen.getByTestId("bucket-history");
            expect(line).toHaveTextContent(/^Registered on 2027-01-05$/);
            // "Added at run time" once: the source.
            expect(screen.getAllByText(/added at run time/i)).toHaveLength(1);
            expect(line.textContent?.toLowerCase()).not.toContain("added at run time");
            unmount();
        }
    });

    it("shows a dash in the table's History cell when the row records none", () => {
        renderTable(jest.fn(), false, [STATIC_ROW as unknown as BucketRegistration]);
        resizeTo(1500);
        const table = screen.getByRole("table", { name: "Buckets" });
        expect(within(table).queryByTestId("bucket-history")).not.toBeInTheDocument();
        const historyIndex = headers().indexOf("History");
        const cells = within(within(table).getAllByRole("row")[1]).getAllByRole("cell");
        expect(cells[historyIndex]).toHaveTextContent(/^-$/);
    });
});

describe("the first registration a revive keeps", () => {
    it("starts the line of a row whose history no longer holds its registration with it, in every layout", () => {
        // The revived row above, as the API answers it with `createdAt` (its first registration).
        const row = {
            ...REVIVED_ROW,
            createdAt: "2026-12-22T08:00:00Z",
        } as unknown as BucketRegistration;
        for (const [width, layout] of [
            [1500, "table"],
            [1000, "compact"],
            [500, "cards"],
        ] as const) {
            const { unmount } = renderTable(jest.fn(), false, [row]);
            resizeTo(width);
            expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", layout);
            expect(screen.getByTestId("bucket-history")).toHaveTextContent(
                /^Registered on 2026-12-22, enabled on 2026-12-23, deleted on 2026-12-24, brought back at run time on 2026-12-24$/
            );
            expect(
                screen.getAllByTestId("bucket-history-date").map((date) => date.textContent)
            ).toEqual(["on 2026-12-22", "on 2026-12-23", "on 2026-12-24", "on 2026-12-24"]);
            unmount();
        }
    });
});

/** A configuration row a deployment created on 2027-01-04 (the populator's creation entry). */
const CREATED_ROW = {
    ...STATIC_ROW,
    bucketId: "dddddddd-4444-4444-8444-444444444444",
    bucketName: "configured",
    baseAssetsPrefix: "cfg/",
    isDefault: false,
    transitions: [
        { at: "2027-01-04T08:00:00Z", from: "none", to: "static:active", by: "deployment" },
    ],
} as unknown as BucketRegistration;

describe("a configuration row the deployment created", () => {
    it("says the deployment added it, in the table, the compact table and the cards", () => {
        for (const width of [1500, 1000, 500]) {
            const { unmount } = renderTable(jest.fn(), false, [CREATED_ROW]);
            resizeTo(width);
            expect(screen.getByTestId("bucket-history")).toHaveTextContent(
                /^Added by the deployment on 2027-01-04$/
            );
            expect(
                screen.getAllByTestId("bucket-history-date").map((date) => date.textContent)
            ).toEqual(["on 2027-01-04"]);
            unmount();
        }
    });
});

/** The same row after a deployment removed it from the configuration on 2027-03-01. */
const REMOVED_ROW = {
    ...CREATED_ROW,
    bucketId: "dddddddd-5555-4444-8444-444444444444",
    bucketName: "removed",
    status: "disconnected",
    retiredAt: "2027-03-01T09:00:00Z",
    transitions: [
        {
            at: "2027-03-01T09:00:00Z",
            from: "static:active",
            to: "static:disconnected",
            by: "deployment",
        },
        ...(CREATED_ROW.transitions ?? []),
    ],
} as unknown as BucketRegistration;

const REMOVED_NOTE =
    "Removed from the deployment configuration. Register the same bucket and prefix at run time, or add it to the configuration again, to bring it back.";

describe("a configuration row the deployment removed", () => {
    it("says a removed configuration row was removed and how to bring it back, where the note stands", () => {
        // The whole table: the Actions cell; the compact table: the Bucket cell; the cards: the foot.
        for (const [width, place] of [
            [1500, "Actions"],
            [1000, "Bucket"],
            [500, "card"],
        ] as const) {
            const { unmount } = renderTable(jest.fn(), false, [REMOVED_ROW, CREATED_ROW]);
            resizeTo(width);
            const notes = screen.getAllByTestId("bucket-configuration-note");
            expect(notes).toHaveLength(2);
            expect(notes.map((note) => note.textContent).sort()).toEqual(
                ["Defined in the deployment configuration", REMOVED_NOTE].sort()
            );
            const removedNote = notes.find((note) => note.textContent === REMOVED_NOTE)!;
            if (place === "card") {
                const card = removedNote.closest("li") as HTMLElement;
                expect(within(card).getByText("removed")).toBeInTheDocument();
                expect(card).toHaveTextContent("Disconnected");
            } else {
                const table = screen.getByRole("table", { name: "Buckets" });
                const cells = within(rowOf(table, "removed")).getAllByRole("cell");
                expect(cells[headers().indexOf(place)]).toContainElement(removedNote);
            }
            // The active row keeps its note; the removed row reads its creation and removal.
            expect(screen.getAllByText("Defined in the deployment configuration")).toHaveLength(1);
            expect(
                screen
                    .getAllByTestId("bucket-history")
                    .map((line) => line.textContent)
                    .sort()
            ).toEqual(
                [
                    "Added by the deployment on 2027-01-04",
                    "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-03-01",
                ].sort()
            );
            unmount();
        }
    });

    it("keeps the source line of a removed configuration row read-only", () => {
        renderTable(jest.fn(), true, [REMOVED_ROW]);
        resizeTo(1000);
        expect(screen.queryByTestId("bucket-configuration-note")).not.toBeInTheDocument();
        expect(screen.getByText("Deployment configuration")).toBeInTheDocument();
    });
});

/** A configuration row a deployment created, the next one removed and a later one named again. */
const RETURNED_ROW = {
    ...CREATED_ROW,
    bucketId: "dddddddd-6666-4444-8444-444444444444",
    bucketName: "returned",
    transitions: [
        {
            at: "2027-03-01T10:00:00.123456+00:00",
            from: "static:disconnected",
            to: "static:active",
            by: "deployment",
        },
        {
            at: "2027-02-01T09:00:00Z",
            from: "static:active",
            to: "static:disconnected",
            by: "deployment",
        },
        ...(CREATED_ROW.transitions ?? []),
    ],
} as unknown as BucketRegistration;

const RETURNED_LINE =
    "Added by the deployment on 2027-01-04, removed from the deployment configuration on 2027-02-01, added again by the deployment on 2027-03-01";

describe("a configuration row the deployment named again", () => {
    it("reads every step in date order, each date whole, in the table, the compact table and the cards", () => {
        for (const width of [1500, 1000, 500]) {
            const { unmount } = renderTable(jest.fn(), false, [RETURNED_ROW]);
            resizeTo(width);
            expect(screen.getByTestId("bucket-history")).toHaveTextContent(
                new RegExp(`^${RETURNED_LINE}$`)
            );
            expect(
                screen.getAllByTestId("bucket-history-date").map((date) => date.textContent)
            ).toEqual(["on 2027-01-04", "on 2027-02-01", "on 2027-03-01"]);
            // Active again: the configuration note, not the removed one.
            expect(screen.getByTestId("bucket-configuration-note")).toHaveTextContent(
                /^Defined in the deployment configuration$/
            );
            unmount();
        }
    });
});

describe("the list's order", () => {
    const at = (bucketName: string, baseAssetsPrefix: string, region: string) =>
        ({
            ...PENDING_ROW,
            bucketId: `${bucketName}:${baseAssetsPrefix}`,
            bucketName,
            baseAssetsPrefix,
            bucketRegion: region,
        } as unknown as BucketRegistration);
    // In the API's order: one bucket's prefixes apart.
    const API_ORDER = [
        at("d20", "web/", "us-west-2"),
        at("main", "/", "us-east-1"),
        at("d20", "/", "eu-west-1"),
        at("move", "x/", "us-east-2"),
        at("d20", "cfg/", "ap-south-1"),
    ];
    const locations = (table: HTMLElement) =>
        within(table)
            .getAllByRole("row")
            .slice(1)
            .map((row) => {
                const cell = within(row).getAllByRole("cell")[0];
                const name = cell.querySelector(".font-medium")?.textContent;
                const prefix = within(cell).getByTestId("bucket-path-shown").textContent;
                return `${name} ${prefix}`;
            });
    const sortOf = (table: HTMLElement, name: string) =>
        within(table)
            .getAllByRole("columnheader")
            .find((header) => headerName(header) === name)
            ?.getAttribute("aria-sort");

    it("starts sorted by Bucket, ascending: bucket name, then prefix", () => {
        renderTable(jest.fn(), false, API_ORDER);
        resizeTo(1500);
        const table = screen.getByRole("table", { name: "Buckets" });
        expect(locations(table)).toEqual(["d20 /", "d20 cfg/", "d20 web/", "main /", "move x/"]);
        expect(sortOf(table, "Bucket")).toBe("ascending");
        expect(sortOf(table, "Region")).toBe("none");
    });

    it("keeps the user's own sort, also when the rows are loaded again", async () => {
        const user = userEvent.setup();
        const view = renderTable(jest.fn(), false, API_ORDER);
        resizeTo(1500);
        const table = () => screen.getByRole("table", { name: "Buckets" });
        const byRegion = ["d20 cfg/", "d20 /", "main /", "move x/", "d20 web/"];
        await user.click(within(table()).getByRole("button", { name: /^Region/ }));
        expect(sortOf(table(), "Region")).toBe("ascending");
        expect(sortOf(table(), "Bucket")).toBe("none");
        expect(locations(table())).toEqual(byRegion);
        view.rerender(
            <BucketTable
                rows={[...API_ORDER].reverse()}
                readOnly={false}
                enabledFeatures={["RUNTIMEBUCKETS"]}
                routes={ROUTES}
                onAction={jest.fn()}
            />
        );
        expect(sortOf(table(), "Region")).toBe("ascending");
        expect(locations(table())).toEqual(byRegion);
        // The Bucket column sorts the way the default does; a second click turns it descending.
        await user.click(within(table()).getByRole("button", { name: /^Bucket/ }));
        expect(locations(table())).toEqual(["d20 /", "d20 cfg/", "d20 web/", "main /", "move x/"]);
        await user.click(within(table()).getByRole("button", { name: /^Bucket/ }));
        expect(sortOf(table(), "Bucket")).toBe("descending");
        expect(locations(table())).toEqual(["move x/", "main /", "d20 web/", "d20 cfg/", "d20 /"]);
    });

    it("says the sort covers the loaded rows while more remain", () => {
        render(
            <BucketTable
                rows={API_ORDER}
                readOnly={false}
                enabledFeatures={["RUNTIMEBUCKETS"]}
                routes={ROUTES}
                onAction={jest.fn()}
                sortScopeNote="Sorted within the 5 buckets loaded so far."
            />
        );
        resizeTo(1500);
        expect(screen.getByText("Sorted within the 5 buckets loaded so far.")).toBeInTheDocument();
    });
});

describe("the whole table's Source column", () => {
    it('keeps "Added at run time" on one line, and lets "Deployment configuration" break between its words', () => {
        renderTable();
        resizeTo(1500);
        const table = screen.getByRole("table", { name: "Buckets" });
        const index = headers().indexOf("Source");
        const labels = within(table)
            .getAllByRole("row")
            .slice(1)
            .map((row) => within(row).getAllByRole("cell")[index].firstElementChild as HTMLElement);
        expect(labels.map((label) => label.textContent).sort()).toEqual([
            "Added at run time",
            "Added at run time",
            "Deployment configuration",
        ]);
        for (const label of labels) {
            if (label.textContent === "Added at run time") {
                expect(label).toHaveClass("whitespace-nowrap");
            } else {
                expect(label).not.toHaveClass("whitespace-nowrap");
            }
        }
    });

    it("lets a removed configuration row's longer note take more of the Actions column's room", () => {
        renderTable(jest.fn(), false, [REMOVED_ROW, CREATED_ROW]);
        resizeTo(1500);
        const notes = screen.getAllByTestId("bucket-configuration-note");
        const removed = notes.find((note) => note.textContent === REMOVED_NOTE)!;
        const active = notes.find((note) => note.textContent !== REMOVED_NOTE)!;
        // The same least width (the narrowest whole table does not grow), a wider cap.
        expect(removed).toHaveClass("min-w-[8rem]", "max-w-[24rem]");
        expect(active).toHaveClass("min-w-[8rem]", "max-w-[10rem]");
    });
});
