/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ExecutionQuickView from "./ExecutionQuickView";

jest.mock("../api/queries", () => ({
    useExecutionDetails: jest.fn(),
    useAssetLocationKey: jest.fn(),
}));

/**
 * Stored asset locations by "{databaseId}/{assetId}", as GET /database/{db}/assets/{asset} returns
 * `assetLocation.Key`. An asset not listed has no location the browser could read.
 */
let locations: Record<string, string> = {};

const detail = (over: Record<string, any> = {}) => ({
    workflowExecutionId: "e1",
    workflowId: "wf-1",
    workflowDatabaseId: "db-1",
    executionStatus: "SUCCEEDED",
    outputLocationType: "asset",
    outputDatabaseId: "out-db",
    outputAssetId: "out-asset",
    inputFiles: [{ databaseId: "db-1", assetId: "a-1", inputAssetFileKey: "/a-1/models/pump.laz" }],
    outputs: { files: [{ relativeFilePath: "pump.previewFile.gif" }] },
    ...over,
});

const renderPanel = (over: Record<string, any> = {}) => {
    const { useExecutionDetails, useAssetLocationKey } = require("../api/queries");
    useExecutionDetails.mockReturnValue({ data: detail(over), isLoading: false, error: null });
    useAssetLocationKey.mockImplementation((databaseId?: string, assetId?: string) => ({
        data: databaseId && assetId ? locations[`${databaseId}/${assetId}`] ?? null : undefined,
    }));
    render(
        <MemoryRouter>
            <ExecutionQuickView open onClose={jest.fn()} executionId="e1" />
        </MemoryRouter>
    );
};

describe("ExecutionQuickView", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        locations = { "db-1/a-1": "a-1/" };
    });

    // The side panel is a distinct component from the full detail page, so the output-target and
    // input-path presentation has to be asserted here too — fixing only the detail page left the panel
    // showing the old shape.
    it("states the output target before the output file list", () => {
        renderPanel();
        expect(screen.getByText("Output Target")).toBeInTheDocument();
        expect(screen.getByText("Output Type")).toBeInTheDocument();
        // Scoped to the Output Type row: the Output Path Prefix row renders "None (asset root)" for a
        // run with no prefix, so a bare "asset" lookup is now ambiguous.
        const typeRow = screen.getByText("Output Type").closest("div")!;
        expect(typeRow).toHaveTextContent("asset");
        expect(screen.getByText("Output Database ID")).toBeInTheDocument();
        expect(screen.getByText("out-db")).toBeInTheDocument();
        expect(screen.getByText("Output Asset ID")).toBeInTheDocument();
        expect(screen.getByText("out-asset")).toBeInTheDocument();
    });

    it("shows the ingestion summary, without the file table, while outputs are copied", () => {
        renderPanel({
            executionStatus: "RUNNING",
            executionPhase: "INGESTING_OUTPUTS",
            outputIngestion: {
                filesTotal: 4,
                filesDone: 3,
                bytesTotal: 4096,
                bytesDone: 3072,
                files: [
                    {
                        relativeKey: "/scan.e57",
                        status: "RUNNING",
                        bytesTotal: 1024,
                        partsTotal: 2,
                        partsDone: 1,
                    },
                ],
            },
        });
        expect(screen.getByText("Ingesting outputs (3 of 4)")).toBeInTheDocument();
        expect(screen.queryByRole("table")).not.toBeInTheDocument();
    });

    it("shows no ingestion summary for a finished run and marks its landed large output", () => {
        renderPanel({
            outputs: {
                files: [
                    { relativeFilePath: "/big.e57", ingestionStatus: "SUCCEEDED" },
                    { relativeFilePath: "/small.glb" },
                ],
            },
        });
        expect(screen.queryByTestId("output-ingestion-progress")).not.toBeInTheDocument();
        expect(screen.getAllByText("Ingested by copy engine")).toHaveLength(1);
        expect(screen.getByText("/big.e57").closest("li")).toHaveTextContent(
            "Ingested by copy engine"
        );
    });

    it("labels a results-only run rather than showing an empty target", () => {
        renderPanel({ outputLocationType: "none", outputDatabaseId: "", outputAssetId: "" });
        expect(screen.getByText("Results only (no asset output)")).toBeInTheDocument();
    });

    it("shows an input file's path within the asset, without the asset id", () => {
        // The stored key is "/{assetId}/path"; the panel additionally prepended "{assetId}:", so the
        // id appeared twice and pushed the actual path out of view.
        renderPanel();
        expect(screen.getByText("/models/pump.laz")).toBeInTheDocument();
        expect(screen.queryByText(/a-1:/)).not.toBeInTheDocument();
        expect(screen.queryByText("/a-1/models/pump.laz")).not.toBeInTheDocument();
    });

    it("[control] shows a key its asset's location does not hold as stored", () => {
        renderPanel({
            inputFiles: [
                { databaseId: "db-1", assetId: "a-1", inputAssetFileKey: "/other/file.glb" },
            ],
        });
        expect(screen.getByText("/other/file.glb")).toBeInTheDocument();
    });

    it("renders a whole-asset selection as '/'", () => {
        renderPanel({
            inputFiles: [{ databaseId: "db-1", assetId: "a-1", inputAssetFileKey: "/a-1/" }],
        });
        expect(screen.getByText("/")).toBeInTheDocument();
    });

    it("shows a v2.5-era whole-folder input as its stored key, as the backend reads it", () => {
        // A v2.5 release recorded a whole-folder input as the asset's location key, which could lack its
        // trailing "/"; the upgrade appends the "/" to the location only. The location does not hold that
        // key, so the row shows it as stored rather than as the folder.
        renderPanel({
            inputFiles: [{ databaseId: "db-1", assetId: "a-1", inputAssetFileKey: "/a-1" }],
        });
        expect(screen.getByText("/a-1")).toBeInTheDocument();
        expect(screen.queryByText("/")).not.toBeInTheDocument();
    });

    it("tells two versions of one input file apart", () => {
        renderPanel({
            inputFiles: [
                {
                    databaseId: "db-1",
                    assetId: "a-1",
                    inputAssetFileKey: "/a-1/f.glb",
                    versionId: "3HL4kqtJlcpXroDTDmJ",
                },
                {
                    databaseId: "db-1",
                    assetId: "a-1",
                    inputAssetFileKey: "/a-1/f.glb",
                    versionId: "Zq9WpL0aB7cDeFgHiJk",
                },
            ],
        });
        const rows = screen.getAllByText("/f.glb").map((el) => el.closest("li")!);
        expect(rows).toHaveLength(2);
        expect(rows[0]).toHaveTextContent("3HL4kqtJ");
        expect(rows[1]).toHaveTextContent("Zq9WpL0a");
        expect(rows[0]).toHaveAttribute("title", expect.stringContaining("3HL4kqtJlcpXroDTDmJ"));
    });

    it("shows no version for an input without one", () => {
        renderPanel();
        const row = screen.getByText("/models/pump.laz").closest("li")!;
        expect(row).toHaveTextContent(/^\/models\/pump\.laz$/);
        expect(row).not.toHaveAttribute("title");
    });

    it("names the execution it shows", () => {
        // Opened from a file's provenance link, nothing else on screen identifies the run.
        renderPanel();
        const idRow = screen.getByText("Execution ID").closest("div")!;
        expect(idRow).toHaveTextContent("e1");
    });

    it("names the panel's close control", () => {
        // Every row click on the executions board opens this panel, and its close button is the only
        // control in it — with the glyph as the whole accessible name it announces as "multiplication
        // sign, button".
        renderPanel();
        expect(screen.getByRole("button", { name: /close panel/i })).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "×" })).not.toBeInTheDocument();
    });
});

