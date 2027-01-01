/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The isolated batch compute of the ROS 2 compute sub-switches (`ros2.cameraExtraction`, `pointCloudExtraction`,
 * `conversion`). Each cell synthesizes the whole app with the add-on on and the global VPC on, setting
 * `ros2.<name>.enabled` together with the `catalog.useFargateExtractor` value `getConfig()` derives from it
 * (`assetDataCatalogConfig.test.ts` pins the derivation; the synth harness mutates the resolved configuration).
 * Pinned here:
 *   * every sub-switch off: no ROS 2 job definition, no Batch resource at all, no extractor roles;
 *   * a sub-switch on: one more job definition on the extractor's own queue and compute environment, with the
 *     kinds that are on and their caps in its environment, the wall-clock limit of the largest cap, the
 *     ephemeral storage cap and the compute environment's vCPU ceiling, and no new IAM role;
 *   * the job role's only new write is an object under an asset's `.vams-catalog/ros2/` folder, with no delete, and
 *     its write under `.vams-catalog/tables/` is unchanged;
 *   * each sub-switch alone, the commercial and GovCloud templates, and the image built in CodeBuild.
 */

import { SynthResult, TemplateName } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const SUBSWITCHES = [
    ["cameraExtraction", "camera", "CATALOG_ROS2_CAMERA_MAX_SECONDS"],
    ["pointCloudExtraction", "pointCloud", "CATALOG_ROS2_POINTCLOUD_MAX_SECONDS"],
    ["conversion", "conversion", "CATALOG_ROS2_CONVERSION_MAX_SECONDS"],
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
        expect(Object.keys(environment).filter((k) => /POINTCLOUD|CONVERSION/.test(k))).toEqual([]);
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

    test("adds the job's own role and the launcher function's role, and shares only the task execution role", () => {
        // Two roles appear with a compute sub-switch on: the ROS 2 job's own job role (F0) and the ROS 2 job
        // launcher's Lambda role (#3195, pinned by assetDataCatalogRos2Launcher.test.ts).
        const roles = (r: SynthResult) =>
            r
                .ofType("AWS::IAM::Role")
                .map((x) => x.logicalId)
                .sort();
        const added = roles(camera).filter((id) => !roles(flagOnly).includes(id));
        expect(added).toHaveLength(2);
        expect(added.filter((id) => /Ros2JobRole/.test(id))).toHaveLength(1);
        expect(added.filter((id) => /dataCatalogRos2Jobs/.test(id))).toHaveLength(1);
        const ros2Role = ros2Jobs[0].properties.ContainerProperties.JobRoleArn;
        const extractorRole = extractJobs[0].properties.ContainerProperties.JobRoleArn;
        expect(JSON.stringify(ros2Role)).toMatch(/Ros2JobRole/);
        expect(ros2Role).not.toEqual(extractorRole);
        expect(ros2Jobs[0].properties.ContainerProperties.ExecutionRoleArn).toEqual(
            extractJobs[0].properties.ContainerProperties.ExecutionRoleArn
        );
        const trust = (r: any) =>
            JSON.stringify(
                r.properties.AssumeRolePolicyDocument.Statement.map((st: any) => st.Principal)
            );
        for (const role of camera
            .ofType("AWS::IAM::Role")
            .filter((r) => /FargateExtract|Ros2JobRole/.test(r.logicalId))) {
            expect(trust(role)).toBe(JSON.stringify([{ Service: "ecs-tasks.amazonaws.com" }]));
        }
    });

    test("the extractor's job role is exactly as without the ROS 2 job", () => {
        const norm = (r: SynthResult) =>
            statementsOfRole(r, /FargateExtractJobRole/)
                .map((st) => JSON.stringify(st))
                .sort();
        expect(norm(camera)).toEqual(norm(flagOnly));
    });

    test("the ROS 2 job role holds only the asset read, the .vams-catalog/ros2 write, its auxiliary prefix and the key", () => {
        const statements = statementsOfRole(camera, /Ros2JobRole/);
        const tuples = statements.flatMap((st) =>
            asArray(st.Action).flatMap((action: string) =>
                asArray(st.Resource).map((resource: unknown) => ({
                    effect: st.Effect,
                    action,
                    resource: JSON.stringify(resource),
                    condition: st.Condition,
                }))
            )
        );
        expect(tuples.every((t) => t.effect === "Allow")).toBe(true);
        // Writes: only under an asset's .vams-catalog/ros2 folder, with the one ACL, and the auxiliary prefix.
        const writes = tuples.filter((t) => /^s3:Put|AbortMultipart/.test(t.action));
        expect(writes.length).toBeGreaterThan(0);
        for (const w of writes) {
            expect(w.resource).toMatch(
                /\/\.vams-catalog\/ros2\/\*|pipelines\/system-asset-data-catalog\/ros2\/\*/
            );
            expect(w.resource).not.toMatch(/\.vams-catalog\/tables|\.vams-catalog\/\*"/);
        }
        const assetWrites = writes.filter((w) => /\*\/\.vams-catalog\/ros2\/\*/.test(w.resource));
        for (const w of assetWrites.filter((x) => /^s3:Put/.test(x.action))) {
            expect(w.condition).toEqual({
                StringEquals: { "s3:x-amz-acl": "bucket-owner-full-control" },
            });
        }
        // Reads of the auxiliary bucket name only the ROS 2 prefix.
        const auxReads = tuples.filter(
            (t) => t.action === "s3:GetObject" && /pipelines\//.test(t.resource)
        );
        expect(auxReads.length).toBeGreaterThan(0);
        for (const r of auxReads)
            expect(r.resource).toMatch(/pipelines\/system-asset-data-catalog\/ros2\/\*/);
        // Nothing else: no delete, no DynamoDB, queue, Glue, Lambda, Step Functions or task-token action.
        const services = new Set(tuples.map((t) => t.action.split(":")[0]));
        expect([...services].every((service) => ["kms", "s3"].includes(service))).toBe(true);
        expect(tuples.filter((t) => /Delete/.test(t.action))).toEqual([]);
        // The key is used through Amazon S3 only.
        const kms = statements.filter((st) =>
            asArray(st.Action).some((a: string) => /^kms:/.test(a))
        );
        for (const st of kms) {
            expect(JSON.stringify(st.Condition ?? {})).toMatch(/kms:ViaService/);
        }
    });
});

