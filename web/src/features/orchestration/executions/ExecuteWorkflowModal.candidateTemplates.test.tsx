/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every launch route into the execute dialog, with the shipped 3D Basic Conversion shape: a pipeline whose own
 * input list holds no CAD extension and requires a template, seven mesh templates without overrides and the
 * Native CAD to USD template, whose own list replaces the pipeline's.
 *
 * The Inputs step comes before the template step, so until a template is chosen each route must treat a file
 * that only the CAD template accepts as selectable. The routes that apply input-file filters:
 *   1. file manager Automation > Execute workflow on selected files (`presetInputFiles` with an asset),
 *   2. the Executions board / database-level launch (`databaseId`, no files: the picker, then the wizard's
 *      Inputs step),
 *   3. a workflow card's Execute (`presetWorkflow`: straight into the wizard's Inputs step),
 *   4. the wizard's Inputs step reached from route 1 or 2, whose file picker and selection check read the
 *      resolved filters.
 * AutomationActions, ExecuteWorkflowButton and WorkflowsPage only open this dialog, so the dialog is the
 * route. The server's check at launch is unchanged.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ExecuteWorkflowModal from "./ExecuteWorkflowModal";

jest.mock("../api/queries", () => ({
    useAllWorkflows: jest.fn(() => ({ data: [] })),
    useAllPipelines: jest.fn(() => ({ data: [] })),
    useWorkflow: jest.fn(() => ({ data: undefined, isLoading: false, isError: false })),
    useExecuteWorkflow: jest.fn(() => ({ mutateAsync: jest.fn(), isPending: false })),
    useDatabases: jest.fn(() => ({ data: [] })),
    useAssetSearch: jest.fn(() => ({ data: { items: [], total: 0 }, isFetching: false })),
    useAssetFileSearch: jest.fn(() => ({ data: { items: [], total: 0 }, isFetching: false })),
    useFileVersions: jest.fn(() => ({ data: [] })),
    usePrefetchPipelineTemplates: jest.fn(),
    usePipelineTemplateOverrides: jest.fn(),
    useTemplates: jest.fn(() => ({ data: [], isLoading: false, isSuccess: true })),
    useTemplate: jest.fn(() => ({ data: undefined, isLoading: false })),
}));
jest.mock("@monaco-editor/react", () => ({ __esModule: true, default: () => null }));

const queries = () => queriesModule as any;

const MESH = ["*.stl", "*.obj", "*.glb", "*.usdc", "*.step", "*.stp"];
const CAD = ["*.sldprt", "*.catpart", "*.prt", "*.step", "*.stp"];
const MESH_TEMPLATE_OVERRIDES = Array.from({ length: 7 }, () => ({}));
const AUTOCAD = ["*.dwg", "*.dxf", "*.rvt", "*.rfa"];
const CAD_TEMPLATE_OVERRIDES = { inputFileFilters: { allow: CAD, exclude: [] } };
const AUTOCAD_TEMPLATE_OVERRIDES = { inputFileFilters: { allow: AUTOCAD, exclude: [] } };
// What the deployment registered: the native CAD template alone, or with the AutoCAD and Revit template too
// (the second needs enableAutoCadRevitInput).
const NATIVE_ONLY_LISTS = { "GLOBAL:conv": [...MESH_TEMPLATE_OVERRIDES, CAD_TEMPLATE_OVERRIDES] };
const BOTH_LISTS = {
    "GLOBAL:conv": [...MESH_TEMPLATE_OVERRIDES, CAD_TEMPLATE_OVERRIDES, AUTOCAD_TEMPLATE_OVERRIDES],
};
const SHIPPED_TEMPLATE_LISTS = NATIVE_ONLY_LISTS;
// The strip names the first patterns and folds the rest into a "N more accepted file types" chip, so the
// size of the union shows as that count (MESH alone would fold fewer).
import { MAX_INLINE_PATTERNS as MAX_INLINE } from "../wizard/RequirementsStrip";
import * as queriesModule from "../api/queries";
const moreLabel = (...lists: string[][]) =>
    `${new Set([MESH, ...lists].flat()).size - MAX_INLINE} more accepted file types`;
