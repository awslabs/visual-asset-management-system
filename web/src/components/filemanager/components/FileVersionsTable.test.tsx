/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { FileVersionsTable } from "./FileVersionsTable";

jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    revertFileVersion: jest.fn(),
}));
jest.mock("../../../services/AssetVersionService", () => ({
    fetchFileVersions: jest.fn(),
}));

const mockCan = jest.fn();
jest.mock("../../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: mockCan }),
}));

const { fetchFileVersions } = require("../../../services/AssetVersionService");

const version = (over: Record<string, any> = {}) => ({
    versionId: "v-current",
    lastModified: "2026-09-12T15:30:18+00:00",
    size: 188336,
    isLatest: true,
    storageClass: "STANDARD",
    isArchived: false,
    assetVersionIds: [],
    changeSource: "workflowExecution",
    changeUserId: "scheurik",
    changeWorkflowId: "conversion-3d-basic",
    changeWorkflowExecutionId: "571a47bf03d645f08f9c11606f4f251e", // pragma: allowlist secret
    ...over,
});

/** Stands in for the execution detail page so the navigation itself is what gets asserted. */
const ExecutionProbe: React.FC = () => {
    const { executionId } = useParams();
    return <div data-testid="execution-page">{executionId}</div>;
};

function renderTable(versions: any[], onNavigateAway?: () => void) {
    fetchFileVersions.mockResolvedValue([true, { versions }]);
    return render(
        <MemoryRouter initialEntries={["/databases/db1/assets/a1"]}>
            <Routes>
                <Route
                    path="/databases/:databaseId/assets/:assetId"
                    element={
                        <FileVersionsTable
                            databaseId="db1"
                            assetId="a1"
                            filePath="a1/optimized/BoomBox.glb"
                            fileName="BoomBox.glb"
                            displayMode="modal"
                            visible
                            onNavigateAway={onNavigateAway}
                        />
                    }
                />
                <Route path="/executions/:executionId" element={<ExecutionProbe />} />
            </Routes>
        </MemoryRouter>
    );
}

describe("FileVersionsTable — View execution link", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("dismisses the host first, then navigates to the execution detail route", async () => {
        const onNavigateAway = jest.fn();
        renderTable([version()], onNavigateAway);

        const link = await screen.findByText("View execution");
        // The existing provenance rendering stays: the source is the primary text of the cell.
        expect(screen.getByText("Workflow Execution")).toBeInTheDocument();

        await userEvent.click(link);

        expect(onNavigateAway).toHaveBeenCalledTimes(1);
        const page = await screen.findByTestId("execution-page");
        // pragma: allowlist nextline secret
        expect(page).toHaveTextContent("571a47bf03d645f08f9c11606f4f251e");
    });

    it("renders the link only on rows written by a workflow execution", async () => {
        renderTable([
            version(),
            version({
                versionId: "v-older",
                isLatest: false,
                changeSource: "upload",
                changeUserId: "alice",
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
            }),
            version({
                versionId: "v-oldest",
                isLatest: false,
                changeSource: "fileCopy",
                changeWorkflowExecutionId: undefined,
                changeAssetIdFrom: "a0",
                changeAssetFilePathFrom: "/src/BoomBox.glb",
            }),
        ]);

        await screen.findByText("Upload");
        expect(screen.getAllByText("View execution")).toHaveLength(1);
    });

    it("hides the link when the caller may not read execution details", async () => {
        mockCan.mockReturnValue(false);
        renderTable([version()]);

        await screen.findByText("Workflow Execution");
        expect(screen.queryByText("View execution")).not.toBeInTheDocument();
        expect(mockCan).toHaveBeenCalledWith("GET", "/workflows/executions/{executionId}/details");
    });

    it("navigates without a host callback in container mode", async () => {
        renderTable([version()], undefined);
        await userEvent.click(await screen.findByText("View execution"));
        await waitFor(() => expect(screen.getByTestId("execution-page")).toBeInTheDocument());
    });
});

describe("FileVersionsTable — sorting", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("offers no sort control, since the history is listed newest first", async () => {
        renderTable([version(), version({ versionId: "v-old", isLatest: false, size: 10 })]);
        await screen.findAllByText("View execution");
        const table = createWrapper(document.body).findTable();
        expect(table).not.toBeNull();
        const headers = table!.findColumnHeaders();
        expect(headers.length).toBeGreaterThan(0);
        headers.forEach((_header, index) => {
            expect(table!.findColumnSortingArea(index + 1)).toBeNull();
        });
        expect(document.querySelector("th[aria-sort]")).toBeNull();
    });
});

describe("FileVersionsTable — a version the upgrade relocated (#1888 in-dev D23)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("shows the original source with the relocation, and a relocation row as the relocation", async () => {
        renderTable([
            version({
                changeSource: "direct",
                changeUserId: undefined,
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
                relocatedBy: "fileRelocate",
            }),
            version({
                versionId: "v-older",
                isLatest: false,
                changeSource: "fileRelocate",
                changeUserId: "SYSTEM_USER",
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
                changeAssetFileVersionFrom: "src-1",
                relocatedBy: "fileRelocate",
            }),
        ]);

        expect(await screen.findByText("Direct S3 · relocated (upgrade)")).toBeInTheDocument();
        expect(screen.getByText("File Relocate (upgrade)")).toBeInTheDocument();
    });
});

describe("FileVersionsTable — versions written or deleted straight in Amazon S3 (#2151)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockCan.mockReturnValue(true);
    });

    it("labels a direct write and a direct delete marker as Direct S3", async () => {
        renderTable([
            version({
                versionId: "dm-1",
                isArchived: true,
                size: 0,
                etag: null,
                changeSource: "direct",
                changeUserId: undefined,
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
            }),
            version({
                versionId: "v-direct",
                isLatest: false,
                changeSource: "direct",
                changeUserId: undefined,
                changeWorkflowId: undefined,
                changeWorkflowExecutionId: undefined,
            }),
        ]);

        expect(await screen.findAllByText("Direct S3")).toHaveLength(2);
        expect(screen.queryByText("Unknown")).toBeNull();
    });
});
