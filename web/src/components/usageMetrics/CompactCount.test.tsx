/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import CompactCount from "./CompactCount";
import AssetUsagePanel, { usageGroups } from "./AssetUsagePanel";
import { FileUsageList } from "./FileUsage";

const BIG = {
    dl: { count: 5500, fileCount: 12000, lastAt: "2026-12-30T10:00:00.000Z" },
    dlViewer: { count: 2500000 },
    ul: { count: 40, lastAt: "2026-12-01T10:00:00.000Z" },
    wf: { count: 3 },
    fav: { count: 1200 },
};

describe("CompactCount", () => {
    it("shows a count under 1,000 as plain text with no tooltip trigger", () => {
        render(<CompactCount value={999} />);
        expect(screen.getByText("999")).toBeInTheDocument();
        expect(screen.queryByTestId("compact-count")).toBeNull();
    });

    it("shows 5,500 as 5.5k, reads the full number to a screen reader and is keyboard reachable", () => {
        render(<CompactCount value={5500} />);
        const trigger = screen.getByTestId("compact-count");
        expect(trigger).toHaveTextContent("5.5k");
        expect(trigger).toHaveTextContent((5500).toLocaleString());
        expect(trigger).toHaveAttribute("tabindex", "0");
        expect(screen.getByText("5.5k")).toHaveAttribute("aria-hidden", "true");
    });

    it("shows the full value with separators on focus and on hover", async () => {
        const user = userEvent.setup();
        render(<CompactCount value={2500000} />);
        await user.tab();
        expect(screen.getByTestId("compact-count")).toHaveFocus();
        const full = (2500000).toLocaleString();
        expect((await screen.findAllByText(full)).length).toBeGreaterThan(0);
        expect(await screen.findByTestId("compact-count-full")).toHaveTextContent(full);
    });

    it("shows the full value on hover", async () => {
        const user = userEvent.setup();
        render(<CompactCount value={5500} />);
        await user.hover(screen.getByTestId("compact-count"));
        expect(await screen.findByTestId("compact-count-full")).toHaveTextContent(
            (5500).toLocaleString()
        );
    });

    it("shows the full value on a tap and closes it on a tap outside", async () => {
        const user = userEvent.setup();
        render(
            <div>
                <CompactCount value={5500} />
                <button>other</button>
            </div>
        );
        expect(screen.queryByTestId("compact-count-full")).toBeNull();
        await user.click(screen.getByTestId("compact-count"));
        expect(await screen.findByTestId("compact-count-full")).toHaveTextContent(
            (5500).toLocaleString()
        );
        await user.click(screen.getByRole("button", { name: "other" }));
        await waitFor(() => expect(screen.queryByTestId("compact-count-full")).toBeNull());
    });

    it("shows a value of 2^53 - 1 without losing a digit in the full text", () => {
        render(<CompactCount value={Number.MAX_SAFE_INTEGER} />);
        expect(screen.getByTestId("compact-count")).toHaveAttribute(
            "data-full-value",
            Number.MAX_SAFE_INTEGER.toLocaleString()
        );
    });
});

describe("usage popover layout", () => {
    const state: any = { loading: false, failed: false, metrics: BIG, isFavorite: false };

    it("groups the asset figures in three columns by kind", () => {
        const groups = usageGroups(BIG as any);
        expect(groups.map((g) => g.id)).toEqual(["favorites-workflows", "downloads", "uploads"]);
        expect(groups[0].rows.map((r) => r.label)).toEqual([
            "Favorites",
            "Workflow runs",
            "Last workflow run",
        ]);
        expect(groups[1].rows.map((r) => r.label)).toEqual([
            "Downloads",
            "Viewer downloads",
            "Last download",
            "Last viewed",
        ]);
        expect(groups[2].rows.map((r) => r.label)).toEqual(["Uploads", "Last upload"]);
    });

    it("renders the headings, the short counts and every figure once", async () => {
        const user = userEvent.setup();
        render(<AssetUsagePanel usage={state} />);
        await user.click(screen.getByRole("button", { name: "Asset usage" }));
        expect(await screen.findByTestId("usage-columns")).toBeInTheDocument();
        expect(screen.getAllByTestId("usage-group-heading").map((h) => h.textContent)).toEqual([
            "Favorites and workflow runs",
            "Downloads and views",
            "Upload activity",
        ]);
        expect(screen.getAllByTestId("asset-usage-field")).toHaveLength(9);
        expect(screen.getByText("5.5k")).toBeInTheDocument();
        expect(screen.getByText("2.5M")).toBeInTheDocument();
        expect(screen.getByText("1.2k")).toBeInTheDocument();
        expect(screen.getByText("12k")).toBeInTheDocument();
    });

    it("lays out one column of downloads and views for a file", () => {
        render(<FileUsageList metrics={BIG as any} />);
        expect(screen.getAllByTestId("usage-group-heading")).toHaveLength(1);
        expect(screen.getByTestId("usage-group-downloads")).toBeInTheDocument();
        expect(screen.getByText("5.5k")).toBeInTheDocument();
    });
});
