/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import ExecutionDetailPage, { outputFileTypeLabel } from "./ExecutionDetailPage";
import type { ExecutionDetail } from "../types";

// Mock Monaco editor
jest.mock("@monaco-editor/react", () => ({
    __esModule: true,
    default: () => null,
}));

// Mock the query hooks
jest.mock("../api/queries", () => ({
    useExecutionDetails: jest.fn(),
    useExecutionDetailMetadata: jest.fn(),
    useExecutionDetailFiles: jest.fn(),
    useExecutionResults: jest.fn(),
    // The asset's stored location the input file paths are read against (#2139). Unknown by default:
    // the File column then shows the stored key.
    useAssetLocationKey: jest.fn(() => ({ data: undefined })),
}));

/**
 * The paged-metadata hook's shape for a collection that was NOT escalated (the details response
 * carried it whole), which is what every test that is not about escalation expects.
 */
const IDLE_PAGED_METADATA = {
    data: undefined,
    isLoading: false,
    isError: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: jest.fn(),
};

// Mock the API service for logs
jest.mock("../api/executions", () => ({
    getExecutionLogs: jest.fn(),
}));

// Mock the permissions hook
jest.mock("../permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));

describe("ExecutionDetailPage", () => {
    let queryClient: QueryClient;

    beforeEach(() => {
        queryClient = new QueryClient({
            defaultOptions: {
                queries: { retry: false },
            },
        });
        jest.clearAllMocks();
        // Default: no collection escalated. Tests about escalation override this.
        const {
            useExecutionDetailMetadata,
            useExecutionDetailFiles,
            useExecutionResults,
        } = require("../api/queries");
        useExecutionDetailMetadata.mockReturnValue(IDLE_PAGED_METADATA);
        useExecutionDetailFiles.mockReturnValue(IDLE_PAGED_METADATA);
        useExecutionResults.mockReturnValue({
            data: undefined,
            pageContents: [],
            isLoading: false,
            isError: false,
            error: null,
        });
    });

    it("shows the recorded per-step settings and flags what the template overrode", async () => {
        // The point of the Settings tab: a finished run must explain which settings were ENFORCED, even
        // after the template or pipeline has since been edited or archived. effectiveSystemConfig is the
        // recorded merge; templateOverrides says which keys the template changed.
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-set",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                workflowSystemConfig: { inputFileArity: "one", concurrencyRestriction: "perAsset" },
                // `name` is the key the backend emits for a pipeline entry
                // (executionService._scrub_pipeline_detail); there is no pipelineName.
                pipelines: [
                    {
                        pipelineId: "p1",
                        name: "Cosmos 3 Nano",
                        executionStatus: "SUCCEEDED",
                        templateId: "cosmos3-nano-text2video",
                        effectiveSystemConfig: { inputFileArity: "one", requireTemplate: true },
                        templateOverrides: { inputFileArity: "one" },
                    },
                ],
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-set" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        await userEvent.click(await screen.findByRole("tab", { name: /Settings/i }));

        // Workflow level is labelled CURRENT, because it is read live rather than snapshotted.
        expect(screen.getByText(/Workflow settings \(current\)/i)).toBeInTheDocument();
        expect(screen.getByText(/can differ if/i)).toBeInTheDocument();

        // Per-step card names the step and its template. Reading the wrong name key leaves the
        // fallback to win, labelling the snapshot with an id while the Pipelines tab shows a name.
        expect(screen.getByText(/Step 1: Cosmos 3 Nano/)).toBeInTheDocument();
        expect(screen.queryByText("Step 1: p1")).not.toBeInTheDocument();
        expect(screen.getByText("cosmos3-nano-text2video")).toBeInTheDocument();

        // Settings are rendered with readable labels, not raw camelCase keys.
        expect(screen.getAllByText(/Input file count:/).length).toBeGreaterThan(0);
        // And the key the template changed is flagged. (Only the step grid receives overrides, but the
        // badge renders once per overridden key, so assert on the count rather than a single match.)
        expect(screen.getAllByText("overridden").length).toBeGreaterThan(0);
    });

    it("says so when a step recorded no settings, rather than implying empty settings", async () => {
        // Executions from before settings capture existed have no effectiveSystemConfig. Showing an empty
        // grid would read as "no restrictions", which is a materially different claim.
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-old",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                pipelines: [{ pipelineId: "p1", executionStatus: "SUCCEEDED" }],
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-old" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        await userEvent.click(await screen.findByRole("tab", { name: /Settings/i }));
        expect(screen.getByText(/No settings recorded for this step/i)).toBeInTheDocument();
        expect(screen.queryByText("overridden")).not.toBeInTheDocument();
    });

    it("exposes the tab strip with tablist/tab semantics and marks the active tab", async () => {
        // Styled after Cloudscape's Tabs (a bordered strip with the selected tab lifted onto the
        // container surface). The ARIA roles are what make it a tab strip rather than loose buttons,
        // so they are asserted here alongside the selected state.
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-tabs",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                pipelines: [{ pipelineId: "p1", executionStatus: "SUCCEEDED" }],
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-tabs" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        await waitFor(() => expect(screen.getByRole("tablist")).toBeInTheDocument());
        expect(screen.getByRole("tab", { name: /Inputs/i })).toHaveAttribute(
            "aria-selected",
            "true"
        );
        const pipelines = screen.getByRole("tab", { name: /Pipelines/i });
        expect(pipelines).toHaveAttribute("aria-selected", "false");
        await userEvent.click(pipelines);
        expect(screen.getByRole("tab", { name: /Pipelines/i })).toHaveAttribute(
            "aria-selected",
            "true"
        );
    });

    it("renders execution detail with pipeline config body and template snapshot", async () => {
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        const mockDetail: ExecutionDetail = {
            workflowExecutionId: "e1",
            workflowId: "wf-1",
            workflowDatabaseId: "db-1",
            executionStatus: "SUCCEEDED",
            triggeredByUserId: "user-1",
            triggerType: "manual",
            executionStartDate: "2026-07-18T10:00:00Z",
            executionStopDate: "2026-07-18T10:30:00Z",
            pipelines: [
                {
                    pipelineId: "pipe-1",
                    name: "Test Pipeline",
                    executionStatus: "SUCCEEDED",
                    executionStartDate: "2026-07-18T10:05:00Z",
                    executionStopDate: "2026-07-18T10:25:00Z",
                    renderedConfig: '{"key": "value"}',
                    configFormat: "json",
                    templateId: "template-1",
                    templateTags: { tag1: "value1" },
                    customTemplateOverrideUsed: false,
                },
            ],
            inputFiles: [
                {
                    databaseId: "db-1",
                    assetId: "asset-1",
                    inputAssetFileKey: "file.txt",
                    versionId: "v1",
                },
            ],
            outputs: {
                files: [{ relativeFilePath: "output.txt", size: 1024 }],
                metadata: [],
                results: [],
            },
        };

        useExecutionDetails.mockReturnValue({
            data: mockDetail,
            isLoading: false,
            error: null,
        });

        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: jest.fn(() => true),
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Check header elements
        expect(screen.getByText("Succeeded")).toBeInTheDocument();
        // The execution id appears in both the breadcrumb and the header field.
        expect(screen.getAllByText(/e1/).length).toBeGreaterThan(0);

        // Navigate to Pipelines tab
        // The tab strip is role="tablist"/role="tab" (Cloudscape-style), not plain buttons.
        const pipelinesTab = screen.getByRole("tab", { name: /Pipelines/i });
        await userEvent.click(pipelinesTab);

        // Check pipeline section renders
        await waitFor(() => {
            expect(screen.getByText("Test Pipeline")).toBeInTheDocument();
        });

        // Check template snapshot is visible
        expect(screen.getByText(/template-1/)).toBeInTheDocument();

        // Config should show as <pre> by default, not Monaco
        const configPre = screen.getByText('{"key": "value"}');
        expect(configPre.tagName).toBe("PRE");

        // Check for "View in editor" button
        expect(screen.getByText("View in editor")).toBeInTheDocument();
    });

    it("expands Monaco editor when 'View in editor' is clicked", async () => {
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        const mockDetail: ExecutionDetail = {
            workflowExecutionId: "e1",
            workflowId: "wf-1",
            workflowDatabaseId: "db-1",
            executionStatus: "SUCCEEDED",
            triggeredByUserId: "user-1",
            triggerType: "manual",
            executionStartDate: "2026-07-18T10:00:00Z",
            executionStopDate: "2026-07-18T10:30:00Z",
            pipelines: [
                {
                    pipelineId: "pipe-1",
                    name: "Test Pipeline",
                    executionStatus: "SUCCEEDED",
                    executionStartDate: "2026-07-18T10:05:00Z",
                    executionStopDate: "2026-07-18T10:25:00Z",
                    renderedConfig: '{"key": "value"}',
                    configFormat: "json",
                    templateId: "template-1",
                    templateTags: { tag1: "value1" },
                    customTemplateOverrideUsed: false,
                },
            ],
            inputFiles: [],
            outputs: {},
        };

        useExecutionDetails.mockReturnValue({
            data: mockDetail,
            isLoading: false,
            error: null,
        });

        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: jest.fn(() => true),
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Navigate to Pipelines tab
        // The tab strip is role="tablist"/role="tab" (Cloudscape-style), not plain buttons.
        const pipelinesTab = screen.getByRole("tab", { name: /Pipelines/i });
        await userEvent.click(pipelinesTab);

        await waitFor(() => {
            expect(screen.getByText("Test Pipeline")).toBeInTheDocument();
        });

        // Click "View in editor"
        const viewButton = screen.getByText("View in editor");
        await userEvent.click(viewButton);

        // Button should disappear after click
        await waitFor(() => {
            expect(screen.queryByText("View in editor")).not.toBeInTheDocument();
        });
    });

    it("keeps the Logs tab reachable but explains it when permission is denied", async () => {
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        const mockDetail: ExecutionDetail = {
            workflowExecutionId: "e1",
            workflowId: "wf-1",
            workflowDatabaseId: "db-1",
            executionStatus: "SUCCEEDED",
            triggeredByUserId: "user-1",
            triggerType: "manual",
            executionStartDate: "2026-07-18T10:00:00Z",
            executionStopDate: "2026-07-18T10:30:00Z",
            pipelines: [],
            inputFiles: [],
            outputs: {},
        };

        useExecutionDetails.mockReturnValue({
            data: mockDetail,
            isLoading: false,
            error: null,
        });

        // Deny logs permission
        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: jest.fn((method, path) => {
                if (path === "/workflows/executions/{executionId}/logs") {
                    return false;
                }
                return true;
            }),
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // The tab is offered so the logs are discoverable; selecting it explains the denial
        // instead of presenting an empty viewer.
        const logsTab = screen.getByRole("tab", { name: "Logs" });
        expect(logsTab).toBeInTheDocument();
        await userEvent.click(logsTab);
        expect(
            screen.getByText("You do not have permission to view execution logs.")
        ).toBeInTheDocument();
    });

    it("shows Logs section when permission is granted", () => {
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");

        const mockDetail: ExecutionDetail = {
            workflowExecutionId: "e1",
            workflowId: "wf-1",
            workflowDatabaseId: "db-1",
            executionStatus: "SUCCEEDED",
            triggeredByUserId: "user-1",
            triggerType: "manual",
            executionStartDate: "2026-07-18T10:00:00Z",
            executionStopDate: "2026-07-18T10:30:00Z",
            pipelines: [],
            inputFiles: [],
            outputs: {},
        };

        useExecutionDetails.mockReturnValue({
            data: mockDetail,
            isLoading: false,
            error: null,
        });

        // Allow logs permission
        useAllowedRoutes.mockReturnValue({
            loading: false,
            can: jest.fn(() => true),
        });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e1" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        // Logs section should be present
        expect(screen.getByText("Logs")).toBeInTheDocument();
    });

    /** Render the detail page with a supplied detail payload and permissive permissions. */
    const renderDetail = (data: Partial<ExecutionDetail>) => {
        const { useExecutionDetails } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-t",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                ...data,
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-t" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    it("shows the output ingestion progress of a run copying its large outputs", async () => {
        renderDetail({
            executionStatus: "RUNNING",
            executionPhase: "INGESTING_OUTPUTS",
            outputIngestion: {
                filesTotal: 2,
                filesDone: 1,
                bytesTotal: 4096,
                bytesDone: 1024,
                files: [
                    {
                        relativeKey: "/scan.e57",
                        status: "RUNNING",
                        bytesTotal: 3072,
                        partsTotal: 4,
                        partsDone: 1,
                    },
                ],
                filesTruncated: false,
            },
        });
        expect(await screen.findByText("Ingesting outputs (1 of 2)")).toBeInTheDocument();
        expect(screen.getByRole("table", { name: "Output files being copied" })).toHaveTextContent(
            "/scan.e57"
        );
    });

    it("shows no ingestion progress for a run without the phase", async () => {
        renderDetail({ executionStatus: "SUCCEEDED" });
        expect(await screen.findByRole("tab", { name: /Outputs/i })).toBeInTheDocument();
        expect(screen.queryByTestId("output-ingestion-progress")).not.toBeInTheDocument();
    });

    it("marks an output file the copy engine landed, and only that one", async () => {
        renderDetail({
            outputs: {
                files: [
                    { relativeFilePath: "/big.e57", ingestionStatus: "SUCCEEDED" },
                    { relativeFilePath: "/small.glb" },
                ],
            } as any,
        });
        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        const table = screen.getByRole("table", { name: "Output files" });
        expect(within(table).getAllByText("Ingested by copy engine")).toHaveLength(1);
        expect(within(table).getByText("/big.e57").closest("td")).toHaveTextContent(
            "Ingested by copy engine"
        );
        expect(within(table).getByText("/small.glb").closest("td")).not.toHaveTextContent(
            "Ingested"
        );
    });

    it("labels each output file's type and keeps the server's order", async () => {
        renderDetail({
            outputs: {
                files: [
                    {
                        relativeFilePath: ".vams-catalog/schema.json",
                        fileType: "directWrite",
                        assetFileVersionId: "v-direct",
                    },
                    {
                        relativeFilePath: "catalog/parts/p-0.parquet",
                        fileType: "directWriteCopy",
                        assetFileVersionId: "v-copy",
                    },
                    { relativeFilePath: "a.glb", fileType: "file", assetFileVersionId: "v-file" },
                ],
            } as any,
        });
        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        const table = screen.getByRole("table", { name: "Output files" });
        const bodyRows = within(table).getAllByRole("row").slice(1);
        expect(bodyRows.map((row) => within(row).getAllByRole("cell")[1].textContent)).toEqual([
            "Written directly",
            "Copied unchanged",
            "file",
        ]);
        expect(within(bodyRows[0]).getByText("v-direct")).toBeInTheDocument();
    });

    it("outputFileTypeLabel names the direct-write types and shows any other as stored", () => {
        expect(outputFileTypeLabel("directWrite")).toBe("Written directly");
        expect(outputFileTypeLabel("directWriteCopy")).toBe("Copied unchanged");
        expect(outputFileTypeLabel("preview")).toBe("preview");
        expect(outputFileTypeLabel("somethingNew")).toBe("somethingNew");
        expect(outputFileTypeLabel(undefined)).toBe("—");
    });

    it("marks a truncated input section where it is rendered, not only in the banner", async () => {
        // A user scrolled to the table must be able to tell the list is a subset; the page-level banner
        // is off-screen by then. Files now escalate to the paged route, so with the paged read still
        // idle the section stays marked Partial until the walk completes.
        renderDetail({
            inputFiles: [{ databaseId: "db-1", assetId: "a1", inputAssetFileKey: "/f.glb" }],
            inputMetadata: [{ assetId: "a1", filePath: "/f.glb", metadata: { k: "v" } }],
            truncatedCollections: ["inputFiles"],
        });

        // Exactly one section carries the marker — the truncated one.
        expect(await screen.findAllByText("Partial")).toHaveLength(1);
    });

    it("marks each metadata collection independently", async () => {
        renderDetail({
            inputMetadata: [{ assetId: "a1", filePath: "/f.glb", metadata: { k: "v" } }],
            inputDatabaseMetadata: [{ databaseId: "src-db", filePath: "/", metadata: { p: "x" } }],
            truncatedCollections: ["inputDatabaseMetadata"],
        });

        // The asset collection is complete, so only the database collection is marked.
        expect(await screen.findByText(/Input Database Metadata \(1\)/)).toBeInTheDocument();
        expect(screen.getAllByText("Partial")).toHaveLength(1);
        expect(
            screen.queryByText(/produced more asset and file metadata than this view returns/i)
        ).not.toBeInTheDocument();
    });

    it("marks no section and shows no banner when nothing was truncated", async () => {
        renderDetail({
            inputFiles: [{ databaseId: "db-1", assetId: "a1", inputAssetFileKey: "/f.glb" }],
            inputMetadata: [{ assetId: "a1", filePath: "/f.glb", metadata: { k: "v" } }],
            truncatedCollections: [],
        });

        expect(await screen.findByText(/Input Files \(1\)/)).toBeInTheDocument();
        expect(screen.queryByText("Partial")).not.toBeInTheDocument();
        expect(screen.queryByText(/these sections are a subset/i)).not.toBeInTheDocument();
    });

    it("tells a multi-pipeline run's repeated database rows apart by pipeline", async () => {
        // Database metadata belongs to every pipeline of a run, so a 3-step workflow records the same
        // row three times, differing only by the pipeline that read it. Without the Pipeline column the
        // three are indistinguishable and read as one row triplicated by mistake.
        renderDetail({
            inputDatabaseMetadata: [
                {
                    pipelineId: "p1",
                    databaseId: "src-db",
                    filePath: "/",
                    metadata: { region: "us" },
                },
                {
                    pipelineId: "p2",
                    databaseId: "src-db",
                    filePath: "/",
                    metadata: { region: "us" },
                },
                {
                    pipelineId: "p3",
                    databaseId: "src-db",
                    filePath: "/",
                    metadata: { region: "us" },
                },
            ],
        });

        expect(await screen.findByText(/Input Database Metadata \(3\)/)).toBeInTheDocument();
        expect(screen.getAllByRole("columnheader", { name: /Pipeline/i }).length).toBeGreaterThan(
            0
        );
        // One row per pipeline, each naming its own reader.
        expect(screen.getByText("p1")).toBeInTheDocument();
        expect(screen.getByText("p2")).toBeInTheDocument();
        expect(screen.getByText("p3")).toBeInTheDocument();
        expect(screen.getAllByText("src-db")).toHaveLength(3);
    });

    it("attributes a per-file metadata row to the pipeline that received the file", async () => {
        // A per-file row belongs only to the pipeline that received that file (each gets the subset
        // passing its own inputFileFilters), so the asset collection's rows differ by pipeline too.
        renderDetail({
            inputMetadata: [
                {
                    pipelineId: "p1",
                    assetId: "a1",
                    filePath: "/scan.laz",
                    metadata: { crs: "4326" },
                },
                {
                    pipelineId: "p2",
                    assetId: "a1",
                    filePath: "/photo.jpg",
                    metadata: { crs: "3857" },
                },
            ],
        });

        expect(await screen.findByText(/Input Asset and File Metadata \(2\)/)).toBeInTheDocument();
        expect(screen.getByText("/scan.laz")).toBeInTheDocument();
        expect(screen.getByText("/photo.jpg")).toBeInTheDocument();
        expect(screen.getByText("p1")).toBeInTheDocument();
        expect(screen.getByText("p2")).toBeInTheDocument();
    });

    it("renders a single-pipeline run's metadata unchanged", async () => {
        renderDetail({
            inputMetadata: [
                { pipelineId: "p1", assetId: "a1", filePath: "/f.glb", metadata: { k: "v" } },
            ],
            inputDatabaseMetadata: [
                { pipelineId: "p1", databaseId: "src-db", filePath: "/", metadata: { p: "x" } },
            ],
        });

        expect(await screen.findByText(/Input Asset and File Metadata \(1\)/)).toBeInTheDocument();
        expect(screen.getByText(/Input Database Metadata \(1\)/)).toBeInTheDocument();
        // The one pipeline appears in both tables; no row is duplicated.
        expect(screen.getAllByText("p1")).toHaveLength(2);
        expect(screen.getByText("/f.glb")).toBeInTheDocument();
        expect(screen.getByText("src-db")).toBeInTheDocument();
    });

    it("shows database metadata above asset and file metadata", async () => {
        // Widest entity first, matching the order the pipeline and workflow forms present the metadata
        // toggles in. The asset/file heading names both entities it covers, so neither block reads as
        // "the metadata" now that a second collection sits beside it.
        renderDetail({
            inputMetadata: [{ pipelineId: "p1", assetId: "a1", filePath: "/f.glb", metadata: {} }],
            inputDatabaseMetadata: [
                { pipelineId: "p1", databaseId: "src-db", filePath: "/", metadata: {} },
            ],
        });
        const database = await screen.findByText(/Input Database Metadata/);
        const assetAndFile = screen.getByText(/Input Asset and File Metadata/);
        const nodes = Array.from(document.body.querySelectorAll("*"));
        expect(nodes.indexOf(database)).toBeLessThan(nodes.indexOf(assetAndFile));
    });

    it("keeps a file whose row carries ONLY attributes visible", async () => {
        // fileMetadata and fileAttributes are gated independently, so this row shape is reachable:
        // attributes captured, no metadata. Reading only `metadata` dropped the row entirely — the
        // API reported the attributes and the table showed nothing, with no truncation flag to explain
        // it, which is worse than omitting a column.
        renderDetail({
            inputMetadata: [
                {
                    pipelineId: "p1",
                    assetId: "a1",
                    filePath: "/clips/in.mp4",
                    metadata: {},
                    attributes: { fps: "30" },
                },
            ],
        });

        expect(await screen.findByText(/Input Asset and File Metadata \(1\)/)).toBeInTheDocument();
        expect(screen.getByText("fps")).toBeInTheDocument();
        expect(screen.getByText("30")).toBeInTheDocument();
        // Labeled as an attribute, so it is not mistaken for metadata.
        expect(screen.getByText("Attribute")).toBeInTheDocument();
    });

    it("shows metadata and attributes as separate labeled rows for one file", async () => {
        renderDetail({
            inputMetadata: [
                {
                    pipelineId: "p1",
                    assetId: "a1",
                    filePath: "/clips/in.mp4",
                    metadata: { PROMPT: "make it snow" },
                    attributes: { fps: "30" },
                },
            ],
        });

        expect(await screen.findByText(/Input Asset and File Metadata \(2\)/)).toBeInTheDocument();
        expect(screen.getByText("PROMPT")).toBeInTheDocument();
        expect(screen.getByText("fps")).toBeInTheDocument();
        expect(screen.getByText("Metadata")).toBeInTheDocument();
        expect(screen.getByText("Attribute")).toBeInTheDocument();
    });

    it("marks a file record a whole-asset expansion added, and only that one", async () => {
        // The server reports `expanded` on a file record the assetFileMetadata expansion added: the
        // step was handed it as context, not as an input file, so the table must not present it
        // like one. A row without the flag (a run recorded before it existed) is not marked.
        renderDetail({
            inputMetadata: [
                {
                    pipelineId: "p1",
                    assetId: "a1",
                    filePath: "/",
                    metadata: { title: "A1" },
                    expanded: false,
                },
                {
                    pipelineId: "p1",
                    assetId: "a1",
                    filePath: "/parts/m.glb",
                    metadata: { material: "steel" },
                    expanded: true,
                },
                { pipelineId: "p1", assetId: "a1", filePath: "/x.glb", metadata: { k: "v" } },
            ],
        });

        expect(await screen.findByText(/Input Asset and File Metadata \(3\)/)).toBeInTheDocument();
        const badges = screen.getAllByText("Expanded");
        expect(badges).toHaveLength(1);
        const row = badges[0].closest("tr") as HTMLElement;
        expect(within(row).getByText("/parts/m.glb")).toBeInTheDocument();
        expect(within(row).getByText("material")).toBeInTheDocument();
        expect(badges[0]).toHaveAttribute(
            "title",
            expect.stringContaining("not one of its input files")
        );
        // The title tooltip shows only on mouse hover, so the badge is also described by a visually
        // hidden sentence in its row that a screen reader reads.
        expect(badges[0]).toHaveAccessibleDescription(
            expect.stringContaining("not one of its input files")
        );
        const explanation = document.getElementById(
            badges[0].getAttribute("aria-describedby") as string
        );
        expect(explanation).toHaveClass("sr-only");
        expect(row).toContainElement(explanation);
        expect(explanation).toHaveTextContent(/not one of its input files/);
    });

    it("renders a metadata row carrying no pipelineId without failing", async () => {
        // An execution recorded before per-pipeline attribution has no pipelineId on its rows; the cell
        // falls back to the same dash the output tables use rather than rendering blank or throwing.
        renderDetail({
            inputMetadata: [{ assetId: "a1", filePath: "/f.glb", metadata: { k: "v" } }],
            inputDatabaseMetadata: [{ databaseId: "src-db", filePath: "/", metadata: { p: "x" } }],
        });

        expect(await screen.findByText(/Input Asset and File Metadata \(1\)/)).toBeInTheDocument();
        expect(screen.getByText(/Input Database Metadata \(1\)/)).toBeInTheDocument();
        expect(screen.getAllByText("—")).toHaveLength(2);
    });

    it("attributes each output metadata row to the pipeline that wrote it", async () => {
        // Output metadata is recorded per pipeline execution, so a two-step workflow writing the same
        // key onto the same file produces two rows identical but for the producing pipeline. Without a
        // Pipeline column an operator diagnosing a wrong value sees a duplicated row and cannot say
        // which step wrote it, even though the response carries the answer.
        renderDetail({
            outputs: {
                metadata: [
                    {
                        targetFilePath: "/out.glb",
                        metadataKey: "previewGenerated",
                        metadataValue: "true",
                        pipelineId: "p1",
                    },
                    {
                        targetFilePath: "/out.glb",
                        metadataKey: "previewGenerated",
                        metadataValue: "true",
                        pipelineId: "p2",
                    },
                ],
            } as any,
        });

        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        expect(screen.getByText(/Output Metadata \(2\)/)).toBeInTheDocument();
        // The Pipeline column exists and tells the two otherwise identical rows apart.
        expect(screen.getByRole("columnheader", { name: /Pipeline/i })).toBeInTheDocument();
        expect(screen.getByText("p1")).toBeInTheDocument();
        expect(screen.getByText("p2")).toBeInTheDocument();
    });

    it("tells a file metadata row and a file attribute row with the same key apart", async () => {
        renderDetail({
            outputs: {
                metadata: [
                    {
                        targetFilePath: "/out.glb",
                        metadataKey: "units",
                        metadataValue: "mm",
                        metadataType: "metadata",
                        pipelineId: "p1",
                    },
                    {
                        targetFilePath: "/out.glb",
                        metadataKey: "units",
                        metadataValue: "m",
                        metadataType: "attribute",
                        pipelineId: "p1",
                    },
                ],
            } as any,
        });

        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        expect(screen.getByText(/Output Metadata \(2\)/)).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /^Type$/i })).toBeInTheDocument();
        expect(screen.getByRole("cell", { name: "metadata" })).toBeInTheDocument();
        expect(screen.getByRole("cell", { name: "attribute" })).toBeInTheDocument();
    });

    it("renders an output metadata row carrying no pipelineId as a dash", async () => {
        // A run recorded before per-pipeline attribution has no pipelineId; the cell falls back to the
        // same dash the sibling output-files table uses rather than rendering blank.
        renderDetail({
            outputs: {
                metadata: [{ targetFilePath: "/out.glb", metadataKey: "k", metadataValue: "v" }],
            } as any,
        });

        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        expect(screen.getByText(/Output Metadata \(1\)/)).toBeInTheDocument();
        expect(screen.getAllByText("—").length).toBeGreaterThan(0);
    });

    it("offers the config body's S3 location when the inline copy is truncated", async () => {
        renderDetail({
            pipelines: [
                {
                    pipelineId: "p1",
                    executionStatus: "SUCCEEDED",
                    renderedConfig: "{trimmed",
                    renderedConfigTruncated: true,
                    renderedConfigLocation: {
                        bucket: "run-bkt",
                        key: "executions/e-t/input/1/config.json",
                        bucketId: "registration-1",
                        relativeKey: "executions/e-t/input/1/config.json",
                    },
                },
            ],
        });

        await userEvent.click(await screen.findByRole("tab", { name: /Pipelines/i }));
        expect(screen.getByText("Truncated")).toBeInTheDocument();
        // The S3 path is what an operator reads the object with; the registration id is not shown.
        expect(
            screen.getByText("s3://run-bkt/executions/e-t/input/1/config.json")
        ).toBeInTheDocument();
        expect(screen.queryByText(/registration-1/)).not.toBeInTheDocument();
    });

    it("shows no config location when the inline body is complete", async () => {
        renderDetail({
            pipelines: [
                {
                    pipelineId: "p1",
                    executionStatus: "SUCCEEDED",
                    renderedConfig: '{"k": 1}',
                    renderedConfigTruncated: false,
                },
            ],
        });

        await userEvent.click(await screen.findByRole("tab", { name: /Pipelines/i }));
        expect(screen.getByText("Executed Configuration")).toBeInTheDocument();
        expect(screen.queryByText("Truncated")).not.toBeInTheDocument();
        expect(screen.queryByText(/Complete body in Amazon S3/i)).not.toBeInTheDocument();
    });

    // ------------------------------------------------------------------------
    // Escalation to the paged metadata route + visual paging
    // ------------------------------------------------------------------------

    /** A paged-metadata hook result carrying `pages`. */
    const pagedResult = (pages: any[][], over: Record<string, any> = {}) => ({
        data: { pages: pages.map((Items) => ({ Items, collection: "input" })) },
        isLoading: false,
        isError: false,
        error: null,
        hasNextPage: false,
        isFetchingNextPage: false,
        fetchNextPage: jest.fn(),
        ...over,
    });

    /** Render with the paged hook answering per collection, and an optional permission predicate. */
    const renderEscalated = (
        data: Partial<ExecutionDetail>,
        byCollection: Record<string, any>,
        canRoute: (method: string, path: string) => boolean = () => true,
        byFileCollection: Record<string, any> = {},
        resultsPaged: any = undefined
    ) => {
        const {
            useExecutionDetails,
            useExecutionDetailMetadata,
            useExecutionDetailFiles,
            useExecutionResults,
        } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-p",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                ...data,
            },
            isLoading: false,
            error: null,
        });
        useExecutionDetailMetadata.mockImplementation(
            (_executionId: string, collection: string) =>
                byCollection[collection] || IDLE_PAGED_METADATA
        );
        useExecutionDetailFiles.mockImplementation(
            (_executionId: string, collection: string) =>
                byFileCollection[collection] || IDLE_PAGED_METADATA
        );
        useExecutionResults.mockReturnValue(
            resultsPaged || {
                data: undefined,
                pageContents: [],
                isLoading: false,
                isError: false,
                error: null,
            }
        );
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(canRoute) });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-p" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    it("re-reads truncated results through the paged route and loads the next page on request", async () => {
        const fetchNextPage = jest.fn();
        renderEscalated(
            {
                outputs: { results: [{ resultsContent: "inline subset" }] },
                truncatedCollections: ["outputs.results"],
            } as any,
            {},
            () => true,
            {},
            {
                data: {
                    resultContent: "page one text",
                    resultContentTruncated: false,
                    resultRowCount: 1,
                    resultContentBytes: 13,
                },
                pageContents: ["page one text"],
                readFullText: jest.fn(),
                isLoading: false,
                isError: false,
                error: null,
                hasNextPage: true,
                isFetchingNextPage: false,
                fetchNextPage,
            }
        );
        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        expect(await screen.findByText("page one text")).toBeInTheDocument();
        expect(screen.queryByText("inline subset")).not.toBeInTheDocument();
        fireEvent.click(screen.getByTestId("results-section-load-more"));
        expect(fetchNextPage).toHaveBeenCalledTimes(1);
        // The full result can be saved without painting it.
        expect(screen.getByTestId("results-section-download")).toHaveTextContent("Download");
    });

    /** Metadata rows in the paged route's shape, one map entry each. */
    const pagedMetadataRows = (count: number, offset = 0) =>
        Array.from({ length: count }, (_, i) => ({
            databaseId: "db-1",
            assetId: `a${i + offset}`,
            filePath: `/f${i + offset}.glb`,
            scope: "asset",
            pipelineId: "p1",
            metadata: { k: `v${i + offset}` },
        }));

    it("re-reads a truncated metadata collection from the paged route instead of showing the subset", async () => {
        // The details response caps each collection, so its rows are the FIRST slice of a large run's
        // metadata. When it says so, the section is read through the paged route, which walks every
        // step — the table then shows the collection rather than a slice of it.
        renderEscalated(
            {
                inputMetadata: [
                    { assetId: "inline-only", filePath: "/i.glb", metadata: { k: "v" } },
                ],
                truncatedCollections: ["inputMetadata"],
            },
            { input: pagedResult([pagedMetadataRows(3)]) }
        );

        expect(await screen.findByText(/Input Asset and File Metadata \(3\)/)).toBeInTheDocument();
        // The subset row the details response carried is replaced, not merged.
        expect(screen.queryByText("inline-only")).not.toBeInTheDocument();
        expect(screen.getByText("a0")).toBeInTheDocument();
        expect(screen.getByText("a2")).toBeInTheDocument();
    });

    it("drops the Partial marker once the paged walk reached its last page", async () => {
        // Requirement C: a fully retrieved collection is no longer partial and must not claim to be.
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            { input: pagedResult([pagedMetadataRows(2)], { hasNextPage: false }) }
        );

        expect(await screen.findByText(/Input Asset and File Metadata \(2\)/)).toBeInTheDocument();
        expect(screen.queryByText("Partial")).not.toBeInTheDocument();
    });

    it("keeps the Partial marker while the paged read still has pages left", async () => {
        // The other half of Requirement C: a bounded read is still bounded, so the badge stays until the
        // walk finishes.
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            { input: pagedResult([pagedMetadataRows(2)], { hasNextPage: true }) }
        );

        expect(await screen.findByText(/Input Asset and File Metadata \(2\)/)).toBeInTheDocument();
        expect(screen.getAllByText("Partial")).toHaveLength(1);
    });

    it("fetches the next server page from the section's own Load more control", async () => {
        const fetchNextPage = jest.fn();
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            { input: pagedResult([pagedMetadataRows(2)], { hasNextPage: true, fetchNextPage }) }
        );

        await userEvent.click(await screen.findByRole("button", { name: /Load more rows/i }));
        expect(fetchNextPage).toHaveBeenCalled();
    });

    it("keeps the section's Load more focusable while the next page is read, and ignores a press", async () => {
        const fetchNextPage = jest.fn();
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            {
                input: pagedResult([pagedMetadataRows(2)], {
                    hasNextPage: true,
                    isFetchingNextPage: true,
                    fetchNextPage,
                }),
            }
        );
        const loadMore = await screen.findByRole("button", { name: "Loading…" });
        expect(loadMore).toHaveAttribute("aria-disabled", "true");
        expect(loadMore).not.toBeDisabled();
        await userEvent.click(loadMore);
        expect(fetchNextPage).not.toHaveBeenCalled();
    });

    it("keeps the result's Load more and Download focusable while they read", async () => {
        const fetchNextPage = jest.fn();
        renderEscalated(
            {
                outputs: { results: [{ resultsContent: "inline subset" }] },
                truncatedCollections: ["outputs.results"],
            } as any,
            {},
            () => true,
            {},
            {
                data: {
                    resultContent: "page one text",
                    resultContentTruncated: false,
                    resultRowCount: 1,
                    resultContentBytes: 13,
                },
                pageContents: ["page one text"],
                readFullText: jest.fn(),
                isLoading: false,
                isError: false,
                error: null,
                hasNextPage: true,
                isFetchingNextPage: true,
                fetchNextPage,
            }
        );
        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        const loadMore = await screen.findByTestId("results-section-load-more");
        expect(loadMore).toHaveAccessibleName("Loading…");
        expect(loadMore).toHaveAttribute("aria-disabled", "true");
        expect(loadMore).not.toBeDisabled();
        await userEvent.click(loadMore);
        expect(fetchNextPage).not.toHaveBeenCalled();
    });

    it("shows no Load more control once the collection is fully loaded", async () => {
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            { input: pagedResult([pagedMetadataRows(2)]) }
        );

        expect(await screen.findByText(/Input Asset and File Metadata \(2\)/)).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: /Load more rows/i })).not.toBeInTheDocument();
    });

    it("pages the loaded rows locally, one page at a time", async () => {
        // Requirement B: the loaded set is itself paged in the browser, so 60 retrieved rows are read a
        // page at a time rather than as one 60-row wall.
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            { input: pagedResult([pagedMetadataRows(30), pagedMetadataRows(30, 30)]) }
        );

        expect(await screen.findByText(/Input Asset and File Metadata \(60\)/)).toBeInTheDocument();
        // 60 rows at 25 per page.
        expect(screen.getByText(/Page 1 of 3/)).toBeInTheDocument();
        expect(screen.getByText("a0")).toBeInTheDocument();
        expect(screen.queryByText("a30")).not.toBeInTheDocument();

        await userEvent.click(screen.getAllByRole("button", { name: "Next" })[0]);
        expect(screen.getByText(/Page 2 of 3/)).toBeInTheDocument();
        expect(screen.getByText("a30")).toBeInTheDocument();
    });

    it("accumulates both server pages into one table rather than replacing the first", async () => {
        renderEscalated(
            { inputMetadata: [], truncatedCollections: ["inputMetadata"] },
            { input: pagedResult([pagedMetadataRows(2), pagedMetadataRows(2, 2)]) }
        );

        expect(await screen.findByText(/Input Asset and File Metadata \(4\)/)).toBeInTheDocument();
        expect(screen.getByText("a0")).toBeInTheDocument();
        expect(screen.getByText("a3")).toBeInTheDocument();
    });

    it("escalates only the collection the server flagged", async () => {
        const { useExecutionDetailMetadata } = require("../api/queries");
        renderEscalated(
            {
                inputMetadata: [],
                inputDatabaseMetadata: [
                    { databaseId: "src-db", filePath: "/", metadata: { p: "x" } },
                ],
                truncatedCollections: ["inputMetadata"],
            },
            { input: pagedResult([pagedMetadataRows(1)]) }
        );

        await screen.findByText(/Input Asset and File Metadata \(1\)/);
        // The flagged asset/file collection is enabled; the complete database collection is not, so it
        // costs no request.
        expect(useExecutionDetailMetadata).toHaveBeenCalledWith("e-p", "input", true);
        expect(useExecutionDetailMetadata).toHaveBeenCalledWith("e-p", "inputDatabase", false);
    });

    it("escalates the output metadata collection on the Outputs tab", async () => {
        const { useExecutionDetailMetadata } = require("../api/queries");
        renderEscalated(
            {
                outputs: { metadata: [{ targetFilePath: "/o.glb", metadataKey: "k" }] },
                truncatedCollections: ["outputs.metadata"],
            },
            {
                output: pagedResult([
                    [{ targetFilePath: "/paged.glb", metadataKey: "pk", metadataValue: "pv" }],
                ]),
            }
        );

        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        expect(useExecutionDetailMetadata).toHaveBeenCalledWith("e-p", "output", true);
        // Output rows are already one key/value each, so they need no reshaping.
        expect(screen.getByText("/paged.glb")).toBeInTheDocument();
        expect(screen.getByText("pv")).toBeInTheDocument();
    });

    it("does not claim a run has no outputs while its output metadata is being paged", async () => {
        // The details response caps a collection to zero rows when the file collections consumed the
        // budget. The empty-state card would then assert "no asset outputs" over a run that has them.
        renderEscalated(
            { outputs: { metadata: [] }, truncatedCollections: ["outputs.metadata"] },
            {
                output: pagedResult([
                    [{ targetFilePath: "/paged.glb", metadataKey: "pk", metadataValue: "pv" }],
                ]),
            }
        );

        await userEvent.click(await screen.findByRole("tab", { name: /Outputs/i }));
        expect(screen.queryByText(/No asset outputs were recorded/i)).not.toBeInTheDocument();
        expect(screen.getByText("/paged.glb")).toBeInTheDocument();
    });

    it("keeps the subset on screen and states the failure when the paged read fails", async () => {
        // A read path, so the failure is inline: an empty table would be indistinguishable from a run
        // that recorded no metadata.
        renderEscalated(
            {
                inputMetadata: [{ assetId: "inline", filePath: "/i.glb", metadata: { k: "v" } }],
                truncatedCollections: ["inputMetadata"],
            },
            {
                input: {
                    ...IDLE_PAGED_METADATA,
                    isError: true,
                    error: new Error("Forbidden"),
                },
            }
        );

        expect(await screen.findByRole("alert")).toHaveTextContent(/Forbidden/);
        expect(screen.getByText("inline")).toBeInTheDocument();
        // Still partial: the complete set was never retrieved.
        expect(screen.getAllByText("Partial")).toHaveLength(1);
    });

    it("explains a truncated section instead of escalating when the route is not permitted", async () => {
        // Tier-1 for the paged route is separate from details, so a deployment can allow one and not the
        // other. The section says the complete set is out of reach rather than issuing a 403.
        const { useExecutionDetailMetadata } = require("../api/queries");
        renderEscalated(
            {
                inputMetadata: [{ assetId: "inline", filePath: "/i.glb", metadata: { k: "v" } }],
                truncatedCollections: ["inputMetadata"],
            },
            {},
            (_method, path) => path !== "/workflows/executions/{executionId}/details/metadata"
        );

        expect(
            await screen.findByText(/do not have permission to page the complete set/i)
        ).toBeInTheDocument();
        expect(useExecutionDetailMetadata).toHaveBeenCalledWith("e-p", "input", false);
        expect(screen.getAllByText("Partial")).toHaveLength(1);
    });

    it("escalates a truncated file collection to the paged files route", async () => {
        // Files now HAVE a paged route (#858), so a truncated file collection is read in full page by
        // page — a "Load more rows" control appears while more pages remain, not a dead-end note.
        const fetchNextPage = jest.fn();
        renderEscalated(
            {
                inputFiles: [{ databaseId: "db-1", assetId: "a1", inputAssetFileKey: "/f.glb" }],
                truncatedCollections: ["inputFiles"],
            },
            {},
            () => true,
            {
                input: pagedResult(
                    [[{ databaseId: "db-1", assetId: "a1", inputAssetFileKey: "/paged.glb" }]],
                    { hasNextPage: true, fetchNextPage }
                ),
            }
        );

        expect(await screen.findByRole("button", { name: /Load more rows/i })).toBeInTheDocument();
        const { useExecutionDetailFiles } = require("../api/queries");
        expect(useExecutionDetailFiles).toHaveBeenCalledWith("e-p", "input", true);
    });

    it("does not call a metadata collection a subset in the banner once it is paged", async () => {
        // The banner names a flagged collection a subset only when it cannot be escalated. An escalated
        // one is read page by page and stated apart; here the files route is DENIED so inputFiles stays
        // a subset while inputMetadata (permitted) escalates.
        renderEscalated(
            {
                inputFiles: [{ databaseId: "db-1", assetId: "a1", inputAssetFileKey: "/f.glb" }],
                inputMetadata: [],
                truncatedCollections: ["inputFiles", "inputMetadata"],
            },
            { input: pagedResult([pagedMetadataRows(1)]) },
            // Deny the files route so inputFiles cannot escalate; permit metadata.
            (_method, path) => path !== "/workflows/executions/{executionId}/details/files"
        );

        const subset = await screen.findByText(/sections are a subset: inputFiles\./);
        expect(subset).toBeInTheDocument();
        expect(
            screen.getByText(/read separately, a page at a time: inputMetadata\./)
        ).toBeInTheDocument();
    });
});

