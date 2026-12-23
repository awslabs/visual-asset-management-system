/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { appCache } from "../services/appCache";
import TransfersPage, { uploadsSummary } from "./TransfersPage";

let mockAllowed = true;
let mockRoutesLoading = false;
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: mockRoutesLoading,
        failed: false,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            mockAllowed && method === "GET" && path === "/download/zip",
    }),
}));
jest.mock("../components/zipDownloads/ZipDownloadsTable", () => ({
    __esModule: true,
    default: () => <div data-testid="download-queue-table" />,
}));
const mockSnapshot = {
    items: [] as any[],
    activeCount: 0,
    aggregatePercent: 0,
    needsAttention: false,
};
jest.mock("../transfers", () => ({
    initTransfers: jest.fn().mockResolvedValue(undefined),
    uploadSessionsEnabled: () =>
        (
            require("../services/appCache").appCache.getItem("config")?.featuresEnabled ?? []
        ).includes("UPLOADSESSIONS"),
    useTransferSnapshot: () => mockSnapshot,
    getTransferEngine: () => ({}),
}));
jest.mock("../transfers/TransferPanel", () => ({
    TransferRow: ({ item }: any) => <li data-testid="transfer-row">{item.id}</li>,
}));
const mockDownloads = { items: [] as any[] };
jest.mock("../transfers/downloads", () => ({
    ...jest.requireActual("../transfers/downloads"),
    useDownloadSnapshot: () => mockDownloads,
}));
jest.mock("../transfers/DownloadRow", () => ({
    DownloadRow: ({ item }: any) => (
        <li data-testid="download-row" data-download-state={item.state}>
            {item.fileName}
        </li>
    ),
}));

const config = (features: string[]) => appCache.setItem("config", { featuresEnabled: features });

describe("TransfersPage", () => {
    beforeEach(() => {
        mockAllowed = true;
        mockRoutesLoading = false;
        mockSnapshot.items = [];
        mockSnapshot.needsAttention = false;
    });
    afterEach(() => localStorage.clear());

    it("opens with the page shell, an h1 and the document title", () => {
        config(["UPLOADSESSIONS"]);
        const { container } = render(<TransfersPage />);
        const heading = screen.getByRole("heading", { level: 1, name: "Transfers" });
        const shell = container.firstElementChild as HTMLElement;
        expect(shell).toContainElement(heading);
        expect(shell.className).toMatch(/\bawsui_p-top-m_/);
        expect(shell.className).toMatch(/\bawsui_p-horizontal-l_/);
        expect(document.title).toBe("VAMS - Transfers");
    });

    it("states that the feature is off and shows no segments", () => {
        config([]);
        render(<TransfersPage />);
        expect(screen.getByText("Transfers are not available")).toBeInTheDocument();
        expect(screen.queryByRole("tab", { name: "Uploads" })).toBeNull();
    });

    it("shows the empty Uploads text, then the rows the queue holds", () => {
        config(["UPLOADSESSIONS"]);
        const { rerender } = render(<TransfersPage />);
        expect(screen.getByTestId("transfers-uploads-empty")).toBeInTheDocument();
        mockSnapshot.items = [{ id: "a", state: "active" }];
        rerender(<TransfersPage />);
        expect(screen.getAllByTestId("transfer-row")).toHaveLength(1);
    });

    it("shows the summary on screen only when there are uploads, and announces it either way", () => {
        config(["UPLOADSESSIONS"]);
        const { container, rerender } = render(<TransfersPage />);
        // Empty: the empty-state text is the one visible message; the summary is announced only.
        const shown = screen
            .getAllByText(/^No uploads\./)
            .filter((el) => el.checkVisibility?.() !== false && !el.closest("[hidden]"));
        expect(shown).toHaveLength(1);
        expect(shown[0]).toHaveAttribute("data-testid", "transfers-uploads-empty");
        // The summary is still rendered (hidden), so the live region keeps announcing it.
        expect(container.querySelector("[hidden]")?.textContent).toBe("No uploads.");

        mockSnapshot.items = [{ id: "a", state: "active" }];
        rerender(<TransfersPage />);
        expect(screen.getAllByText("1 upload, 1 in progress.").length).toBeGreaterThan(0);
    });

    it("shows the empty Downloads state and what a reload does to a download", () => {
        config(["UPLOADSESSIONS"]);
        mockDownloads.items = [];
        render(<TransfersPage />);
        fireEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        expect(screen.getByTestId("transfers-downloads-empty")).toBeInTheDocument();
        expect(screen.getByText(/shows as Interrupted/)).toBeInTheDocument();
    });

    it("lists each download the queue tracks in the Downloads segment", () => {
        config(["UPLOADSESSIONS"]);
        mockDownloads.items = [
            { id: "a", fileName: "scene/a.bin", state: "active" },
            { id: "b", fileName: "scene/b.bin", state: "interrupted" },
        ];
        render(<TransfersPage />);
        fireEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        const rows = screen.getAllByTestId("download-row");
        expect(rows.map((r) => r.getAttribute("data-download-state"))).toEqual([
            "active",
            "interrupted",
        ]);
        expect(screen.queryByTestId("transfers-downloads-empty")).toBeNull();
        expect(screen.getAllByText("2 downloads, 1 in progress.").length).toBeGreaterThan(0);
        mockDownloads.items = [];
    });

    it("offers Archive only with Download as Zip on and the API allowing the job list", () => {
        config(["UPLOADSESSIONS", "ZIPDOWNLOADS"]);
        const { unmount } = render(<TransfersPage />);
        fireEvent.click(screen.getByRole("tab", { name: "Archive" }));
        expect(screen.getByTestId("download-queue-table")).toBeInTheDocument();
        unmount();

        mockAllowed = false;
        const second = render(<TransfersPage />);
        expect(screen.queryByRole("tab", { name: "Archive" })).toBeNull();
        second.unmount();

        mockAllowed = true;
        config(["UPLOADSESSIONS"]);
        render(<TransfersPage />);
        expect(screen.queryByRole("tab", { name: "Archive" })).toBeNull();
    });

    it("hides Archive while the route listing loads", () => {
        config(["UPLOADSESSIONS", "ZIPDOWNLOADS"]);
        mockRoutesLoading = true;
        render(<TransfersPage />);
        expect(screen.queryByRole("tab", { name: "Archive" })).toBeNull();
    });
});

describe("uploadsSummary", () => {
    it("names the counts and the need for attention", () => {
        expect(uploadsSummary([], false)).toBe("No uploads.");
        expect(uploadsSummary([{ state: "active" }, { state: "succeeded" }], false)).toBe(
            "2 uploads, 1 in progress."
        );
        expect(uploadsSummary([{ state: "signInRequired" }], true)).toBe(
            "1 upload, 1 in progress. Some need your attention."
        );
    });
});
