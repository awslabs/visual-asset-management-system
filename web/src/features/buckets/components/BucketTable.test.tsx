/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The bucket list's two layouts (#1735): the table while the page's content is at least
 * `BUCKET_CARD_LAYOUT_BELOW_PX` wide, and one card per registration below it (the side navigation
 * narrows the content), with the same values, the status pill and the same row actions, so the
 * actions never need a sideways scroll.
 */

import React from "react";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import BucketTable from "./BucketTable";
import { BUCKET_CARD_LAYOUT_BELOW_PX } from "../constants";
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

const renderTable = (onAction = jest.fn(), readOnly = false) =>
    render(
        <BucketTable
            rows={ROWS}
            readOnly={readOnly}
            enabledFeatures={["RUNTIMEBUCKETS"]}
            routes={ROUTES}
            onAction={onAction}
        />
    );

describe("BucketTable layouts", () => {
    it("shows the table at the threshold and wider", () => {
        renderTable();
        resizeTo(BUCKET_CARD_LAYOUT_BELOW_PX);
        expect(screen.getByRole("table", { name: "Buckets" })).toBeInTheDocument();
        expect(screen.getByTestId("bucket-table")).toHaveAttribute("data-layout", "table");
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

    it("returns to the table when the content widens again", () => {
        renderTable();
        resizeTo(500);
        expect(screen.queryByRole("table")).not.toBeInTheDocument();
        resizeTo(1500);
        expect(screen.getByRole("table", { name: "Buckets" })).toBeInTheDocument();
    });
});