/**
 * The tab strip declares role="tablist"/role="tab", which promises a named panel and arrow-key
 * navigation. Declaring the roles without them tells a screen-reader user the widget behaves in a way
 * it does not, on the screen someone reaches to diagnose a failed run.
 */
describe("ExecutionDetailPage tab strip", () => {
    let queryClient: QueryClient;

    const renderTabs = () => {
        const { useExecutionDetails, useExecutionDetailMetadata } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetailMetadata.mockReturnValue({
            data: undefined,
            isLoading: false,
            isError: false,
            error: null,
            hasNextPage: false,
            isFetchingNextPage: false,
            fetchNextPage: jest.fn(),
        });
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-tabs",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                inputFiles: [],
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-tabs" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    beforeEach(() => {
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        jest.clearAllMocks();
    });

    it("names the panel from the selected tab", () => {
        renderTabs();

        const panel = screen.getByRole("tabpanel");
        const inputsTab = screen.getByRole("tab", { name: "Inputs" });
        expect(inputsTab).toHaveAttribute("aria-controls", panel.getAttribute("id"));
        expect(panel).toHaveAttribute("aria-labelledby", inputsTab.getAttribute("id"));
        // Control: an id that is present but empty would satisfy the pair above vacuously.
        expect(panel.getAttribute("id")).toBeTruthy();
        expect(inputsTab.getAttribute("id")).toBeTruthy();
    });

    it("moves between tabs with the arrow keys and keeps one tab stop", async () => {
        renderTabs();

        const inputsTab = screen.getByRole("tab", { name: "Inputs" });
        const pipelinesTab = screen.getByRole("tab", { name: "Pipelines" });
        // Roving tab stop: only the selected tab is reachable with Tab.
        expect(inputsTab).toHaveAttribute("tabindex", "0");
        expect(pipelinesTab).toHaveAttribute("tabindex", "-1");

        inputsTab.focus();
        await userEvent.keyboard("{ArrowRight}");

        expect(screen.getByRole("tab", { name: "Pipelines" })).toHaveAttribute(
            "aria-selected",
            "true"
        );
        expect(screen.getByRole("tab", { name: "Inputs" })).toHaveAttribute(
            "aria-selected",
            "false"
        );
        expect(screen.getByRole("tabpanel")).toHaveAttribute(
            "aria-labelledby",
            screen.getByRole("tab", { name: "Pipelines" }).getAttribute("id")
        );
    });

    it("wraps from the last tab back to the first", async () => {
        renderTabs();

        screen.getByRole("tab", { name: "Inputs" }).focus();
        await userEvent.keyboard("{End}");
        expect(screen.getByRole("tab", { name: "Logs" })).toHaveAttribute("aria-selected", "true");

        await userEvent.keyboard("{ArrowRight}");
        expect(screen.getByRole("tab", { name: "Inputs" })).toHaveAttribute(
            "aria-selected",
            "true"
        );
    });

    it("names each table on the page, so they are distinguishable", async () => {
        const { useExecutionDetails, useExecutionDetailMetadata } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetailMetadata.mockReturnValue({
            data: undefined,
            isLoading: false,
            isError: false,
            error: null,
            hasNextPage: false,
            isFetchingNextPage: false,
            fetchNextPage: jest.fn(),
        });
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-named",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                inputFiles: [{ databaseId: "db-1", assetId: "a1", inputAssetFileKey: "/f.glb" }],
                inputMetadata: [{ assetId: "a1", metadata: { k: "v" } }],
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-named" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        expect(await screen.findByRole("table", { name: /input files/i })).toBeInTheDocument();
        // Control: an unnamed table would match neither of these, and the miss must be specific.
        expect(screen.queryByRole("table", { name: /output files/i })).not.toBeInTheDocument();
    });
});

