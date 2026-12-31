/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { appCache } from "../services/appCache";
import TransfersPage, { uploadsSummary, wantsProcessedQueue } from "./TransfersPage";

let mockLoadState: "loading" | "ready" | "error" = "ready";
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
jest.mock("../features/transfers/components/ArchiveView", () => ({
    __esModule: true,
    default: () => <div data-testid="archive-view" />,
}));
const mockSnapshot = {
    items: [] as any[],
    activeCount: 0,
    aggregatePercent: 0,
    needsAttention: false,
};
jest.mock("../transfers", () => ({
    initTransfers: jest.fn().mockResolvedValue(undefined),
    refreshRemoteSessions: jest.fn().mockResolvedValue(undefined),
    uploadSessionsEnabled: () =>
        (
            require("../services/appCache").appCache.getItem("config")?.featuresEnabled ?? []
        ).includes("UPLOADSESSIONS"),
    useTransferSnapshot: () => mockSnapshot,
    useTransfersLoadState: () => mockLoadState,
    getTransferEngine: () => ({}),
}));
const mockDownloads = { items: [] as any[] };
jest.mock("../transfers/downloads", () => ({
    ...jest.requireActual("../transfers/downloads"),
    useDownloadSnapshot: () => mockDownloads,
}));
jest.mock("../features/transfers/components/DownloadRow", () => ({
    __esModule: true,
    default: ({ item, variant }: any) => (
        <li data-testid="download-row" data-download-state={item.state} data-variant={variant}>
            {item.fileName}
        </li>
    ),
}));
jest.mock("../features/transfers/components/UploadRow", () => ({
    __esModule: true,
    default: ({ item, variant }: any) => (
        <li data-testid="transfer-row" data-variant={variant}>
            {item.id}
        </li>
    ),
}));

const config = (features: string[]) => appCache.setItem("config", { featuresEnabled: features });

describe("TransfersPage load states", () => {
    afterEach(() => {
        mockLoadState = "ready";
        localStorage.clear();
    });

    it("shows a loading state, then an error state with an alert role", () => {
        config(["UPLOADSESSIONS"]);
        mockLoadState = "loading";
        const { rerender } = render(<TransfersPage />);
        expect(screen.getByRole("status")).toHaveTextContent("Loading uploads");
        mockLoadState = "error";
        rerender(<TransfersPage />);
        expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded");
    });

    it("warns when an upload waits for the user", () => {
        config(["UPLOADSESSIONS"]);
        mockSnapshot.items = [{ id: "a", state: "needsFiles" }];
        mockSnapshot.needsAttention = true;
        render(<TransfersPage />);
        expect(screen.getByTestId("transfer-notice")).toHaveTextContent("Some uploads need you");
        mockSnapshot.items = [];
        mockSnapshot.needsAttention = false;
    });
});

