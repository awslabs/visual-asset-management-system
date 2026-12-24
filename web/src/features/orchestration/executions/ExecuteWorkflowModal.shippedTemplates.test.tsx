/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Route 1 (selected files, Automation > Execute workflow) with nothing mocked between the dialog and the
 * template service except the service itself: the real `usePipelineTemplateOverrides` hook, the real
 * `pipeline.json` and every real `vamsSchema/templates/*.json` of the 3D Basic Conversion bundle. This is what
 * proves the coupling between the dialog's template targets, the hook's `databaseId:pipelineId` keys and the
 * picker's lookup, which the mocked-hook tests of `ExecuteWorkflowModal.candidateTemplates.test.tsx` cannot.
 *
 * The deployment registers the AutoCAD and Revit template only with `enableAutoCadRevitInput`, so each case
 * runs with both CAD templates (as shipped) and with only the native CAD one.
 */

import React from "react";
import fs from "fs";
import path from "path";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import ExecuteWorkflowModal from "./ExecuteWorkflowModal";
import * as queriesModule from "../api/queries";

const BUNDLE = path.resolve(
    __dirname,
    "../../../../../backendPipelines/conversion/3dBasic/vamsSchema"
);
const pipelineJson = JSON.parse(fs.readFileSync(path.join(BUNDLE, "pipeline.json"), "utf8"));
const TEMPLATES_DIR = path.join(BUNDLE, "templates");
const allTemplates: any[] = fs
    .readdirSync(TEMPLATES_DIR)
    .filter((name) => name.endsWith(".json"))
    .map((name) => JSON.parse(fs.readFileSync(path.join(TEMPLATES_DIR, name), "utf8")));
const withBoth = allTemplates;
const nativeOnly = allTemplates.filter((t) => t.templateId !== "convert-autocad-revit-to-usd");

const mockListTemplates = jest.fn();
jest.mock("../api/pipelines", () => ({
    ...jest.requireActual("../api/pipelines"),
    listTemplates: (...args: any[]) => mockListTemplates(...args),
}));
jest.mock("../api/queries", () => {
    const actual = jest.requireActual("../api/queries");
    return {
        ...actual,
        useAllWorkflows: jest.fn(),
        useAllPipelines: jest.fn(),
        useWorkflow: jest.fn(() => ({ data: undefined, isLoading: false, isError: false })),
        useDatabases: jest.fn(() => ({ data: [] })),
        useAssetSearch: jest.fn(() => ({ data: { items: [], total: 0 }, isFetching: false })),
        useAssetFileSearch: jest.fn(() => ({ data: { items: [], total: 0 }, isFetching: false })),
        useFileVersions: jest.fn(() => ({ data: [] })),
    };
});
jest.mock("@monaco-editor/react", () => ({ __esModule: true, default: () => null }));

const queries = () => queriesModule as any;

const WORKFLOW = {
    databaseId: "GLOBAL",
    workflowId: "wf1",
    workflowName: "Convert",
    enabled: true,
    archived: false,
    specifiedPipelines: [{ pipelineDatabaseId: "GLOBAL", pipelineId: "conv" }],
    systemConfig: {
        inputFileArity: "one",
        inputFileFilters: {},
        metadataInputs: {},
        outputTarget: { locationType: "asset" },
    },
};
const PIPELINE = (requireTemplate: boolean) => ({
    databaseId: "GLOBAL",
    pipelineId: "conv",
    pipelineName: "3D Basic Conversion",
    enabled: true,
    archived: false,
    executionConfig: { executionType: "Lambda" },
    systemConfig: { ...pipelineJson.systemConfig, requireTemplate },
});

async function openWith(
    key: string,
    options: { list?: () => Promise<any>; requireTemplate?: boolean } = {}
) {
    queries().useAllWorkflows.mockImplementation((db?: string) => ({
        data: db === "GLOBAL" || db === undefined ? [WORKFLOW] : [],
    }));
    queries().useAllPipelines.mockReturnValue({
        data: [PIPELINE(options.requireTemplate ?? true)],
        isLoading: false,
    });
    mockListTemplates.mockImplementation(options.list ?? (async () => [true, withBoth]));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
        <QueryClientProvider client={client}>
            <ExecuteWorkflowModal
                open
                onClose={jest.fn()}
                databaseId="db1"
                assetId="a1"
                presetInputFiles={[{ databaseId: "db1", assetId: "a1", relativeFileKey: key }]}
            />
        </QueryClientProvider>
    );
    await userEvent.click(await screen.findByLabelText("Workflow"));
    await userEvent.click(await screen.findByRole("option", { name: /Convert/ }));
    await new Promise((resolve) => setTimeout(resolve, 50));
    return {
        enabled: !(screen.getByRole("button", { name: /continue/i }) as HTMLButtonElement).disabled,
        alert: screen.queryByRole("alert")?.textContent ?? null,
        text: document.body.textContent ?? "",
    };
}

describe("the execute dialog with the shipped 3D Basic Conversion templates and the real hook", () => {
    beforeEach(() => jest.clearAllMocks());

    const both: Array<[string, boolean]> = [
        ["/part.sldprt", true],
        ["/PART.SLDPRT", true],
        ["/part.prt.12", true],
        ["/part.prt.123456", true],
        ["/part.dwg", true],
        ["/drawing.DXF", true],
        ["/model.rvt", true],
        ["/family.rfa", true],
        ["/part.stl", true],
        ["/a.prt.glb", true],
        ["/part.prt.1234567", false],
        ["/part.prt.12.bak", false],
        ["/model.rvt.bak", false],
    ];
    it.each(both)(
        "both CAD templates registered: %s -> Continue enabled is %s",
        async (key, expected) => {
            expect((await openWith(key)).enabled).toBe(expected);
        }
    );

    const nativeOnlyCases: Array<[string, boolean]> = [
        ["/part.sldprt", true],
        ["/part.stl", true],
        ["/part.dwg", false],
        ["/drawing.dxf", false],
        ["/model.rvt", false],
        ["/family.rfa", false],
    ];
    it.each(nativeOnlyCases)(
        "only the native CAD template registered: %s -> Continue enabled is %s",
        async (key, expected) => {
            const result = await openWith(key, { list: async () => [true, nativeOnly] });
            expect(result.enabled).toBe(expected);
            if (!expected) expect(result.text).toMatch(/exclude all selected inputs/);
        }
    );

    it("while the template list is still loading, the file is not refused", async () => {
        const result = await openWith("/part.sldprt", { list: () => new Promise(() => undefined) });
        expect(result.enabled).toBe(true);
        expect(result.alert).toBeNull();
    });

    it("when the template list cannot be read, the dialog says so and Continue stays disabled", async () => {
        const result = await openWith("/part.sldprt", { list: async () => [false, "boom"] });
        expect(result.enabled).toBe(false);
        expect(result.text).toMatch(/templates could not be read/);
        expect(result.text).not.toMatch(/exclude all selected inputs/);
    });

    it("a pipeline that does not require a template is judged on its own list", async () => {
        const result = await openWith("/part.sldprt", { requireTemplate: false });
        expect(result.enabled).toBe(false);
    });

    it("a pipeline with no templates refuses a CAD file", async () => {
        const result = await openWith("/part.sldprt", { list: async () => [true, []] });
        expect(result.enabled).toBe(false);
    });
});