/**
 * The Outputs tab's "Open in file manager" link. Output rows store the asset-relative path without a
 * leading slash, and the file manager's tree paths carry one.
 */
describe("ExecutionDetailPage output file links", () => {
    let queryClient: QueryClient;

    beforeEach(() => {
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        jest.clearAllMocks();
    });

    it("links an output file to the file manager with the leading-slash path", async () => {
        const { useExecutionDetails, useExecutionDetailMetadata } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetailMetadata.mockReturnValue({
            data: undefined,
            isLoading: false,
            isError: false,
            error: null,
            hasNextPage: false,
            isFetchingNextPage: false,
            fetchNextPage: jest.fn(),
        });
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-out",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                inputFiles: [],
                outputs: {
                    files: [
                        {
                            databaseId: "db-1",
                            assetId: "a1",
                            pipelineId: "p1",
                            relativeFilePath: "out/sub/model.glb",
                        },
                        {
                            databaseId: "db-1",
                            assetId: "a1",
                            pipelineId: "p1",
                            relativeFilePath: "/top.glb",
                        },
                    ],
                    metadata: [],
                    results: [],
                },
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });

        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter initialEntries={["/executions/e-out?tab=outputs"]}>
                    <ExecutionDetailPage executionId="e-out" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        const table = await screen.findByRole("table", { name: /output files/i });
        const hrefs = within(table)
            .getAllByRole("link", { name: "Open in file manager" })
            .map((a) => a.getAttribute("href"));
        expect(hrefs).toEqual(
            expect.arrayContaining([
                "/#/databases/db-1/assets/a1?filePath=%2Fout%2Fsub%2Fmodel.glb",
                // A path that already carries the slash is not given a second one.
                "/#/databases/db-1/assets/a1?filePath=%2Ftop.glb",
            ])
        );
        expect(hrefs).toHaveLength(2);
    });
});

