/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * AddonBuilder hands the Asset Data Catalog stack the four ApiBuilder2 function names, and builds the
 * stack only with the add-on on. The stack's constructor is wrapped to record its props.
 */

import * as cdk from "aws-cdk-lib";
import { SynthResult, synthTemplate } from "../../support/templateSynth";
import { disableAssetDataCatalog, enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const mockAssetDataCatalogProps: any[] = [];

jest.mock(
    "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogBuilder-nestedStack",
    () => {
        const actual = jest.requireActual(
            "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogBuilder-nestedStack"
        );
        class Recording extends actual.AssetDataCatalogBuilderNestedStack {
            constructor(scope: any, id: string, props: any) {
                super(scope, id, props);
                mockAssetDataCatalogProps.push(props);
            }
        }
        return { ...actual, AssetDataCatalogBuilderNestedStack: Recording };
    }
);

beforeEach(() => {
    mockAssetDataCatalogProps.length = 0;
});

describe("the data catalog stack props", () => {
    test("the data catalog stack receives the four function names", () => {
        synthTemplate("commercial", {
            mutate: enableAssetDataCatalog,
            mutateKey: "assetDataCatalogProps",
            sharedCache: false,
        });
        expect(mockAssetDataCatalogProps).toHaveLength(1);
        const props = mockAssetDataCatalogProps[0];
        for (const key of [
            "executeWorkflowV2FunctionName",
            "importGlobalPipelineWorkflowV2FunctionName",
            "executionAbortFunctionName",
            "executionDetailsFunctionName",
        ]) {
            expect(typeof props[key]).toBe("string");
            expect(props[key].length).toBeGreaterThan(0);
            expect(cdk.Token.isUnresolved(props[key])).toBe(true);
        }
        expect(props.executionAbortFunctionName).not.toBe(props.executionDetailsFunctionName);
    });

    test("the data catalog stack is not built with the add-on off", () => {
        synthTemplate("commercial", {
            mutate: disableAssetDataCatalog,
            mutateKey: "assetDataCatalogPropsOff",
            sharedCache: false,
        });
        expect(mockAssetDataCatalogProps).toHaveLength(0);
    });
});

const addonBuilderDependsOn = (s: SynthResult): string[] => {
    const addon = s
        .ofType("AWS::CloudFormation::Stack")
        .find((r) => r.logicalId.startsWith("AddonBuilder"));
    if (!addon) throw new Error("no AddonBuilder nested stack was synthesized");
    return ([] as string[])
        .concat(addon.raw.DependsOn ?? [])
        .map((d) => d.replace(/[0-9A-F]{8}$/, ""));
};

describe("the stack order", () => {
    test("AddonBuilder deploys after ApiBuilder2 when the add-on is on", () => {
        const s = synthTemplate("commercial", {
            mutate: enableAssetDataCatalog,
            mutateKey: "assetDataCatalogOrderOn",
            sharedCache: false,
        });
        expect(addonBuilderDependsOn(s).some((d) => /^ApiBuilder2/.test(d))).toBe(true);
    });

    test("AddonBuilder keeps its order when the add-on is off (control)", () => {
        const s = synthTemplate("commercial", {
            mutate: disableAssetDataCatalog,
            mutateKey: "assetDataCatalogOrderOff",
            sharedCache: false,
        });
        expect(addonBuilderDependsOn(s).some((d) => /^ApiBuilder2/.test(d))).toBe(false);
    });
});