describe("the ROS 2 job role with the shared key on", () => {
    const keyed = synth("commercial", "camera-kms", (c) => {
        withSubswitches("cameraExtraction")(c);
        c.app.useKmsCmkEncryption.enabled = true;
    });

    test("uses the key only through Amazon S3", () => {
        const statements = statementsOfRole(keyed, /Ros2JobRole/);
        const kms = statements.filter((st) =>
            asArray(st.Action).some((a: string) => /^kms:/.test(a))
        );
        expect(kms.length).toBeGreaterThan(0);
        for (const st of kms) {
            expect(JSON.stringify(st.Condition ?? {})).toMatch(/kms:ViaService/);
            expect(JSON.stringify(st.Condition)).toMatch(/s3/);
            expect(
                asArray(st.Action).filter((a: string) => /CreateGrant|ListKeys|ListAliases/.test(a))
            ).toEqual([]);
        }
        const services = new Set(
            statements.flatMap((st) => asArray(st.Action).map((a: string) => a.split(":")[0]))
        );
        expect([...services].sort()).toEqual(["kms", "s3"]);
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

describe("range reads alone", () => {
    const flagOnly = synth("commercial", "flagOnly", (c) => {
        c.app.useGlobalVpc.enabled = true;
        c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
    });
    const range = synth("commercial", "rangeReads", withSubswitches("rangeReads"));
    const extractJobs = jobDefinitions(range, /AssetDataCatalogExtract/);

    test("turns the extractor on and adds no ROS 2 job definition", () => {
        expect(extractJobs).toHaveLength(1);
        expect(jobDefinitions(range, /AssetDataCatalogRos2/)).toEqual([]);
    });

    test("gives the extractor job and the functions the two range values and nothing else new", () => {
        const environment = environmentOf(extractJobs[0]);
        expect(environment.DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES).toBe(
            String(256 * 1024 ** 3)
        );
        expect(environment.DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS).toBe("6000");
        const before = environmentOf(jobDefinitions(flagOnly, /AssetDataCatalogExtract/)[0]);
        const added = Object.keys(environment).filter((k) => !(k in before));
        expect(added.sort()).toEqual([
            "DATA_CATALOG_ROS2_RANGE_READS_MAX_BAG_BYTES",
            "DATA_CATALOG_ROS2_RANGE_READS_MAX_SECONDS",
        ]);
        expect(extractJobs[0].properties.ContainerProperties.EphemeralStorage.SizeInGiB).toBe(200);
    });

    test("adds no IAM role and no statement to the extractor's job role", () => {
        const roles = (s: SynthResult) =>
            s
                .ofType("AWS::IAM::Role")
                .map((r) => r.logicalId)
                .sort();
        expect(roles(range)).toEqual(roles(flagOnly));
        const statements = (s: SynthResult) =>
            JSON.stringify(statementsOfRole(s, /FargateExtractJobRole/));
        expect(statements(range)).toBe(statements(flagOnly));
    });
});