describe("TransfersPage", () => {
    beforeEach(() => {
        mockAllowed = true;
        mockRoutesLoading = false;
        mockLoadState = "ready";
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
        // The orchestration page shell: Tailwind lane, same gutters as the other orchestration pages.
        expect(shell.className).toContain("orchestration-root");
        expect(shell.className).toContain("orchestration-page");
        expect(screen.getByText(/Your uploads and downloads in this browser/)).toBeInTheDocument();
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
        // The page uses the wide row and a column header.
        expect(screen.getByTestId("transfer-row")).toHaveAttribute("data-variant", "wide");
        expect(screen.getByTestId("transfer-columns")).toBeInTheDocument();
    });

    it("shows the summary on screen only when there are uploads, and announces it either way", () => {
        config(["UPLOADSESSIONS"]);
        const { container, rerender } = render(<TransfersPage />);
        // Empty: the empty-state text is the one visible message; the summary is announced only.
        const shown = screen
            .getAllByText(/^No uploads$/)
            .filter((el) => el.checkVisibility?.() !== false && !el.closest("[hidden]"));
        expect(shown).toHaveLength(1);
        expect(shown[0].closest('[data-testid="transfers-uploads-empty"]')).not.toBeNull();
        // The summary is still rendered (hidden), so the live region keeps announcing it.
        expect(container.querySelector("[hidden]")?.textContent).toBe("No uploads.");

        mockSnapshot.items = [{ id: "a", state: "active" }];
        rerender(<TransfersPage />);
        expect(screen.getAllByText("1 upload, 1 in progress.").length).toBeGreaterThan(0);
    });

    it("shows the empty Downloads state and what a reload does to a download", async () => {
        config(["UPLOADSESSIONS"]);
        mockDownloads.items = [];
        render(<TransfersPage />);
        await userEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        expect(screen.getByTestId("transfers-downloads-empty")).toBeInTheDocument();
        expect(screen.getByText(/shows as Interrupted/)).toBeInTheDocument();
    });

    it("lists each download the queue tracks in the Downloads segment, in the wide row", async () => {
        config(["UPLOADSESSIONS"]);
        mockDownloads.items = [
            { id: "a", fileName: "scene/a.bin", state: "active" },
            { id: "b", fileName: "scene/b.bin", state: "interrupted" },
        ];
        render(<TransfersPage />);
        await userEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        const rows = screen.getAllByTestId("download-row");
        expect(rows.map((r) => r.getAttribute("data-download-state"))).toEqual([
            "active",
            "interrupted",
        ]);
        expect(rows[0]).toHaveAttribute("data-variant", "wide");
        expect(screen.getByTestId("transfer-columns")).toBeInTheDocument();
        expect(screen.queryByTestId("transfers-downloads-empty")).toBeNull();
        expect(screen.getAllByText("2 downloads, 1 in progress.").length).toBeGreaterThan(0);
        mockDownloads.items = [];
    });

    it("has two segments, Uploads and Downloads, and no separate Archive segment", () => {
        config(["UPLOADSESSIONS", "ZIPDOWNLOADS"]);
        render(<TransfersPage />);
        expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual([
            "Uploads",
            "Downloads",
        ]);
    });

    it("puts the Processed Download Queue under Downloads only with Download as Zip on and the API allowing the job list", async () => {
        config(["UPLOADSESSIONS", "ZIPDOWNLOADS"]);
        const { unmount } = render(<TransfersPage />);
        await userEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        expect(
            screen.getByRole("heading", { level: 2, name: "Active downloads" })
        ).toBeInTheDocument();
        const queue = screen.getByTestId("transfers-processed-queue");
        expect(
            screen.getByRole("heading", { level: 2, name: "Processed Download Queue" })
        ).toBeInTheDocument();
        expect(queue).toContainElement(screen.getByTestId("archive-view"));
        unmount();

        mockAllowed = false;
        const second = render(<TransfersPage />);
        await userEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        expect(screen.queryByTestId("transfers-processed-queue")).toBeNull();
        expect(screen.getByTestId("transfers-active-downloads")).toBeInTheDocument();
        second.unmount();

        mockAllowed = true;
        config(["UPLOADSESSIONS"]);
        render(<TransfersPage />);
        await userEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        expect(screen.queryByTestId("transfers-processed-queue")).toBeNull();
    });

    it("hides the queue while the route listing loads", async () => {
        config(["UPLOADSESSIONS", "ZIPDOWNLOADS"]);
        mockRoutesLoading = true;
        render(<TransfersPage />);
        await userEvent.click(screen.getByRole("tab", { name: "Downloads" }));
        expect(screen.queryByTestId("transfers-processed-queue")).toBeNull();
    });

    it("opens on Downloads at the queue for ?view=processed (the old page's redirect)", () => {
        config(["UPLOADSESSIONS", "ZIPDOWNLOADS"]);
        window.location.hash = "#/transfers?view=processed";
        render(<TransfersPage />);
        expect(screen.getByRole("tab", { name: "Downloads" })).toHaveAttribute(
            "aria-selected",
            "true"
        );
        expect(screen.getByTestId("transfers-processed-queue")).toBeInTheDocument();
        window.location.hash = "";
    });
});

describe("wantsProcessedQueue", () => {
    it("reads the view parameter of the hash route", () => {
        expect(wantsProcessedQueue("#/transfers?view=processed")).toBe(true);
        expect(wantsProcessedQueue("#/transfers/?view=processed&x=1")).toBe(true);
        expect(wantsProcessedQueue("#/transfers")).toBe(false);
        expect(wantsProcessedQueue("#/transfers?view=other")).toBe(false);
        expect(wantsProcessedQueue("")).toBe(false);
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