/**
 * #2139: the Inputs tab's File column and its deep link. The stored `inputAssetFileKey` is the file's
 * full bucket key, so its form follows the asset's stored location; the path in the asset is read
 * against that location (GET /database/{db}/assets/{asset} `assetLocation.Key`), for every shape.
 */
describe("ExecutionDetailPage input file paths for every asset location shape (#2139)", () => {
    let queryClient: QueryClient;

    const renderInputs = (location: string | null | undefined, inputFiles: any[]) => {
        const {
            useExecutionDetails,
            useExecutionDetailMetadata,
            useExecutionDetailFiles,
            useExecutionResults,
            useAssetLocationKey,
        } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetailMetadata.mockReturnValue(IDLE_PAGED_METADATA);
        useExecutionDetailFiles.mockReturnValue(IDLE_PAGED_METADATA);
        useExecutionResults.mockReturnValue({
            data: undefined,
            pageContents: [],
            isLoading: false,
            isError: false,
            error: null,
        });
        useAssetLocationKey.mockImplementation((databaseId?: string, assetId?: string) => ({
            data: databaseId === "db1" && assetId === "x1" ? location : undefined,
        }));
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-in",
                workflowId: "wf-1",
                workflowDatabaseId: "db1",
                executionStatus: "SUCCEEDED",
                inputFiles,
                outputs: { files: [], metadata: [], results: [] },
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });
        render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter initialEntries={["/executions/e-in?tab=inputs"]}>
                    <ExecutionDetailPage executionId="e-in" />
                </MemoryRouter>
            </QueryClientProvider>
        );
        return screen.findByRole("table", { name: /input files/i });
    };

    const input = (inputAssetFileKey: string) => ({
        databaseId: "db1",
        assetId: "x1",
        inputAssetFileKey,
    });

    beforeEach(() => {
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        jest.clearAllMocks();
    });

    afterAll(() => {
        // Later blocks render input rows without stating a location.
        require("../api/queries").useAssetLocationKey.mockImplementation(() => ({
            data: undefined,
        }));
    });

    it.each([
        ["at the root of an {assetId} registration", "x1/", "/x1/top.obj", "/top.obj"],
        ["under a base prefix", "fr-t1/x1/", "/fr-t1/x1/top.obj", "/top.obj"],
        ["on the {databaseId}/{assetId} layout", "db1/x1/", "/db1/x1/top.obj", "/top.obj"],
        [
            "on the database layout under a base prefix",
            "fr-t1/db1/x1/",
            "/fr-t1/db1/x1/parts/a.obj",
            "/parts/a.obj",
        ],
        ["for a single-file asset's own object", "fr-t1/top.obj", "/fr-t1/top.obj", "/top.obj"],
        [
            "for a single-file asset's companion file",
            "fr-t1/top.obj",
            "/fr-t1/top.obj/top.mtl",
            "/top.mtl",
        ],
    ])("shows and links the path in the asset %s", async (_label, location, storedKey, shown) => {
        const table = await renderInputs(location, [input(storedKey)]);
        expect(within(table).getByText(shown)).toBeInTheDocument();
        expect(within(table).queryByText(storedKey)).not.toBeInTheDocument();
        expect(
            within(table).getByRole("link", { name: "Open in file manager" }).getAttribute("href")
        ).toBe(`/#/databases/db1/assets/x1?filePath=${encodeURIComponent(shown)}`);
    });

    it("shows a whole-asset selection as / and opens the asset", async () => {
        const table = await renderInputs("fr-t1/x1/", [input("/fr-t1/x1/")]);
        expect(within(table).getByText("/")).toBeInTheDocument();
        expect(within(table).getByRole("link", { name: "Open asset" }).getAttribute("href")).toBe(
            "/#/databases/db1/assets/x1"
        );
    });

    it("shows a v2.5-era whole-folder input as its stored key and opens the asset", async () => {
        // A v2.5 release recorded a whole-folder input as the asset's location key, which could lack its
        // trailing "/"; the upgrade appends the "/" to the location only. The location does not hold that
        // key, as the backend reads it, so the row shows it as stored and links to the asset.
        const table = await renderInputs("fr-t1/x1/", [input("/fr-t1/x1")]);
        expect(within(table).getByText("/fr-t1/x1")).toBeInTheDocument();
        expect(within(table).queryByText("/")).not.toBeInTheDocument();
        expect(within(table).queryByRole("link", { name: "Open in file manager" })).toBeNull();
        expect(within(table).getByRole("link", { name: "Open asset" }).getAttribute("href")).toBe(
            "/#/databases/db1/assets/x1"
        );
    });

    it("shows the stored key and opens the asset, not a path guessed from the asset id, while the location is unknown", async () => {
        const table = await renderInputs(undefined, [input("/fr-t1/x1/top.obj")]);
        expect(within(table).getByText("/fr-t1/x1/top.obj")).toBeInTheDocument();
        expect(within(table).queryByRole("link", { name: "Open in file manager" })).toBeNull();
        expect(within(table).getByRole("link", { name: "Open asset" }).getAttribute("href")).toBe(
            "/#/databases/db1/assets/x1"
        );
    });
});

