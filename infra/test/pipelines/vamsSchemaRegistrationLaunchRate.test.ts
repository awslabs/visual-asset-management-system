/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `launchRate` reaches a registration's custom resource only when a limit is positive:
 *
 *   1. Unset, or 0 for both fields, emits no property and leaves schemaHash exactly as it was.
 *   2. A positive limit emits `launchRateOverride` with the positive fields only and changes schemaHash.
 *   3. Changing a limit changes schemaHash, so the import re-runs and re-asserts it.
 */

import * as cdk from "aws-cdk-lib";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { VamsSchemaRegistration } from "../../lib/nestedStacks/pipelines/constructs/vamsSchemaRegistration-construct";
import { newTestApp } from "../support/testApp";

function writeBundle(): string {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vamsSchemaLaunchRate-"));
    fs.writeFileSync(
        path.join(dir, "pipeline.json"),
        JSON.stringify({
            pipelineId: "p",
            pipelineName: "P",
            executionConfig: { executionType: "Lambda" },
        })
    );
    fs.writeFileSync(
        path.join(dir, "workflow.json"),
        JSON.stringify({ workflowId: "wf-one", workflowName: "W" })
    );
    return dir;
}

function synth(
    dir: string,
    launchRate?: { perAssetPerMinute?: number; perWorkflowPerMinute?: number }
) {
    const app = newTestApp();
    const stack = new cdk.Stack(app, "S", {
        env: { account: "111122223333", region: "us-west-2" },
    });
    new VamsSchemaRegistration(stack, "Reg", {
        importFunctionName: "importer",
        artefactsBucket: s3.Bucket.fromBucketName(stack, "Artefacts", "artefacts-bucket"),
        vamsSchemaDir: dir,
        launchRate,
    });
    const resources = app.synth().getStackByName("S").template.Resources as {
        [key: string]: { Properties?: { [key: string]: unknown } };
    };
    const found = Object.values(resources).filter((r) => r.Properties?.schemaHash !== undefined);
    expect(found).toHaveLength(1);
    return found[0].Properties as { [key: string]: unknown };
}

describe("VamsSchemaRegistration launchRate", () => {
    let dir: string;
    beforeAll(() => {
        dir = writeBundle();
    });
    afterAll(() => fs.rmSync(dir, { recursive: true, force: true }));

    test("unset and all-zero are the same registration as before", () => {
        const none = synth(dir);
        expect(none).not.toHaveProperty("launchRateOverride");
        for (const zero of [{}, { perAssetPerMinute: 0, perWorkflowPerMinute: 0 }]) {
            const props = synth(dir, zero);
            expect(props).not.toHaveProperty("launchRateOverride");
            expect(props.schemaHash).toBe(none.schemaHash);
        }
    });

    test("only the positive fields are sent", () => {
        const props = synth(dir, { perAssetPerMinute: 0, perWorkflowPerMinute: 60 });
        expect(JSON.parse(props.launchRateOverride as string)).toEqual({
            perWorkflowPerMinute: 60,
        });
    });

    test("a limit changes the hash, and so does changing it", () => {
        const none = synth(dir).schemaHash;
        const a = synth(dir, { perAssetPerMinute: 5 }).schemaHash;
        const b = synth(dir, { perAssetPerMinute: 6 }).schemaHash;
        expect(new Set([none, a, b]).size).toBe(3);
    });

    test("removing the limit returns to the unset hash, so the import runs again and removes it", () => {
        expect(synth(dir, { perAssetPerMinute: 5 }).schemaHash).not.toBe(synth(dir).schemaHash);
        expect(synth(dir, { perAssetPerMinute: 0, perWorkflowPerMinute: 0 }).schemaHash).toBe(
            synth(dir).schemaHash
        );
    });
});