const MORE_LABEL = moreLabel(CAD);
const MORE_LABEL_BOTH = moreLabel(CAD, AUTOCAD);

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
const PIPELINE = {
    databaseId: "GLOBAL",
    pipelineId: "conv",
    pipelineName: "3D Basic Conversion",
    enabled: true,
    archived: false,
    executionConfig: { executionType: "Lambda" },
    systemConfig: {
        inputFileArity: "one",
        requireTemplate: true,
        inputFileFilters: { allow: MESH, exclude: [] },
    },
};
const CAD_FILE = { databaseId: "db1", assetId: "a1", relativeFileKey: "/part.sldprt" };

async function pickWorkflow() {
    await userEvent.click(await screen.findByLabelText("Workflow"));
    await userEvent.click(await screen.findByRole("option", { name: /Convert/ }));
}

describe("launch routes with the shipped 3D Basic shape", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        queries().useAllWorkflows.mockImplementation((db?: string) => ({
            data: db === "GLOBAL" || db === undefined ? [WORKFLOW] : [],
        }));
        queries().useAllPipelines.mockReturnValue({ data: [PIPELINE], isLoading: false });
        queries().useWorkflow.mockReturnValue({ data: WORKFLOW, isLoading: false, isError: false });
        queries().usePipelineTemplateOverrides.mockReturnValue(SHIPPED_TEMPLATE_LISTS);
    });

    describe("route 1: selected files in the file manager (Automation > Execute workflow)", () => {
        const open = () =>
            render(
                <ExecuteWorkflowModal
                    open
                    onClose={jest.fn()}
                    databaseId="db1"
                    assetId="a1"
                    presetInputFiles={[CAD_FILE]}
                />
            );

        it("offers a CAD file: no refusal on the row and Continue is enabled", async () => {
            open();
            await pickWorkflow();
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeEnabled();
        });

        it("reads the template lists of the pipelines it judges, and only with files selected", async () => {
            open();
            await pickWorkflow();
            expect(queries().usePipelineTemplateOverrides).toHaveBeenCalledWith(
                expect.arrayContaining([{ databaseId: "GLOBAL", pipelineId: "conv" }])
            );
        });

        it("still refuses the file when no template of the pipeline accepts it", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue({
                "GLOBAL:conv": MESH_TEMPLATE_OVERRIDES,
            });
            open();
            await pickWorkflow();
            expect(await screen.findByRole("alert")).toBeInTheDocument();
            expect(screen.getByText(/exclude all selected inputs/)).toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeDisabled();
        });

        it("does not refuse on the pipeline's own list while its template lists are still being read", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue({});
            open();
            await pickWorkflow();
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeEnabled();
        });

        it("keeps refusing a file no list admits and an arity the workflow does not allow", async () => {
            render(
                <ExecuteWorkflowModal
                    open
                    onClose={jest.fn()}
                    databaseId="db1"
                    assetId="a1"
                    presetInputFiles={[
                        { ...CAD_FILE, relativeFileKey: "/a.sldprt" },
                        { ...CAD_FILE, relativeFileKey: "/b.sldprt" },
                    ]}
                />
            );
            await pickWorkflow();
            expect(await screen.findByRole("alert")).toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeDisabled();
        });

        it("carries the file into the wizard's Inputs step without a refusal", async () => {
            open();
            await pickWorkflow();
            await userEvent.click(screen.getByRole("button", { name: /continue/i }));
            expect(await screen.findByRole("button", { name: "Next" })).toBeInTheDocument();
            expect(screen.queryByText(/exclude all selected inputs/)).not.toBeInTheDocument();
        });
    });

    describe("route 2: Executions board or database-level launch, then the wizard's Inputs step", () => {
        it("offers every file type any template of the pipeline accepts", async () => {
            render(<ExecuteWorkflowModal open onClose={jest.fn()} databaseId="db1" />);
            await pickWorkflow();
            await userEvent.click(screen.getByRole("button", { name: /continue/i }));
            expect(await screen.findByLabelText(MORE_LABEL)).toBeInTheDocument();
        });

        it("reads no template lists without a selection", async () => {
            render(<ExecuteWorkflowModal open onClose={jest.fn()} databaseId="db1" />);
            await pickWorkflow();
            expect(queries().usePipelineTemplateOverrides).toHaveBeenCalledWith([]);
        });
    });

    describe("route 3: a workflow's own Execute (preset workflow, straight into the wizard)", () => {
        it("offers every file type any template accepts on the Inputs step", async () => {
            render(
                <ExecuteWorkflowModal
                    open
                    onClose={jest.fn()}
                    presetWorkflow={{ databaseId: "GLOBAL", workflowId: "wf1" }}
                />
            );
            expect(await screen.findByLabelText(MORE_LABEL)).toBeInTheDocument();
        });
    });

    describe("the AutoCAD and Revit template beside the native CAD template", () => {
        const openWith = (file: string) =>
            render(
                <ExecuteWorkflowModal
                    open
                    onClose={jest.fn()}
                    databaseId="db1"
                    assetId="a1"
                    presetInputFiles={[{ ...CAD_FILE, relativeFileKey: file }]}
                />
            );

        it.each(["/a.dwg", "/A.DXF", "/b.rvt", "/c.rfa", "/d.sldprt", "/e.stl"])(
            "route 1: with both registered, %s is offered",
            async (file) => {
                queries().usePipelineTemplateOverrides.mockReturnValue(BOTH_LISTS);
                openWith(file);
                await pickWorkflow();
                expect(screen.queryByRole("alert")).not.toBeInTheDocument();
                expect(screen.getByRole("button", { name: /continue/i })).toBeEnabled();
            }
        );

        it.each(["/a.dwg", "/a.dxf", "/b.rvt", "/c.rfa"])(
            "route 1: with only the native CAD template registered, %s is refused",
            async (file) => {
                queries().usePipelineTemplateOverrides.mockReturnValue(NATIVE_ONLY_LISTS);
                openWith(file);
                await pickWorkflow();
                expect(await screen.findByRole("alert")).toBeInTheDocument();
                expect(screen.getByText(/exclude all selected inputs/)).toBeInTheDocument();
                expect(screen.getByRole("button", { name: /continue/i })).toBeDisabled();
            }
        );

        it("route 1: with only the native CAD template registered, a native CAD file is still offered", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue(NATIVE_ONLY_LISTS);
            openWith("/d.sldprt");
            await pickWorkflow();
            expect(screen.queryByRole("alert")).not.toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeEnabled();
        });

        it("route 1: a file no registered template accepts is refused even with both", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue(BOTH_LISTS);
            openWith("/a.dwg.bak");
            await pickWorkflow();
            expect(await screen.findByRole("alert")).toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeDisabled();
        });

        it("route 2: the Inputs step offers the file types of both CAD templates", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue(BOTH_LISTS);
            render(<ExecuteWorkflowModal open onClose={jest.fn()} databaseId="db1" />);
            await pickWorkflow();
            await userEvent.click(screen.getByRole("button", { name: /continue/i }));
            expect(await screen.findByLabelText(MORE_LABEL_BOTH)).toBeInTheDocument();
            expect(screen.queryByLabelText(MORE_LABEL)).not.toBeInTheDocument();
        });

        it("route 2: with only the native template the count of file types is the smaller one", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue(NATIVE_ONLY_LISTS);
            render(<ExecuteWorkflowModal open onClose={jest.fn()} databaseId="db1" />);
            await pickWorkflow();
            await userEvent.click(screen.getByRole("button", { name: /continue/i }));
            expect(await screen.findByLabelText(MORE_LABEL)).toBeInTheDocument();
        });

        it("route 3: a workflow's own Execute offers both templates' file types", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue(BOTH_LISTS);
            render(
                <ExecuteWorkflowModal
                    open
                    onClose={jest.fn()}
                    presetWorkflow={{ databaseId: "GLOBAL", workflowId: "wf1" }}
                />
            );
            expect(await screen.findByLabelText(MORE_LABEL_BOTH)).toBeInTheDocument();
        });
    });

    describe("a template list that could not be read", () => {
        it("route 1: says so and keeps Continue disabled, instead of letting the wizard refuse the file", async () => {
            queries().usePipelineTemplateOverrides.mockReturnValue({ "GLOBAL:conv": null });
            render(
                <ExecuteWorkflowModal
                    open
                    onClose={jest.fn()}
                    databaseId="db1"
                    assetId="a1"
                    presetInputFiles={[CAD_FILE]}
                />
            );
            await pickWorkflow();
            expect(await screen.findByText(/templates could not be read/)).toBeInTheDocument();
            expect(screen.queryByText(/exclude all selected inputs/)).not.toBeInTheDocument();
            expect(screen.getByRole("button", { name: /continue/i })).toBeDisabled();
        });
    });
});