/**
 * The Pipelines tab's Sub-processes section. Sub-executions are resolved only on request — this page
 * is the one view that renders them — and the server states every way the data can be incomplete,
 * each of which must be shown beside what it qualifies.
 */
describe("ExecutionDetailPage sub-processes", () => {
    let queryClient: QueryClient;

    /**
     * Renders the page for a one-step run whose step carries `pipelineExtra` on top of its identity,
     * with permissive permissions and no metadata escalation.
     */
    const renderSubProcesses = (
        pipelineExtra: Record<string, any>,
        truncatedCollections: string[] = []
    ) => {
        const { useExecutionDetails, useExecutionDetailMetadata } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetailMetadata.mockReturnValue({
            data: undefined,
            isLoading: false,
            isError: false,
            error: null,
            hasNextPage: false,
            isFetchingNextPage: false,
            fetchNextPage: jest.fn(),
        });
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-sub",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                truncatedCollections,
                pipelines: [
                    {
                        pipelineId: "p1",
                        pipelineExecutionId: "pe1",
                        name: "Thumbnail step",
                        executionStatus: "SUCCEEDED",
                        ...pipelineExtra,
                    },
                ],
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-sub" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    beforeEach(() => {
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        jest.clearAllMocks();
    });

    it("requests the details with sub-executions, which only this page renders", () => {
        renderSubProcesses({});
        const { useExecutionDetails } = require("../api/queries");
        expect(useExecutionDetails).toHaveBeenCalledWith("e-sub", { includeSubExecutions: true });
    });

    it("renders each step's sub-processes with their stage timeline on the Pipelines tab", async () => {
        renderSubProcesses({
            subExecutions: [
                {
                    resourceType: "stepFunctionsExecution",
                    label: "3D thumbnail processing",
                    resourceName: "Preview3dThumbnailStateMachine",
                    status: "SUCCEEDED",
                    startDate: "2026-09-11T10:00:00Z",
                    stopDate: "2026-09-11T10:01:00Z",
                    stageSource: "definition",
                    stages: [
                        { stageName: "PipelineStartTask", stateType: "Task", status: "SUCCEEDED" },
                        {
                            stageName: "Preview3dThumbnailBatchJob",
                            stateType: "Task",
                            status: "FAILED",
                            caught: true,
                            error: "States.TaskFailed",
                        },
                        { stageName: "PipelineEndTask", stateType: "Task", status: "SUCCEEDED" },
                    ],
                },
            ],
        });
        await userEvent.click(screen.getByRole("tab", { name: /Pipelines/i }));

        expect(screen.getByText("Sub-processes (1)")).toBeInTheDocument();
        expect(screen.getByText("3D thumbnail processing")).toBeInTheDocument();
        const rows = within(screen.getByTestId("stage-timeline")).getAllByRole("listitem");
        expect(rows).toHaveLength(3);
        expect(rows[1]).toHaveTextContent("Preview3dThumbnailBatchJob");
        expect(rows[1]).toHaveTextContent("Failed");
        expect(rows[1]).toHaveTextContent("caught");
    });

    it("omits the section for a details response that carries no sub-executions key", async () => {
        renderSubProcesses({});
        await userEvent.click(screen.getByRole("tab", { name: /Pipelines/i }));
        expect(screen.getByText("Thumbnail step")).toBeInTheDocument();
        expect(screen.queryByTestId("sub-processes")).not.toBeInTheDocument();
    });

    it("shows the truncation notes and warnings the server reported", async () => {
        renderSubProcesses({
            subExecutions: [
                {
                    resourceType: "stepFunctionsExecution",
                    label: "3D thumbnail processing",
                    status: "RUNNING",
                    stageSource: "definition",
                    stagesTruncated: true,
                    historyTruncated: true,
                    stages: [
                        { stageName: "PipelineStartTask", stateType: "Task", status: "RUNNING" },
                    ],
                },
            ],
            subExecutionsTruncated: true,
            subExecutionWarnings: ["GetExecutionHistory throttled"],
        });
        await userEvent.click(screen.getByRole("tab", { name: /Pipelines/i }));

        expect(
            screen.getByText("The state machine defines more stages than are listed here.")
        ).toBeInTheDocument();
        expect(screen.getByText(/partial execution history/)).toBeInTheDocument();
        expect(
            screen.getByText("More sub-processes were registered than this view reports.")
        ).toBeInTheDocument();
        expect(screen.getByText("GetExecutionHistory throttled")).toBeInTheDocument();
    });

    it("keeps the sub-process summary and explains the missing stages when the server dropped them", async () => {
        // The wire shape of a drop: the stage list is emptied and flagged, and the collection is named.
        renderSubProcesses(
            {
                subExecutions: [
                    {
                        resourceType: "stepFunctionsExecution",
                        label: "3D thumbnail processing",
                        status: "SUCCEEDED",
                        stageSource: "definition",
                        stages: [],
                        stagesTruncated: true,
                    },
                ],
            },
            ["pipelines.subExecutions"]
        );
        await userEvent.click(screen.getByRole("tab", { name: /Pipelines/i }));

        expect(screen.getByText("3D thumbnail processing")).toBeInTheDocument();
        expect(screen.queryByTestId("stage-timeline")).not.toBeInTheDocument();
        expect(screen.getByText(/Stage details were left out/)).toBeInTheDocument();
        // The flag the drop set does not read as a definition-frame cap on top of it.
        expect(
            screen.queryByText("The state machine defines more stages than are listed here.")
        ).not.toBeInTheDocument();
    });
});

