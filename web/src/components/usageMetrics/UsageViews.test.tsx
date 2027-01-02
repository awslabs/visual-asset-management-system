/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Where usage shows (#3103): the database list columns (a dash for unreadable metrics, never zero;
 * three columns by default, the rest in the preferences), the per-file popover and the details
 * panel block, and the asset details pane with the switch on and off.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createDatabaseListDefinition } from "../list/list-definitions/DatabaseListDefinition";
import { createAssetListDefinition } from "../list/list-definitions/AssetListDefinition";
import { FileUsageDetails, FileUsagePopover, fileUsageRows } from "./FileUsage";
import { usageMetricsEnabled, withDatabaseUsageFields } from "./usageMetricsView";
import { appCache } from "../../services/appCache";

const METRICS = {
    dl: { count: 7, lastAt: "2026-12-26T10:00:00.000Z" },
    dlViewer: { count: 2, lastAt: "2026-12-27T10:00:00.000Z" },
    ul: { count: 1, lastAt: "2026-12-20T08:00:00.000Z" },
    wf: { count: 0 },
    fav: { count: 4 },
};

describe("asset list definition", () => {
    it("changes nothing with the switch off: every column shows and none is hidden", () => {
        const def: any = createAssetListDefinition();
        expect(def.hiddenColumns).toBeUndefined();
        expect(def.visibleColumns).toEqual([
            "assetName",
            "databaseId",
            "description",
            "assetType",
            "tags",
        ]);
    });

    it("with the usage columns, starts Tags, Description and the extra usage columns hidden but keeps them in the preferences", () => {
        const def: any = createAssetListDefinition({ showUsageMetrics: true });
        const shown = def.visibleColumns.filter((c: string) => !def.hiddenColumns.includes(c));
        // The star and Total Downloads stay; five columns fit a 1280 px page with the navigation open.
        expect(shown).toEqual([
            "assetName",
            "favorite",
            "databaseId",
            "assetType",
            "usageDownloads",
        ]);
        expect(def.visibleColumns).toContain("tags");
        expect(def.hiddenColumns).toEqual(
            expect.arrayContaining(["tags", "description", "usageUploads", "usageLastDownload"])
        );
        const ids = def.columnDefinitions.map((c: any) => c.id);
        expect(ids).toContain("tags");
        expect(ids).toContain("description");
        expect(def.visibleColumns).toContain("description");
    });
});

describe("database list definition", () => {
    const items = [{ databaseId: "d" }];
    it("has no usage column with the switch off, and keeps the default hidden columns", () => {
        const def = createDatabaseListDefinition({ items });
        expect(def.visibleColumns.some((c: string) => c.startsWith("usage"))).toBe(false);
        expect(def.hiddenColumns).toEqual([
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
            "baseAssetsPrefix",
            "bucketLayout",
        ]);
    });

    it("shows only downloads by default, the rest in the preferences", () => {
        const def = createDatabaseListDefinition({ items, showUsageMetrics: true });
        const shown = def.visibleColumns.filter(
            (c: string) => !(def.hiddenColumns || []).includes(c)
        );
        expect(shown).toEqual(expect.arrayContaining(["usageDownloads"]));
        expect(def.hiddenColumns || []).toEqual(
            expect.arrayContaining([
                "usageUploads",
                "usageFavorites",
                "usageViewerDownloads",
                "usageLastDownload",
                "usageLastViewed",
                "usageLastUpload",
            ])
        );
        expect(shown).not.toContain("usageViewerDownloads");
        // Six default columns keep the table inside a 1280 px page: the two Restrict columns, the
        // Metadata link column and the base prefix and layout start hidden when the usage columns show.
        expect(shown).toEqual([
            "databaseId",
            "description",
            "assetCount",
            "usageDownloads",
            "bucketName",
            "assetLocation",
        ]);
        expect(def.hiddenColumns).toEqual(
            expect.arrayContaining([
                "restrictMetadataOutsideSchemas",
                "restrictFileUploadsToExtensions",
                "metadata",
            ])
        );
        const labels = def.columnDefinitions.map((c: any) => c.header);
        expect(labels).toEqual(
            expect.arrayContaining([
                "Total Downloads",
                "Total Uploads",
                "Total Favorites",
                "Total Viewer downloads",
                "Last viewed",
            ])
        );
    });

    const cell = (def: any, id: string, row: any) => {
        const column = def.columnDefinitions.find((c: any) => c.id === id);
        const Cell = column.CellWrapper;
        render(<Cell item={row}>{row[id]}</Cell>);
    };

    it("shows a dash with an accessible label for a database whose metrics are null", () => {
        const def = createDatabaseListDefinition({ items, showUsageMetrics: true });
        const [row] = withDatabaseUsageFields([{ databaseId: "d", metrics: null } as any]);
        cell(def, "usageDownloads", row);
        expect(screen.getByText("Usage not available")).toBeInTheDocument();
        expect(screen.getByText("\u2014")).toHaveAttribute("aria-hidden", "true");
        expect(screen.queryByText("0")).toBeNull();
    });

    it("shows a real zero as 0 and the counts of a readable database", () => {
        const def = createDatabaseListDefinition({ items, showUsageMetrics: true });
        const [row] = withDatabaseUsageFields([
            { databaseId: "d", metrics: { dl: { count: 0 }, fav: { count: 4 } } } as any,
        ]);
        cell(def, "usageDownloads", row);
        expect(screen.getByText("0")).toBeInTheDocument();
    });
});

