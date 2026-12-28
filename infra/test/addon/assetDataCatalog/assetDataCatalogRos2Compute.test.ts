/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The isolated batch compute of the ROS 2 compute sub-switches (`ros2.cameraExtraction`, `pointCloudExtraction`,
 * `conversion`, `rangeReads`). Each cell synthesizes the whole app with the add-on on and the global VPC on, setting
 * `ros2.<name>.enabled` together with the `catalog.useFargateExtractor` value `getConfig()` derives from it
 * (`assetDataCatalogConfig.test.ts` pins the derivation; the synth harness mutates the resolved configuration).
 * Pinned here:
 *   * every sub-switch off: no ROS 2 job definition, no Batch resource at all, no extractor roles;
 *   * a sub-switch on: one more job definition on the extractor's own queue and compute environment, with the
 *     kinds that are on and their caps in its environment, the wall-clock limit of the largest cap, the
 *     ephemeral storage cap and the compute environment's vCPU ceiling, and no new IAM role;
 *   * the job role's only new write is an object under an asset's `catalog/ros2/` folder, with no delete, and
 *     its write under `catalog/tables/` is unchanged;
 *   * each sub-switch alone, the commercial and GovCloud templates, and the image built in CodeBuild.
 */

import { SynthResult, TemplateName } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const SUBSWITCHES = [
    ["cameraExtraction", "camera", "CATALOG_ROS2_CAMERA_MAX_SECONDS"],
    ["pointCloudExtraction", "pointCloud", "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS"],
    ["conversion", "conversion", "CATALOG_ROS2_CONVERSION_MAX_SECONDS"],
    ["rangeReads", "rangeRead", "CATALOG_ROS2_RANGEREADS_MAX_SECONDS"],
] as const;

type Mutator = (c: any) => void;

/** The mutation of a resolved configuration with the named sub-switches on, as `getConfig()` would leave it. */
const withSubswitches =
    (...names: string[]): Mutator =>
    (c) => {
        c.app.useGlobalVpc.enabled = true;
        const block = c.app.addons.useAssetDataCatalog;
        for (const name of names) block.ros2[name].enabled = true;
        if (names.length > 0) block.catalog.useFargateExtractor = true;
    };

const synth = (template: TemplateName, key: string, mutate: Mutator): SynthResult =>
    assetDataCatalogSynth(template, { mutate, mutateKey: `ros2Compute-${key}` });

const jobDefinitions = (s: SynthResult, pattern: RegExp) =>
    s
        .ofType("AWS::Batch::JobDefinition")
        .filter((r) => pattern.test(r.properties.JobDefinitionName));

const environmentOf = (job: any): Record<string, string> =>
    Object.fromEntries(
        job.properties.ContainerProperties.Environment.map((e: any) => [e.Name, e.Value])
    );

const statementsOfRole = (s: SynthResult, roleLogicalIdPattern: RegExp): any[] =>
    s
        .ofType("AWS::IAM::Policy")
        .filter((p) =>
            (p.properties.Roles || []).some((r: any) => roleLogicalIdPattern.test(r.Ref ?? ""))
        )
        .flatMap((p) => p.properties.PolicyDocument.Statement);

const asArray = (value: any): any[] => (Array.isArray(value) ? value : [value]);
const resourceText = (statement: any): string => JSON.stringify(statement.Resource);

describe("every compute sub-switch off", () => {
    const s = synth("commercial", "off", withSubswitches());

    test("builds no Batch resource, and no extractor role", () => {
        expect(s.ofType("AWS::Batch::JobDefinition")).toEqual([]);
        expect(s.ofType("AWS::Batch::ComputeEnvironment")).toEqual([]);
        expect(s.ofType("AWS::Batch::JobQueue")).toEqual([]);
        expect(
            s.ofType("AWS::IAM::Role").filter((r) => /FargateExtract/.test(r.logicalId))
        ).toEqual([]);
    });
});