/**
 * The header names the published workflow version a run started on, and badges a version the workflow
 * no longer runs because its state machine has been redeployed since the run.
 */
describe("ExecutionDetailPage workflow version", () => {
    let queryClient: QueryClient;

    const renderVersion = (fields: Partial<ExecutionDetail>) => {
        const { useExecutionDetails, useExecutionDetailMetadata } = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        useExecutionDetailMetadata.mockReturnValue(IDLE_PAGED_METADATA);
        useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-ver",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "SUCCEEDED",
                ...fields,
            },
            isLoading: false,
            error: null,
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-ver" />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    const versionField = () => screen.getByText("Workflow Version:").parentElement as HTMLElement;

    beforeEach(() => {
        queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        jest.clearAllMocks();
    });

    it("shows the version a run started on as the latest", () => {
        renderVersion({ workflowVersion: 3, workflowVersionCurrent: true });
        const field = versionField();
        expect(within(field).getByText("3")).toBeInTheDocument();
        expect(within(field).getByText("(latest)")).toBeInTheDocument();
        expect(within(field).queryByText("Superseded")).not.toBeInTheDocument();
    });

    it("badges a superseded version and explains it", async () => {
        renderVersion({ workflowVersion: 3, workflowVersionCurrent: false });
        const field = versionField();
        expect(within(field).getByText("3")).toBeInTheDocument();
        expect(within(field).getByText("Superseded")).toBeInTheDocument();
        expect(within(field).queryByText("(latest)")).not.toBeInTheDocument();

        await userEvent.hover(
            within(field).getByRole("button", { name: "About superseded versions" })
        );
        expect(
            (await screen.findAllByText(/has been redeployed since this run started/)).length
        ).toBeGreaterThan(0);
        // Every builder save redeploys, so the tooltip must not present step or pipeline changes as
        // the only causes.
        expect(screen.getAllByText(/saved in the workflow builder/).length).toBeGreaterThan(0);
    });

    it("says a run started before versions were recorded has none", () => {
        renderVersion({ workflowVersion: null, workflowVersionCurrent: null });
        const field = versionField();
        expect(within(field).getByText("Not recorded")).toBeInTheDocument();
        expect(within(field).queryByText("Superseded")).not.toBeInTheDocument();
    });

    it("shows no version field when the service does not report one", () => {
        renderVersion({});
        expect(screen.queryByText("Workflow Version:")).not.toBeInTheDocument();
    });
});

