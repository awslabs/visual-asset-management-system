/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `triggerExclusions` reaches the registration's custom resource only for the workflow a lane entry names:
 *
 *   1. With no entry, the properties and schemaHash are exactly what they were, so no deployed
 *      registration re-runs because of this feature.
 *   2. An entry that names this registration's workflow adds one `triggerExclusionOverrides` property
 *      holding only that workflow's ids, and changes schemaHash.
 *   3. An entry for another workflow changes nothing here.
 *   4. A feature that is off sends an empty list, which differs from no entry (it removes the exclusion).
 */

import * as cdk from "aws-cdk-lib";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { VamsSchemaRegistration } from "../../lib/nestedStacks/pipelines/constructs/vamsSchemaRegistration-construct";
import { newTestApp } from "../support/testApp";

function writeBundle(): string {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "vamsSchemaTriggerExclusions-"));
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
        JSON.stringify({
            workflowId: "wf-one",
            workflowName: "W",
            triggers: [{ triggerType: "fileUpload" }],
        })
    );
    return dir;
}

function synth(
    dir: string,
    triggerExclusions?: { [workflowId: string]: string[] },
    idOverrides?: { [key: string]: string }
) {
    const app = newTestApp();
    const stack = new cdk.Stack(app, "S", {
        env: { account: "111122223333", region: "us-west-2" },
    });
    new VamsSchemaRegistration(stack, "Reg", {
        importFunctionName: "importer",
        artefactsBucket: s3.Bucket.fromBucketName(stack, "Artefacts", "artefacts-bucket"),
        vamsSchemaDir: dir,
        triggerExclusions,
        idOverrides,
    });
    const resources = app.synth().getStackByName("S").template.Resources as {
        [key: string]: { Properties?: { [key: string]: unknown } };
    };
    const found = Object.values(resources).filter((r) => r.Properties?.schemaHash !== undefined);
    expect(found).toHaveLength(1);
    return found[0].Properties as { [key: string]: unknown };
}

describe("VamsSchemaRegistration triggerExclusions", () => {
    let dir: string;
    beforeAll(() => {
        dir = writeBundle();
    });
    afterAll(() => fs.rmSync(dir, { recursive: true, force: true }));

    test("no entry: no property and the same hash as an entry for another workflow", () => {
        const none = synth(dir, {});
        expect(none).not.toHaveProperty("triggerExclusionOverrides");
        const other = synth(dir, { "wf-elsewhere": ["testCapA"] });
        expect(other).not.toHaveProperty("triggerExclusionOverrides");
        expect(other.schemaHash).toBe(none.schemaHash);
    });

    test("an entry naming this workflow sends only its own ids and changes the hash", () => {
        const none = synth(dir, {});
        const named = synth(dir, { "wf-one": ["testCapA"], "wf-elsewhere": ["testCapB"] });
        expect(JSON.parse(named.triggerExclusionOverrides as string)).toEqual({
            "wf-one": ["testCapA"],
        });
        expect(named.schemaHash).not.toBe(none.schemaHash);
    });

    test("the workflow id follows an id override", () => {
        const named = synth(dir, { "wf-renamed": ["testCapA"] }, { workflowId: "wf-renamed" });
        expect(JSON.parse(named.triggerExclusionOverrides as string)).toEqual({
            "wf-renamed": ["testCapA"],
        });
    });

    test("an empty list (feature off) is sent and differs from no entry", () => {
        const none = synth(dir, {});
        const off = synth(dir, { "wf-one": [] });
        expect(JSON.parse(off.triggerExclusionOverrides as string)).toEqual({ "wf-one": [] });
        expect(off.schemaHash).not.toBe(none.schemaHash);
        expect(off.schemaHash).not.toBe(synth(dir, { "wf-one": ["testCapA"] }).schemaHash);
    });

    test("a bundle with no workflow file falls back to the pipeline id", () => {
        const pipelineOnly = fs.mkdtempSync(
            path.join(os.tmpdir(), "vamsSchemaTriggerExclusionsP-")
        );
        fs.writeFileSync(
            path.join(pipelineOnly, "pipeline.json"),
            JSON.stringify({
                pipelineId: "solo",
                pipelineName: "P",
                executionConfig: { executionType: "Lambda" },
            })
        );
        const named = synth(pipelineOnly, { solo: ["testCapA"] });
        expect(JSON.parse(named.triggerExclusionOverrides as string)).toEqual({
            solo: ["testCapA"],
        });
        fs.rmSync(pipelineOnly, { recursive: true, force: true });
    });
});