describe("file usage", () => {
    it("lists the four rows, with the actor only when sent", () => {
        const rows = fileUsageRows({
            ...METRICS,
            dl: { ...METRICS.dl, lastBy: "alice" },
        } as any);
        expect(rows.map((r) => r.label)).toEqual([
            "Downloads",
            "Viewer downloads",
            "Last download",
            "Last viewed",
        ]);
        expect(rows[2].by).toBe("alice");
        expect(rows[3].by).toBeNull();
    });

    it("opens a keyboard-reachable popover without selecting the row", async () => {
        const onRowClick = jest.fn();
        render(
            <div onClick={onRowClick}>
                <FileUsagePopover fileName="pump.glb" metrics={METRICS as any} />
            </div>
        );
        const button = screen.getByRole("button", { name: "Usage of pump.glb" });
        button.focus();
        await userEvent.keyboard("{Enter}");
        await waitFor(() => expect(screen.getByText("Viewer downloads")).toBeInTheDocument());
        expect(onRowClick).not.toHaveBeenCalled();
    });

    it("names the file first in the popover, since the popover may cover its row", async () => {
        render(<FileUsagePopover fileName="pump.glb" metrics={METRICS as any} />);
        await userEvent.click(screen.getByRole("button", { name: "Usage of pump.glb" }));
        const name = await screen.findByTestId("file-usage-name");
        expect(name).toHaveTextContent("pump.glb");
        expect(screen.getByRole("dialog")).toContainElement(name);
    });

    it("uses a Cloudscape button as the trigger, with no raw button or inline layout styles", () => {
        const { container } = render(
            <FileUsagePopover fileName="pump.glb" metrics={METRICS as any} />
        );
        const button = screen.getByTestId("file-usage-button");
        expect(button.tagName).toBe("BUTTON");
        expect(button.className).toMatch(/awsui_/);
        // The variant sets the 24 px target and the focus ring; `link` or `normal` would lose both.
        expect(button.className).toMatch(/variant-inline-icon/);
        expect(button.className).not.toMatch(/variant-link/);
        expect(button.getAttribute("style")).toBeNull();
        expect(container.querySelector("[style*='var(--vams-color-info']")).toBeNull();
    });

    it("shows a dash when no counters were returned for the selected file", () => {
        render(<FileUsageDetails metrics={null} />);
        expect(screen.getByText("Usage not available")).toBeInTheDocument();
    });
});

describe("the config switch", () => {
    afterEach(() => localStorage.clear());
    it("reads the app cache", () => {
        appCache.setItem("config", { featuresEnabled: ["USAGEMETRICS"] });
        expect(usageMetricsEnabled()).toBe(true);
        appCache.setItem("config", { featuresEnabled: [] });
        expect(usageMetricsEnabled()).toBe(false);
    });
});