describe("ExecutionDetailPage when a later poll fails", () => {
    it("keeps the loaded execution and says the page could not be refreshed", () => {
        const queries = require("../api/queries");
        const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
        queries.useExecutionDetailMetadata.mockReturnValue(IDLE_PAGED_METADATA);
        queries.useExecutionDetailFiles.mockReturnValue(IDLE_PAGED_METADATA);
        queries.useExecutionResults.mockReturnValue({
            data: undefined,
            pageContents: [],
            isLoading: false,
            isError: false,
            error: null,
        });
        queries.useExecutionDetails.mockReturnValue({
            data: {
                workflowExecutionId: "e-poll",
                workflowId: "wf-1",
                workflowDatabaseId: "db-1",
                executionStatus: "RUNNING",
                pipelines: [],
            },
            isLoading: false,
            error: new Error("Service unavailable"),
        });
        useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });

        render(
            <QueryClientProvider client={new QueryClient()}>
                <MemoryRouter>
                    <ExecutionDetailPage executionId="e-poll" />
                </MemoryRouter>
            </QueryClientProvider>
        );

        expect(screen.getByRole("heading", { name: "Execution Detail" })).toBeInTheDocument();
        expect(
            screen.getByText(
                "Could not refresh: Service unavailable. The page shows the last answer."
            )
        ).toBeInTheDocument();
        expect(screen.queryByText("Error Loading Execution")).not.toBeInTheDocument();
    });

    describe("when the execution cannot be read", () => {
        const renderWithError = (error: any) => {
            const { useExecutionDetails } = require("../api/queries");
            const { useAllowedRoutes } = require("../permissions/useAllowedRoutes");
            useExecutionDetails.mockReturnValue({ data: undefined, isLoading: false, error });
            useAllowedRoutes.mockReturnValue({ loading: false, can: jest.fn(() => true) });
            render(
                <QueryClientProvider client={new QueryClient()}>
                    <MemoryRouter>
                        <ExecutionDetailPage executionId="not-a-real-id" />
                    </MemoryRouter>
                </QueryClientProvider>
            );
        };
        const withStatus = (message: string, status: number) =>
            Object.assign(new Error(message), { status });

        it("says a link the API refuses with 400 is not valid, without the validator pattern", () => {
            renderWithError(withStatus("Invalid executionId: ^(?:[a-f0-9]{32})$", 400));
            expect(
                screen.getByText("This execution does not exist or the link is not valid.")
            ).toBeInTheDocument();
            expect(screen.queryByText(/\^\(\?:/)).not.toBeInTheDocument();
            expect(screen.getByRole("link", { name: "Back to executions" })).toHaveAttribute(
                "href",
                "/executions"
            );
        });

        it("says the same for a 404", () => {
            renderWithError(withStatus("Not found", 404));
            expect(
                screen.getByText("This execution does not exist or the link is not valid.")
            ).toBeInTheDocument();
        });

        it("says the role may not view it for a 403", () => {
            renderWithError(withStatus("Not Authorized", 403));
            expect(
                screen.getByText("Your role does not allow viewing this execution.")
            ).toBeInTheDocument();
        });

        it("keeps the message of any other failure", () => {
            renderWithError(withStatus("Service unavailable", 500));
            expect(screen.getByText("Service unavailable")).toBeInTheDocument();
        });
    });
});
