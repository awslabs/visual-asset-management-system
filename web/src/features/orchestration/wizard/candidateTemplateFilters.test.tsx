/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Inputs step comes before the template step, and a template's `inputFileFilters` REPLACES the pipeline's
 * list. The 3D Basic Conversion pipeline's own list holds no CAD extension and only its Native CAD to USD
 * template allows them, so resolving against the pipeline list alone hid every CAD file until a template had
 * been chosen one step later (the file picker and the selection check both read the resolved filters).
 *
 * Until a step's template is known, the filters are those of every template the pipeline could run with:
 * the union of their allow lists, and only the excludes every one of them shares. Once a template is chosen,
 * that template's filters alone apply. The backend's check (unchanged) judges the run against the chosen
 * template alone.
 */

import {
    resolveRestrictions,
    resolveCandidateFilters,
    resolveStepConfig,
} from "./resolveRestrictions";
import { validateInputSelection } from "./ExecuteWizard";

jest.mock("../api/queries", () => ({}));
jest.mock("@monaco-editor/react", () => ({ __esModule: true, default: () => null }));

const MESH = ["*.stl", "*.obj", "*.glb", "*.usdc", "*.step", "*.stp"];
const CAD = ["*.sldprt", "*.catpart", "*.prt", "*.step", "*.stp"];

// The shape of the shipped 3D Basic Conversion bundle: a pipeline list without CAD, mesh templates
// without overrides and the CAD template with its own list.
const pipelineConfig = {
    inputFileArity: "one",
    requireTemplate: true,
    inputFileFilters: { allow: MESH, exclude: [] },
} as any;
const meshOverrides = {};
const cadOverrides = { inputFileFilters: { allow: CAD, exclude: [] } };

const workflowConfig = { inputFileArity: "one", inputFileFilters: {}, assetScope: {} } as any;
const cadFile = { databaseId: "db", assetId: "a1", relativeFileKey: "/part.sldprt" };
const stlFile = { databaseId: "db", assetId: "a1", relativeFileKey: "/part.stl" };

describe("a step whose template is not yet chosen", () => {
    it("hides a CAD file when only the pipeline's own list is known (the dead end this fixes)", () => {
        const r = resolveRestrictions(workflowConfig, [
            { systemConfig: pipelineConfig, templateKnown: false },
        ]);
        expect(r.allow).not.toContain("*.sldprt");
    });

    it("offers the union of the pipeline's templates once they are known", () => {
        const r = resolveRestrictions(workflowConfig, [
            {
                systemConfig: pipelineConfig,
                templateKnown: false,
                candidateTemplateOverrides: [meshOverrides, cadOverrides],
            },
        ]);
        expect(r.allow).toEqual(expect.arrayContaining(["*.sldprt", "*.stl", "*.step"]));
        expect(r.templatesResolved).toBe(false);
    });

    it("narrows to the chosen template alone", () => {
        const chosen = resolveRestrictions(workflowConfig, [
            {
                systemConfig: pipelineConfig,
                templateKnown: true,
                templateOverrides: cadOverrides,
                candidateTemplateOverrides: [meshOverrides, cadOverrides],
            },
        ]);
        expect(chosen.allow).toEqual(CAD);
        const mesh = resolveRestrictions(workflowConfig, [
            {
                systemConfig: pipelineConfig,
                templateKnown: true,
                templateOverrides: meshOverrides,
                candidateTemplateOverrides: [meshOverrides, cadOverrides],
            },
        ]);
        expect(mesh.allow).toEqual(MESH);
    });

    it("keeps the selection check from reporting a CAD file as excluded before a template is chosen", () => {
        const constraint = {
            label: 'Pipeline "3D"',
            systemConfig: pipelineConfig,
            templateKnown: false,
        };
        const without = validateInputSelection(workflowConfig, [constraint], [cadFile]);
        expect(without.join(" ")).toMatch(/exclude all selected inputs/);
        const withCandidates = validateInputSelection(
            workflowConfig,
            [{ ...constraint, candidateTemplateOverrides: [meshOverrides, cadOverrides] }],
            [cadFile]
        );
        expect(withCandidates).toEqual([]);
    });

    it("still reports a CAD file under the mesh template once that template is chosen", () => {
        const errors = validateInputSelection(
            workflowConfig,
            [
                {
                    label: 'Pipeline "3D"',
                    systemConfig: pipelineConfig,
                    templateKnown: true,
                    templateOverrides: meshOverrides,
                    candidateTemplateOverrides: [meshOverrides, cadOverrides],
                },
            ],
            [cadFile]
        );
        expect(errors.join(" ")).toMatch(/exclude all selected inputs/);
        expect(
            validateInputSelection(
                workflowConfig,
                [
                    {
                        label: 'Pipeline "3D"',
                        systemConfig: pipelineConfig,
                        templateKnown: true,
                        templateOverrides: cadOverrides,
                    },
                ],
                [stlFile]
            ).join(" ")
        ).toMatch(/exclude all selected inputs/);
    });
});

