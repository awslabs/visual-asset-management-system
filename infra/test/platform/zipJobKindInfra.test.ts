/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The core `core.ZipDownload` job kind (#3342) in the synthesized templates.
 *
 * With app.pipelines.useZipDownloads on, the jobs service may invoke the zip download service (one
 * exact function ARN, no wildcard) and read the asset table by key; with it off the jobs service holds
 * neither grant nor environment. The zip download service writes the jobs table (create and update
 * only) in every cell, and neither function gains any other grant.
 */

import { ALL_TEMPLATES, Resource, SynthResult, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

const JOBS_HANDLER = "handlers.jobs.jobsService.lambda_handler";
const ZIP_HANDLER = "handlers.assets.zipDownloadService.lambda_handler";

const synthOff = (name: any): SynthResult => synthTemplate(name);
const synthOn = (name: any): SynthResult =>
    synthTemplate(name, {
        mutate: (c: any) => {
            c.app.pipelines.useZipDownloads.enabled = true;
            c.app.pipelines.useZipDownloads.computeVcpu = 8;
            c.app.pipelines.useZipDownloads.computeMemoryGiB = 24;
            c.app.useGlobalVpc.enabled = true;
        },
        mutateKey: "zip-job-kind-on",
    });

function functionByHandler(synth: SynthResult, handler: string): Resource {
    const found = synth.where("AWS::Lambda::Function", (r) => r.properties.Handler === handler);
    expect(found).toHaveLength(1);
    return found[0];
}

function envOf(fn: Resource): Record<string, unknown> {
    return fn.properties.Environment?.Variables ?? {};
}

/** Every statement attached to the function's role: default policy and managed overflow policies. */
function statements(synth: SynthResult, fn: Resource): any[] {
    const roleId = (fn.properties.Role?.["Fn::GetAtt"] ?? [])[0];
    return [...synth.ofType("AWS::IAM::Policy"), ...synth.ofType("AWS::IAM::ManagedPolicy")]
        .filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(roleId))
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[]);
}

const actionsOf = (s: any): string[] => ([] as string[]).concat(s.Action);
const resourcesOf = (s: any): any[] => ([] as any[]).concat(s.Resource);

describe.each(ALL_TEMPLATES)("zip job kind, feature on (%s)", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthOn(name);
    });

    test("the jobs service is pointed at the zip service and may invoke exactly it", () => {
        const jobs = functionByHandler(synth, JOBS_HANDLER);
        const env = envOf(jobs);
        expect(env.ZIPDOWNLOADS_ENABLED).toBe("true");
        expect(env.ZIP_DOWNLOAD_SERVICE_FUNCTION_NAME).toBeDefined();
        const invoke = statements(synth, jobs).filter((s) =>
            actionsOf(s).includes("lambda:InvokeFunction")
        );
        expect(invoke).toHaveLength(1);
        expect(actionsOf(invoke[0])).toEqual(["lambda:InvokeFunction"]);
        const resources = resourcesOf(invoke[0]);
        expect(resources).toHaveLength(1);
        expect(SynthResult.flatten(resources[0])).not.toContain("*");
    });

    test("the jobs service reads the asset table by key and holds no other zip grant", () => {
        const jobs = functionByHandler(synth, JOBS_HANDLER);
        const all = statements(synth, jobs);
        const assetRead = all.filter(
            (s) =>
                JSON.stringify(s.Action) === JSON.stringify("dynamodb:GetItem") ||
                JSON.stringify(s.Action) === JSON.stringify(["dynamodb:GetItem"])
        );
        expect(assetRead.length).toBeGreaterThanOrEqual(1);
        // No S3, Step Functions or workflow-execution grant came with the kind.
        for (const s of all) {
            for (const action of actionsOf(s)) {
                expect(action).not.toMatch(/^(s3:(Put|Delete|Abort)|states:|batch:)/);
            }
        }
    });

    test("the zip service writes the jobs table by create and update only", () => {
        const zip = functionByHandler(synth, ZIP_HANDLER);
        const writes = statements(synth, zip).filter((s) => {
            const actions = actionsOf(s);
            return (
                actions.length === 2 &&
                actions.includes("dynamodb:PutItem") &&
                actions.includes("dynamodb:UpdateItem")
            );
        });
        expect(writes).toHaveLength(1);
        expect(actionsOf(writes[0]).sort()).toEqual(["dynamodb:PutItem", "dynamodb:UpdateItem"]);
        expect(resourcesOf(writes[0])).toHaveLength(1);
    });
});

describe.each(ALL_TEMPLATES)("zip job kind, feature off (%s)", (name) => {
    let synth: SynthResult;
    beforeAll(() => {
        synth = synthOff(name);
    });

    test("the jobs service has no zip environment and cannot invoke anything", () => {
        const jobs = functionByHandler(synth, JOBS_HANDLER);
        const env = envOf(jobs);
        expect(env.ZIPDOWNLOADS_ENABLED).toBeUndefined();
        expect(env.ZIP_DOWNLOAD_SERVICE_FUNCTION_NAME).toBeUndefined();
        expect(
            statements(synth, jobs).filter((s) => actionsOf(s).includes("lambda:InvokeFunction"))
        ).toHaveLength(0);
    });

    test("the zip service still writes its job rows (the routes answer 404 while off)", () => {
        const zip = functionByHandler(synth, ZIP_HANDLER);
        expect(statements(synth, zip).some((s) => actionsOf(s).includes("dynamodb:PutItem"))).toBe(
            true
        );
    });
});
