/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Registration of the Native CAD to USD template of the 3D Basic Conversion bundle (issue 2852):
 *
 * - `VamsSchemaRegistration.excludeTemplateFiles` leaves a template out of the upload, the import request
 *   and the schema hash, and leaves every other template as it was;
 * - the 3D Basic construct registers `convert-native-cad-to-usd.json` only with
 *   `app.pipelines.useConversion3dBasic.nvidiaCadConverter.enabled` on, and the seven mesh templates always;
 * - the registration with the switch off is the one a deployment without the feature always had (the
 *   same keys), so an upgrade with the switch off re-runs nothing for this reason.
 */

import * as cdk from "aws-cdk-lib";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Template } from "aws-cdk-lib/assertions";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { VamsSchemaRegistration } from "../../lib/nestedStacks/pipelines/constructs/vamsSchemaRegistration-construct";
import {
    CONVERSION_3D_BASIC_GATED_TEMPLATES,
    Conversion3dBasicConstruct,
    unregisteredConversion3dBasicTemplates,
} from "../../lib/nestedStacks/pipelines/conversion/3dBasic/constructs/conversion3dBasic-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";
import { newTestApp } from "../support/testApp";
import type * as Config from "../../config/config";

/** A synthesized CloudFormation resource, as far as these tests read it. */
interface CfnResource {
    Type: string;
    Properties: { bundleS3Keys?: string; schemaHash?: string; SourceObjectKeys?: unknown };
}

/** A partial switch block, as an older or hand-written configuration holds it. */
type SwitchBlock = {
    nvidiaCadConverter?: Partial<
        Config.Config["app"]["pipelines"]["useConversion3dBasic"]["nvidiaCadConverter"]
    >;
};
const gated = (block: SwitchBlock) =>
    unregisteredConversion3dBasicTemplates(
        block as Config.Config["app"]["pipelines"]["useConversion3dBasic"]
    );

const CAD_TEMPLATE = "convert-native-cad-to-usd.json";
const AUTOCAD_REVIT_TEMPLATE = "convert-autocad-revit-to-usd.json";
const MESH_TEMPLATES = [
    "convert-to-glb.json",
    "convert-to-gltf.json",
    "convert-to-interchange.json",
    "convert-to-obj.json",
    "convert-to-ply.json",
    "convert-to-stl.json",
    "convert-to-usd.json",
];

function writeBundle(templates: string[]): string {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vamsSchemaExclude-"));
    fs.writeFileSync(
        path.join(dir, "pipeline.json"),
        JSON.stringify({ pipelineId: "p", pipelineName: "P" })
    );
    fs.mkdirSync(path.join(dir, "templates"));
    for (const name of templates) {
        fs.writeFileSync(path.join(dir, "templates", name), JSON.stringify({ templateId: name }));
    }
    return dir;
}

interface Registered {
    templates: string[];
    schemaHash: string;
    assetKey: string;
}

function registration(dir: string, exclude?: string[]): Registered {
    const app = newTestApp();
    const stack = new cdk.Stack(app, "S", {
        env: { account: "111122223333", region: "us-west-2" },
    });
    new VamsSchemaRegistration(stack, "Reg", {
        importFunctionName: "importer",
        artefactsBucket: s3.Bucket.fromBucketName(stack, "Artefacts", "artefacts-bucket"),
        vamsSchemaDir: dir,
        resourceOverrides: { lambdaName: "fn" },
        excludeTemplateFiles: exclude,
    });
    const assembly = app.synth();
    const resources = assembly.getStackByName("S").template.Resources as {
        [key: string]: { Properties?: { bundleS3Keys?: string; schemaHash?: string } };
    };
    const properties = Object.values(resources).find(
        (r) => r.Properties?.bundleS3Keys !== undefined
    )!.Properties!;
    const keys = JSON.parse(properties.bundleS3Keys!) as { templates?: string[] };
    // The content hash the BucketDeployment's source asset is named by: it covers only the files the asset
    // keeps, so an excluded template must not be part of it.
    const deployment = Object.values(
        assembly.getStackByName("S").template.Resources as Record<string, CfnResource>
    ).find((r) => r.Type === "Custom::CDKBucketDeployment")!;
    const assetKey = JSON.stringify(deployment.Properties.SourceObjectKeys);
    return {
        templates: (keys.templates ?? []).map((key) => path.basename(key)),
        schemaHash: properties.schemaHash!,
        assetKey,
    };
}

