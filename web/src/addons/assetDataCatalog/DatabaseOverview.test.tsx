/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { act } from "@testing-library/react";
import DatabaseOverview, {
    INCLUDED_CARDS_BELOW_PX,
    INCLUDED_ID_COLUMN_FROM_PX,
    includedLayout,
    tableFilesText,
} from "./DatabaseOverview";

const ASSETS = [
    { assetId: "a1", fileCount: 12, tableFileCount: 3, tableFormats: ["parquet"] },
    { assetId: "a2", fileCount: 4, tableFileCount: 0, tableFormats: [] },
];

const renderOverview = (over: Record<string, unknown> = {}) =>
    render(
        <DatabaseOverview
            databaseId="db1"
            count={2}
            truncated={false}
            phase="ready"
            assets={ASSETS}
            formatsMissing={false}
            onLoad={jest.fn()}
            onCancel={jest.fn()}
            names={{}}
            requestNames={jest.fn()}
            {...over}
        />
    );

/**
 * A ResizeObserver that reports `px` as the observed element's content width, the way a browser
 * reports the list container (the viewport minus an open side navigation).
 */
let containerWidth = 0;
const isList = (node: Element) => node.getAttribute("data-testid") === "data-catalog-included";
const observers: { callback: ResizeObserverCallback; node?: Element }[] = [];
const originalObserver = (globalThis as any).ResizeObserver;
class FakeResizeObserver {
    entry: { callback: ResizeObserverCallback; node?: Element };
    constructor(callback: ResizeObserverCallback) {
        this.entry = { callback };
        observers.push(this.entry);
    }
    observe(node: Element) {
        this.entry.node = node;
        // Only the list container is measured here; Cloudscape's own observers get no reports.
        if (!isList(node)) return;
        this.entry.callback(
            [{ contentRect: { width: containerWidth } } as ResizeObserverEntry],
            this as unknown as ResizeObserver
        );
    }
    unobserve() {
        this.entry.node = undefined;
    }
    disconnect() {
        this.entry.node = undefined;
    }
}
const setContainerWidth = (px: number) => {
    containerWidth = px;
    (globalThis as any).ResizeObserver = FakeResizeObserver;
};
/** A later resize of the container (the side navigation opening, say). */
const resizeContainer = (px: number) =>
    act(() => {
        containerWidth = px;
        for (const entry of observers.filter((e) => e.node && isList(e.node))) {
            entry.callback(
                [{ contentRect: { width: px } } as ResizeObserverEntry],
                {} as ResizeObserver
            );
        }
    });

afterEach(() => {
    (globalThis as any).ResizeObserver = originalObserver;
    observers.length = 0;
    containerWidth = 0;
});

describe("tableFilesText", () => {
    it("states the count when the per-file read was complete", () => {
        expect(tableFilesText(ASSETS[0], false, false)).toBe("3 (parquet)");
        expect(tableFilesText(ASSETS[1], false, false)).toBe("None");
    });
    it("never says None when the read stopped at its limit", () => {
        expect(tableFilesText(ASSETS[0], false, true)).toBe("at least 3 (parquet)");
        expect(tableFilesText(ASSETS[1], false, true)).toBe("Not counted");
    });
    it("shows a dash when the read failed", () => {
        expect(tableFilesText(ASSETS[0], true, false)).toBe("-");
    });
});

test("a cut per-file read says at least in the header and Not counted in a zero row", () => {
    renderOverview({ tableFilesPartial: true });
    expect(screen.getByText("At least 1 with files that form data tables.")).toBeTruthy();
    expect(screen.getByText("Not counted")).toBeTruthy();
    expect(screen.queryByText("None")).toBeNull();
});

test("one asset reads in the singular", () => {
    renderOverview({ count: 1, assets: [ASSETS[0]] });
    expect(screen.getByTestId("data-catalog-search-scope")).toHaveTextContent(
        "This page searches the file index of 1 asset in db1 that has a Data Catalog"
    );
});

test("the cut alert says a summary query (and so this list) is refused over the limit", () => {
    renderOverview({ count: 5000, truncated: true });
    const alert = screen.getByTestId("data-catalog-cut");
    expect(alert).toHaveTextContent(
        "A rows or files query reads only the assets inside that limit"
    );
    expect(alert).toHaveTextContent(
        "a summary query, and so the Assets included list below, is refused"
    );
});

describe("includedLayout", () => {
    it("picks cards, the compact table or the full table by the content width", () => {
        expect(includedLayout(undefined)).toBe("table");
        expect(includedLayout(320)).toBe("cards");
        expect(includedLayout(INCLUDED_CARDS_BELOW_PX - 1)).toBe("cards");
        expect(includedLayout(INCLUDED_CARDS_BELOW_PX)).toBe("compact");
        expect(includedLayout(INCLUDED_ID_COLUMN_FROM_PX - 1)).toBe("compact");
        expect(includedLayout(INCLUDED_ID_COLUMN_FROM_PX)).toBe("table");
    });
});

test("a wide container shows the full table, with the full id as a title", () => {
    setContainerWidth(1200);
    renderOverview();
    expect(screen.getByTestId("data-catalog-included").getAttribute("data-layout")).toBe("table");
    expect(screen.getByRole("columnheader", { name: /Asset id/ })).toBeTruthy();
    const ids = screen.getAllByTestId("data-catalog-included-asset-id");
    expect(ids[0].getAttribute("title")).toBe("a1");
    expect(ids[0].style.textOverflow).toBe("ellipsis");
});

test("a mid-width container leaves out the id column and keeps the other four", () => {
    setContainerWidth(700);
    renderOverview();
    expect(screen.getByTestId("data-catalog-included").getAttribute("data-layout")).toBe("compact");
    expect(screen.queryByRole("columnheader", { name: /Asset id/ })).toBeNull();
    for (const header of [
        /Asset name/,
        /^Files$/,
        /Files that form data tables/,
        /Last catalogued/,
    ]) {
        expect(screen.getByRole("columnheader", { name: header })).toBeTruthy();
    }
    expect(screen.getByRole("link", { name: "a1" }).closest("[title]")?.getAttribute("title")).toBe(
        "a1"
    );
});

test("a narrow container (a wide window with the side navigation open) stacks every field in a card", () => {
    // The window can be wide; only the container's own width decides.
    setContainerWidth(450);
    renderOverview();
    const list = screen.getByTestId("data-catalog-included");
    expect(list.getAttribute("data-layout")).toBe("cards");
    expect(screen.queryByRole("columnheader")).toBeNull();
    for (const label of ["Asset id", "Files", "Files that form data tables", "Last catalogued"]) {
        expect(screen.getAllByText(label).length).toBe(ASSETS.length);
    }
    expect(screen.getByRole("link", { name: "a1" })).toBeTruthy();
    expect(screen.getByText("3 (parquet)")).toBeTruthy();
});

test("the layout follows a resize of the container", () => {
    setContainerWidth(1200);
    renderOverview();
    const list = screen.getByTestId("data-catalog-included");
    expect(list.getAttribute("data-layout")).toBe("table");
    resizeContainer(450);
    expect(screen.getByTestId("data-catalog-included").getAttribute("data-layout")).toBe("cards");
    resizeContainer(1000);
    expect(screen.getByTestId("data-catalog-included").getAttribute("data-layout")).toBe("table");
});