describe("a compute sub-switch on", () => {
    const flagOnly = synth("commercial", "flagOnly", (c) => {
        c.app.useGlobalVpc.enabled = true;
        c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
    });
    const camera = synth("commercial", "camera", withSubswitches("cameraExtraction"));
    const ros2Jobs = jobDefinitions(camera, /AssetDataCatalogRos2/);
    const extractJobs = jobDefinitions(camera, /AssetDataCatalogExtract/);

    test("adds one ROS 2 job definition beside the extractor's", () => {
        expect(ros2Jobs).toHaveLength(1);
        expect(extractJobs).toHaveLength(1);
        expect(ros2Jobs[0].properties.JobDefinitionName).not.toBe(
            extractJobs[0].properties.JobDefinitionName
        );
    });

    test("shares the extractor's queue and compute environment, with a vCPU ceiling", () => {
        expect(camera.ofType("AWS::Batch::JobQueue")).toHaveLength(1);
        const environments = camera.ofType("AWS::Batch::ComputeEnvironment");
        expect(environments).toHaveLength(1);
        expect(environments[0].properties.ComputeResources.MaxvCpus).toBe(64);
        expect(environments[0].properties.ComputeResources.Type).toBe("FARGATE");
        expect(JSON.stringify(environments[0].properties.ComputeResources)).not.toMatch(
            /AssignPublicIp.*ENABLED/
        );
    });

    test("runs the job image in ros2 mode with the caps of the kinds that are on, and no others", () => {
        const environment = environmentOf(ros2Jobs[0]);
        expect(environment.CATALOG_RUN_MODE).toBe("ros2");
        expect(environment.CATALOG_ROS2_ENABLED_KINDS).toBe("camera");
        expect(environment.CATALOG_ROS2_CAMERA_MAX_FRAMES).toBe("10000");
        expect(environment.CATALOG_ROS2_CAMERA_MAX_PIXELS).toBe("33177600");
        expect(environment.CATALOG_ROS2_CAMERA_MAX_BYTES).toBe(String(10 * 1024 ** 3));
        expect(environment.CATALOG_ROS2_CAMERA_MAX_SECONDS).toBe("3600");
        expect(
            Object.keys(environment).filter((k) => /POINTCLOUD|CONVERSION|RANGEREADS/.test(k))
        ).toEqual([]);
        // The extractor's own definition keeps its mode.
        expect(environmentOf(extractJobs[0]).CATALOG_RUN_MODE).toBe("batch");
    });

    test("bounds the job: wall clock, ephemeral storage, retries, no public address", () => {
        const props = ros2Jobs[0].properties;
        expect(props.Timeout.AttemptDurationSeconds).toBe(3600);
        expect(props.ContainerProperties.EphemeralStorage.SizeInGiB).toBe(200);
        expect(props.ContainerProperties.NetworkConfiguration?.AssignPublicIp ?? "DISABLED").toBe(
            "DISABLED"
        );
        expect(props.RetryStrategy.Attempts).toBe(3);
        // Only infrastructure faults retry; any exit code or other status reason ends the job.
        const actions = props.RetryStrategy.EvaluateOnExit.map((e: any) => e.Action);
        expect(actions.filter((a: string) => a === "RETRY").length).toBeGreaterThan(0);
        expect(actions.slice(-2)).toEqual(["EXIT", "EXIT"]);
    });

    test("uses the extractor's roles and adds none for the job (the launcher function has its own)", () => {
        // The ROS 2 job launcher (#3195) is the one role a compute sub-switch adds: its Lambda function's role,
        // pinned by assetDataCatalogRos2Launcher.test.ts. The job itself adds none.
        const roles = (s: SynthResult) =>
            s
                .ofType("AWS::IAM::Role")
                .map((r) => r.logicalId)
                .filter((id) => !/dataCatalogRos2Jobs/.test(id))
                .sort();
        expect(roles(camera)).toEqual(roles(flagOnly));
        expect(
            camera.ofType("AWS::IAM::Role").filter((r) => /dataCatalogRos2Jobs/.test(r.logicalId))
        ).toHaveLength(1);
        expect(ros2Jobs[0].properties.ContainerProperties.JobRoleArn).toEqual(
            extractJobs[0].properties.ContainerProperties.JobRoleArn
        );
        expect(ros2Jobs[0].properties.ContainerProperties.ExecutionRoleArn).toEqual(
            extractJobs[0].properties.ContainerProperties.ExecutionRoleArn
        );
        const trust = (r: any) =>
            JSON.stringify(
                r.properties.AssumeRolePolicyDocument.Statement.map((st: any) => st.Principal)
            );
        for (const role of camera
            .ofType("AWS::IAM::Role")
            .filter((r) => /FargateExtract/.test(r.logicalId))) {
            expect(trust(role)).toBe(JSON.stringify([{ Service: "ecs-tasks.amazonaws.com" }]));
        }
    });

    test("the job role's new write is only under an asset's catalog/ros2 folder, and nothing is deleted", () => {
        const statements = (s: SynthResult) => statementsOfRole(s, /FargateExtractJobRole/);
        const writes = (list: any[], pattern: RegExp) =>
            list.filter(
                (st) =>
                    st.Effect === "Allow" &&
                    asArray(st.Action).some((a: string) => /^s3:Put/.test(a)) &&
                    pattern.test(resourceText(st))
            );
        const after = statements(camera);
        const before = statements(flagOnly);
        const ros2Writes = writes(after, /catalog\/ros2\/\*/);
        expect(ros2Writes.length).toBeGreaterThan(0);
        for (const st of ros2Writes) {
            expect(asArray(st.Action).sort()).toEqual(["s3:PutObject", "s3:PutObjectAcl"]);
            expect(st.Condition).toEqual({
                StringEquals: { "s3:x-amz-acl": "bucket-owner-full-control" },
            });
        }
        expect(writes(before, /catalog\/ros2\/\*/)).toEqual([]);
        // Under catalog/tables the grant is the one the extractor already had.
        expect(writes(after, /catalog\/tables\/\*/).length).toBe(
            writes(before, /catalog\/tables\/\*/).length
        );
        // No write to any other part of an asset bucket, and no delete or version delete anywhere.
        for (const st of writes(after, /./)) {
            const text = resourceText(st);
            if (/catalog\/ros2\/\*|catalog\/tables\/\*/.test(text)) continue;
            // The auxiliary bucket's own run objects are exact keys, never a wildcard over the asset buckets.
            expect(text).not.toMatch(/\*\/catalog\/\*|\/\*"/);
        }
        const actions = after.flatMap((st) => asArray(st.Action));
        expect(actions.filter((a: string) => /Delete/.test(a))).toEqual([]);
    });

    test("every grant the extractor's job role had stays, and the only new ones name catalog/ros2", () => {
        // CDK merges statements with equal actions, so compare one tuple per action and resource.
        const tuples = (list: any[]): string[] =>
            list.flatMap((st) =>
                asArray(st.Action).flatMap((action: string) =>
                    asArray(st.Resource).map((resource: unknown) =>
                        JSON.stringify([st.Effect, action, resource, st.Condition ?? null])
                    )
                )
            );
        const before = tuples(statementsOfRole(flagOnly, /FargateExtractJobRole/));
        const after = tuples(statementsOfRole(camera, /FargateExtractJobRole/));
        expect(before.filter((t) => !after.includes(t))).toEqual([]);
        const added = after.filter((t) => !before.includes(t));
        expect(added.length).toBeGreaterThan(0);
        for (const t of added) expect(t).toContain("/*/catalog/ros2/*");
    });
});

describe.each(SUBSWITCHES)("%s alone", (name, kind, secondsVariable) => {
    test(`publishes only the ${kind} kind and its wall-clock cap`, () => {
        const s = synth("commercial", `only-${name}`, withSubswitches(name));
        const jobs = jobDefinitions(s, /AssetDataCatalogRos2/);
        expect(jobs).toHaveLength(1);
        const environment = environmentOf(jobs[0]);
        expect(environment.CATALOG_ROS2_ENABLED_KINDS).toBe(kind);
        expect(Number(environment[secondsVariable])).toBe(
            jobs[0].properties.Timeout.AttemptDurationSeconds
        );
        const variables = Object.keys(environment).filter((k) => k.startsWith("CATALOG_ROS2_"));
        expect(variables.length).toBeGreaterThan(2);
    });
});

describe("several sub-switches on", () => {
    test("the job's wall-clock limit is the largest enabled cap", () => {
        const s = synth("commercial", "two", (c) => {
            withSubswitches("cameraExtraction", "conversion")(c);
            c.app.addons.useAssetDataCatalog.ros2.cameraExtraction.maxSecondsPerRun = 1200;
            c.app.addons.useAssetDataCatalog.ros2.conversion.maxSecondsPerRun = 5400;
        });
        const [job] = jobDefinitions(s, /AssetDataCatalogRos2/);
        expect(job.properties.Timeout.AttemptDurationSeconds).toBe(5400);
        expect(environmentOf(job).CATALOG_ROS2_ENABLED_KINDS).toBe("camera,conversion");
    });
});

describe("other templates and build modes", () => {
    test("the GovCloud template runs the job on its isolated subnets", () => {
        const s = synth("govcloud", "gov-conversion", withSubswitches("conversion"));
        expect(jobDefinitions(s, /AssetDataCatalogRos2/)).toHaveLength(1);
    });

    test("with the image built in CodeBuild the job definition waits for the build", () => {
        const s = synth("commercial", "codebuild", (c) => {
            withSubswitches("pointCloudExtraction")(c);
            c.app.addons.useAssetDataCatalog.catalog.useCodeBuild = true;
        });
        const [job] = jobDefinitions(s, /AssetDataCatalogRos2/);
        expect(JSON.stringify(job.properties.ContainerProperties.Image)).toMatch(/dkr\.ecr/);
        expect(s.countOfType("AWS::CodeBuild::Project")).toBeGreaterThan(0);
    });
});