describe("VamsSchemaRegistration.excludeTemplateFiles", () => {
    const dirs: string[] = [];
    const bundle = (templates: string[]) => {
        const dir = writeBundle(templates);
        dirs.push(dir);
        return dir;
    };
    afterAll(() => {
        for (const dir of dirs) fs.rmSync(dir, { recursive: true, force: true });
    });

    test("an excluded template is neither uploaded nor named in the import request", () => {
        const result = registration(bundle(["a.json", "b.json"]), ["b.json"]);
        expect(result.templates).toEqual(["a.json"]);
        expect(result.assetKey).toBe(registration(bundle(["a.json"])).assetKey);
        expect(result.assetKey).not.toBe(registration(bundle(["a.json", "b.json"])).assetKey);
    });

    test("no exclusion, or an empty list, registers every template as before", () => {
        const dir = bundle(["a.json", "b.json"]);
        for (const exclude of [undefined, []]) {
            const result = registration(dir, exclude);
            expect(result.templates).toEqual(["a.json", "b.json"]);
        }
        expect(registration(dir).schemaHash).toBe(registration(dir, []).schemaHash);
    });

    test("excluding a template changes the schema hash, so the registration runs again", () => {
        const dir = bundle(["a.json", "b.json"]);
        expect(registration(dir, ["b.json"]).schemaHash).not.toBe(registration(dir).schemaHash);
    });

    test("a bundle without the excluded file registers like the same bundle with it excluded", () => {
        const withBoth = registration(bundle(["a.json", "b.json"]), ["b.json"]);
        const alone = registration(bundle(["a.json"]));
        expect(withBoth.schemaHash).toBe(alone.schemaHash);
    });

    test.each(["../a.json", "dir/a.json", "a.txt", ""])("the entry %p is refused", (name) => {
        expect(() => registration(bundle(["a.json"]), [name])).toThrow(/excludeTemplateFiles/);
    });
});

function synthBundle(id: string, native: boolean, autoCadRevit = false): Registered {
    const h = makePipelineHarness(id, (c) => {
        const block = c.app.pipelines.useConversion3dBasic;
        block.enabled = true;
        block.autoRegisterWithVAMS = true;
        block.enableStepInput = false;
        block.batchTier = { enabled: true, maxMemoryGiB: 120 };
        block.nvidiaCadConverter = {
            enabled: native,
            enableAutoCadRevitInput: autoCadRevit,
            cpuOnlyWithLicense: false,
            useCodeBuild: false,
            instanceTypes: ["g5.4xlarge"],
        };
    });
    const construct = new Conversion3dBasicConstruct(h.stack, "Conversion3dBasicPipeline", {
        config: h.config,
        storageResources: h.storage,
        vpc: h.vpc,
        pipelineSubnets: h.subnets,
        pipelineSecurityGroups: h.securityGroups,
        lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
    });
    const template = Template.fromStack(construct);
    const all = Object.values(template.toJSON().Resources as Record<string, CfnResource>).filter(
        (r) => r.Properties?.bundleS3Keys !== undefined
    );
    expect(all).toHaveLength(1);
    const properties = all[0].Properties;
    const keys = JSON.parse(properties.bundleS3Keys ?? "{}") as { templates?: string[] };
    return {
        templates: (keys.templates ?? []).map((key) => path.basename(key)),
        schemaHash: properties.schemaHash ?? "",
        assetKey: "",
    };
}

describe("the 3D Basic bundle registers the CAD template only with nvidiaCadConverter.enabled", () => {
    const off = synthBundle("t2852tplOff", false);
    const on = synthBundle("t2852tplOn", true);
    const both = synthBundle("t2852tplBoth", true, true);

    test("with the switch off the seven mesh templates are registered and the CAD template is not", () => {
        expect(off.templates).toEqual(MESH_TEMPLATES);
    });

    test("with the switch on the CAD template is registered beside them", () => {
        expect(on.templates).toEqual([...MESH_TEMPLATES, CAD_TEMPLATE].sort());
    });

    test("the two registrations differ, so turning the switch on registers the template", () => {
        expect(on.schemaHash).not.toBe(off.schemaHash);
    });

    test("with nvidiaCadConverter.enableAutoCadRevitInput on as well the AutoCAD and Revit template is registered too", () => {
        expect(both.templates).toEqual(
            [...MESH_TEMPLATES, CAD_TEMPLATE, AUTOCAD_REVIT_TEMPLATE].sort()
        );
        expect(both.schemaHash).not.toBe(on.schemaHash);
    });

    test("the AutoCAD and Revit switch alone registers nothing: the config refuses it, the gate repeats it", () => {
        expect(
            gated({
                nvidiaCadConverter: { enabled: false, enableAutoCadRevitInput: true },
            })
        ).toEqual([CAD_TEMPLATE, AUTOCAD_REVIT_TEMPLATE]);
    });

    test("every template file of the bundle is either a mesh template or a gated one", () => {
        const dir = path.join(
            __dirname,
            "..",
            "..",
            "..",
            "backendPipelines",
            "conversion",
            "3dBasic",
            "vamsSchema",
            "templates"
        );
        const files = fs
            .readdirSync(dir)
            .filter((name) => name.endsWith(".json"))
            .sort();
        expect(files).toEqual(
            [...MESH_TEMPLATES, ...CONVERSION_3D_BASIC_GATED_TEMPLATES.map((t) => t.file)].sort()
        );
    });
});

describe("unregisteredConversion3dBasicTemplates", () => {
    test("names each CAD template whose switches are not both on, and nothing when they are", () => {
        const names = [CAD_TEMPLATE, AUTOCAD_REVIT_TEMPLATE];
        expect(gated({ nvidiaCadConverter: { enabled: false } })).toEqual(names);
        expect(gated({})).toEqual(names);
        expect(gated({ nvidiaCadConverter: { enabled: true } })).toEqual([AUTOCAD_REVIT_TEMPLATE]);
        expect(
            gated({
                nvidiaCadConverter: { enabled: true, enableAutoCadRevitInput: true },
            })
        ).toEqual([]);
    });
});