describe("resolveCandidateFilters does not widen what the templates allow", () => {
    it("a pipeline whose templates carry no overrides keeps its own list", () => {
        expect(resolveCandidateFilters(pipelineConfig, [{}, {}])).toEqual({
            allow: MESH,
            exclude: [],
        });
    });

    it("a pipeline that requires a template and whose every template overrides never offers its own list", () => {
        const only = resolveCandidateFilters(pipelineConfig, [
            { inputFileFilters: { allow: ["*.a"] } },
            { inputFileFilters: { allow: ["*.b"] } },
        ]);
        expect(only.allow).toEqual(["*.a", "*.b"]);
    });

    it("a pipeline that does not require a template also offers its own list", () => {
        const optional = { ...pipelineConfig, requireTemplate: false };
        const r = resolveCandidateFilters(optional, [{ inputFileFilters: { allow: ["*.a"] } }]);
        expect(r.allow).toEqual(["*.a", ...MESH]);
    });

    it("an open template list makes the union open", () => {
        expect(
            resolveCandidateFilters(pipelineConfig, [{ inputFileFilters: { allow: ["*"] } }, {}])
                .allow
        ).toEqual([]);
    });

    it("keeps only the excludes every candidate shares, case-insensitively", () => {
        const withExcludes = {
            ...pipelineConfig,
            inputFileFilters: { allow: MESH, exclude: ["*.TMP", "*.bak"] },
        };
        const r = resolveCandidateFilters(withExcludes, [
            {},
            { inputFileFilters: { allow: ["*.a"], exclude: ["*.tmp"] } },
        ]);
        expect(r.exclude).toEqual(["*.TMP"]);
    });

    it("changes nothing but the input-file filters", () => {
        const step = {
            systemConfig: pipelineConfig,
            templateKnown: false,
            candidateTemplateOverrides: [cadOverrides],
        };
        const resolved = resolveStepConfig(step) as any;
        expect({ ...resolved, inputFileFilters: undefined }).toEqual({
            ...pipelineConfig,
            inputFileFilters: undefined,
        });
    });

    it("does nothing without candidates, or once the template is known", () => {
        expect(
            resolveStepConfig({ systemConfig: pipelineConfig, templateKnown: false })
                .inputFileFilters
        ).toEqual(pipelineConfig.inputFileFilters);
        expect(
            resolveStepConfig({
                systemConfig: pipelineConfig,
                templateKnown: true,
                candidateTemplateOverrides: [cadOverrides],
            }).inputFileFilters
        ).toEqual(pipelineConfig.inputFileFilters);
    });
});

