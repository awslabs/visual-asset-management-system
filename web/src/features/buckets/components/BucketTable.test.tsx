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
import {
    BUCKET_CARD_FOUR_COLUMNS_FROM_PX,
    BUCKET_CARD_LAYOUT_BELOW_PX,
    BUCKET_COMPACT_TABLE_BELOW_PX,
} from "../constants";
import { BucketRegistration } from "../bucketRegistrations";
import { ACTIVE_ROW, PENDING_ROW, STATIC_ROW } from "../bucketRegistrations.testdata";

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

const headers = () =>
    within(screen.getByRole("table", { name: "Buckets" }))
        .getAllByRole("columnheader")
        .map((header) => header.textContent?.trim());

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
        const details = within(table).getAllByTestId("bucket-compact-detail");
        expect(details).toHaveLength(3);
        expect(within(details[0]).getByText("Deployment configuration")).toBeInTheDocument();
        expect(within(details[1]).getByText("Added at run time on 2027-01-05")).toBeInTheDocument();
        expect(within(details[2]).getByText("Accelerated")).toBeInTheDocument();
        expect(screen.getByLabelText("Actions for scans/lidar/")).toBeInTheDocument();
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
        expect(within(cards[1]).getByText("lidar/")).toBeInTheDocument();
        expect(within(cards[1]).getByText("Pending")).toBeInTheDocument();
        expect(within(cards[1]).getByText("{databaseId}/{assetId}")).toBeInTheDocument();
        expect(within(cards[1]).getByText("Added at run time on 2027-01-05")).toBeInTheDocument();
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
        const layout = values.find((value) => value.textContent === "{databaseId}/{assetId}")!;
        expect(layout).toBeDefined();
        // The only break opportunity is the one after the slash, and the value does not break
        // anywhere else.
        expect(layout.innerHTML).toBe("{databaseId}/<wbr>{assetId}");
        expect(layout.className).toContain("[overflow-wrap:break-word]");
        expect(layout.className).not.toContain("anywhere");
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

    it("returns to the table when the content widens again", () => {
        renderTable();
        resizeTo(500);
        expect(screen.queryByRole("table")).not.toBeInTheDocument();
        resizeTo(1500);
        expect(screen.getByRole("table", { name: "Buckets" })).toBeInTheDocument();
    });
});