/**
 * #2139: the stored `inputAssetFileKey` is the file's full bucket key, so its form follows the asset's
 * stored location. The path in the asset is read against that location, for every location shape.
 */
describe("ExecutionQuickView input path for every asset location shape (#2139)", () => {
    beforeEach(() => jest.clearAllMocks());

    it.each([
        ["[control] at the root of an {assetId} registration", "x1/", "/x1/top.obj", "/top.obj"],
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
    ])("shows the path in the asset %s", (_label, location, storedKey, shown) => {
        locations = { "db1/x1": location };
        renderPanel({
            inputFiles: [{ databaseId: "db1", assetId: "x1", inputAssetFileKey: storedKey }],
        });
        expect(screen.getByText(shown)).toBeInTheDocument();
        expect(screen.queryByText(storedKey)).not.toBeInTheDocument();
    });

    it("reads the location of the input file's own asset", () => {
        locations = { "db1/x1": "fr-t1/x1/" };
        renderPanel({
            inputFiles: [
                { databaseId: "db1", assetId: "x1", inputAssetFileKey: "/fr-t1/x1/top.obj" },
            ],
        });
        const { useAssetLocationKey } = require("../api/queries");
        expect(useAssetLocationKey).toHaveBeenCalledWith("db1", "x1");
    });

    it("[control] shows the stored key, not a guess from the asset id, while the location is unknown", () => {
        locations = {};
        renderPanel({
            inputFiles: [
                { databaseId: "db1", assetId: "x1", inputAssetFileKey: "/fr-t1/x1/top.obj" },
            ],
        });
        expect(screen.getByText("/fr-t1/x1/top.obj")).toBeInTheDocument();
    });
});
