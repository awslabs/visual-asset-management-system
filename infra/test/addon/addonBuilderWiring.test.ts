/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The AddonBuilder wiring contract: ApiBuilder2 publishes the names of the functions an add-on launches,
 * aborts and reads executions through, the core stack passes them to AddonBuilder as props, and AddonBuilder
 * deploys after ApiBuilder2 only while an enabled add-on invokes an ApiBuilder2 function by name.
 *
 * No add-on is named here, except that the controls switch the shipped Asset Data Catalog add-on off through its
 * test helper (the commercial template ships it on, and it invokes ApiBuilder2 functions). The flag is forced from a subclass of AddonBuilder so the dependency is exercised
 * before any add-on sets it, and every synth passes `sharedCache: false` because this file mocks a module the
 * synth consults, and its own `mutateKey` so the in-memory cache never answers for a constructor that must run.
 */

import * as cdk from "aws-cdk-lib";
import { ALL_TEMPLATES, SynthResult, synthTemplate } from "../support/templateSynth";
import { disableAssetDataCatalog } from "./assetDataCatalog/support/assetDataCatalogSynth";

const mockAddonBuilderProps: any[] = [];
const mockForceApiBuilder2Functions = { value: false };

jest.mock("../../lib/nestedStacks/addon/addonBuilder-nestedStack", () => {
    const actual = jest.requireActual("../../lib/nestedStacks/addon/addonBuilder-nestedStack");
    class RecordingAddonBuilder extends actual.AddonBuilderNestedStack {
        constructor(parent: any, name: string, props: any) {
            super(parent, name, props);
            mockAddonBuilderProps.push(props);
            if (mockForceApiBuilder2Functions.value) {
                (
                    this as unknown as { invokesVamsSchemaImportFunction: boolean }
                ).invokesVamsSchemaImportFunction = true;
            }
        }
    }
    return { ...actual, AddonBuilderNestedStack: RecordingAddonBuilder };
});

// A full-app synth is ~20 s.
jest.setTimeout(600_000);

beforeEach(() => {
    mockAddonBuilderProps.length = 0;
    mockForceApiBuilder2Functions.value = false;
});

const unhashed = (logicalId: string): string => logicalId.replace(/[0-9A-F]{8}$/, "");

const addonDependsOn = (s: SynthResult): string[] => {
    const addon = s
        .ofType("AWS::CloudFormation::Stack")
        .find((r) => r.logicalId.startsWith("AddonBuilder"));
    if (!addon) throw new Error(`${s.name}: no AddonBuilder nested stack was synthesized`);
    return ([] as string[]).concat(addon.raw.DependsOn ?? []).map(unhashed);
};

describe("the props carry the ApiBuilder2 names", () => {
    test("commercial", () => {
        synthTemplate("commercial", {
            sharedCache: false,
            mutate: () => undefined,
            mutateKey: "wiringProps",
        });
        // Anti-vacuous: the subclass ran.
        expect(mockAddonBuilderProps).toHaveLength(1);
        const props = mockAddonBuilderProps[0];
        const names = [
            props.executeWorkflowV2FunctionName,
            props.importGlobalPipelineWorkflowV2FunctionName,
            props.executionAbortFunctionName,
            props.executionDetailsFunctionName,
        ];
        for (const name of names) expect(cdk.Token.isUnresolved(name)).toBe(true);
        expect(props.executionAbortFunctionName).not.toEqual(props.executionDetailsFunctionName);
        expect(props.executionAbortFunctionName).not.toEqual(props.executeWorkflowV2FunctionName);
        expect("vpceSecurityGroup" in props).toBe(true);
    });
});

describe("a stack that invokes ApiBuilder2 functions deploys after ApiBuilder2", () => {
    test("with the flag forced, AddonBuilder depends on ApiBuilder2", () => {
        mockForceApiBuilder2Functions.value = true;
        const s = synthTemplate("commercial", {
            sharedCache: false,
            mutate: () => undefined,
            mutateKey: "wiringForced",
        });
        expect(addonDependsOn(s).some((d) => /^ApiBuilder2/.test(d))).toBe(true);
    });
});

describe("with every add-on off nothing changes (control)", () => {
    test.each(ALL_TEMPLATES)("%s", (name) => {
        const s = synthTemplate(name, {
            sharedCache: false,
            // The commercial template ships the Asset Data Catalog add-on on, and it does invoke
            // ApiBuilder2 functions, so the control turns it off.
            mutate: disableAssetDataCatalog,
            mutateKey: `wiringOff-${name}`,
        });
        expect(mockAddonBuilderProps).toHaveLength(1);
        expect(addonDependsOn(s).some((d) => /^ApiBuilder2/.test(d))).toBe(false);
    });
});