describe("after a template is chosen, the refusal names it and the file", () => {
    it("says which template and which file", () => {
        const errors = validateInputSelection(
            workflowConfig,
            [
                {
                    label: 'Pipeline "3D"',
                    systemConfig: pipelineConfig,
                    templateKnown: true,
                    templateOverrides: meshOverrides,
                    templateLabel: "Convert to STL",
                },
            ],
            [cadFile]
        );
        expect(errors).toEqual([
            'Pipeline "3D" with the template "Convert to STL" requires input files but its input-file ' +
                "filters exclude all selected inputs (for example /part.sldprt).",
        ]);
    });

    it("names the AutoCAD and Revit switch for a DWG file (D5)", () => {
        const dwg = { databaseId: "db", assetId: "a1", relativeFileKey: "/plan.dwg" } as any;
        const errors = validateInputSelection(
            workflowConfig,
            [
                {
                    label: 'Pipeline "3D"',
                    systemConfig: pipelineConfig,
                    templateKnown: true,
                    templateOverrides: meshOverrides,
                    templateLabel: "Convert to STL",
                },
            ],
            [dwg]
        );
        expect(errors).toHaveLength(1);
        expect(errors[0]).toContain(
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enableAutoCadRevitInput"
        );
        expect(errors[0]).toContain(
            "app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled"
        );
        expect(errors[0]).toContain("/plan.dwg");
        expect(
            validateInputSelection(
                workflowConfig,
                [
                    {
                        label: 'Pipeline "3D"',
                        systemConfig: pipelineConfig,
                        templateKnown: true,
                        templateOverrides: meshOverrides,
                        templateLabel: "Convert to STL",
                    },
                ],
                [cadFile]
            )[0]
        ).not.toContain("enableAutoCadRevitInput");
    });

    it("keeps the plain message when no template is named", () => {
        const errors = validateInputSelection(
            workflowConfig,
            [{ label: 'Pipeline "3D"', systemConfig: pipelineConfig, templateKnown: true }],
            [cadFile]
        );
        expect(errors).toEqual([
            'Pipeline "3D" requires input files but its input-file filters exclude all selected inputs.',
        ]);
    });
});

describe("a later step before its template is chosen", () => {
    const single = { inputFileArity: "one", inputFileFilters: { allow: ["*.a"] } } as any;
    const first = { label: 'Pipeline "first"', systemConfig: { inputFileArity: "multi" } as any };
    const files = [
        { databaseId: "db", assetId: "a1", relativeFileKey: "/x.a" },
        { databaseId: "db", assetId: "a1", relativeFileKey: "/y.b" },
    ];
    const multiWorkflow = { inputFileArity: "multi", inputFileFilters: {}, assetScope: {} } as any;

    it("does not report a single-file step as overfilled by the union of its templates", () => {
        const candidates = [
            { inputFileFilters: { allow: ["*.a"] } },
            { inputFileFilters: { allow: ["*.b"] } },
        ];
        const before = validateInputSelection(
            multiWorkflow,
            [
                first,
                {
                    label: 'Pipeline "second"',
                    systemConfig: { ...single, requireTemplate: true },
                    templateKnown: false,
                    candidateTemplateOverrides: candidates,
                },
            ],
            files
        );
        expect(before.join(" ")).not.toMatch(/single input file/);
    });

    it("still reports it once the template is chosen and both files pass it", () => {
        const after = validateInputSelection(
            multiWorkflow,
            [
                first,
                {
                    label: 'Pipeline "second"',
                    systemConfig: { ...single, requireTemplate: true },
                    templateKnown: true,
                    templateOverrides: { inputFileFilters: { allow: ["*.a", "*.b"] } },
                },
            ],
            files
        );
        expect(after.join(" ")).toMatch(/single input file/);
    });
});

describe("a pipeline that does not require a template", () => {
    it("is resolved on its own list with no template chosen, whatever its templates override", () => {
        const optional = { ...pipelineConfig, requireTemplate: false };
        const r = resolveRestrictions(workflowConfig, [
            {
                systemConfig: optional,
                templateKnown: true,
                candidateTemplateOverrides: [cadOverrides],
            },
        ]);
        expect(r.allow).toEqual(MESH);
        expect(r.templatesResolved).toBe(true);
    });
});

describe("filters pending", () => {
    it("raises no filter refusal while the template lists are unread, and keeps the other checks", () => {
        const constraint = {
            label: 'Pipeline "3D"',
            systemConfig: pipelineConfig,
            templateKnown: false,
            filtersPending: true,
        };
        expect(validateInputSelection(workflowConfig, [constraint], [cadFile])).toEqual([]);
        expect(
            validateInputSelection(workflowConfig, [constraint], [cadFile, stlFile]).join(" ")
        ).toMatch(/single input file|accepts a single/);
    });
});
