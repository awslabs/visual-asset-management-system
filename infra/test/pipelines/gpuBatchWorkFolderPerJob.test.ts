/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A GPU Batch job's `/tmp` is its own (issue #2167). The Splat Toolbox job unpacks its input,
 * reconstructs cameras and trains under `/tmp`. Mapped to a fixed folder on the instance, that
 * folder kept the previous job's files, and the next job on a warm instance read the earlier
 * job's camera model and failed. A volume with no host path is a new, empty one for every job.
 */

import { Template } from "aws-cdk-lib/assertions";
import * as iam from "aws-cdk-lib/aws-iam";
import { BatchGpuPipelineConstruct } from "../../lib/nestedStacks/pipelines/constructs/batch-gpu-pipeline";
import { SplatToolboxConstruct } from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolbox-construct";
import { makePipelineHarness } from "../support/pipelineConstructHarness";
import { PointCloudLabelingConstruct } from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/pointCloudLabeling-construct";

/** The single job definition's ContainerProperties. */
const containerProperties = (template: Template): any => {
    const jobDefinitions = Object.values(
        template.findResources("AWS::Batch::JobDefinition")
    ) as any[];
    expect(jobDefinitions).toHaveLength(1);
    return jobDefinitions[0].Properties.ContainerProperties;
};

/** The volumes the job mounts at `/tmp`, resolved from the mount points by name. */
const tmpVolumes = (props: any): any[] =>
    (props.MountPoints || [])
        .filter((mount: any) => mount.ContainerPath === "/tmp")
        .map((mount: any) =>
            (props.Volumes || []).find((volume: any) => volume.Name === mount.SourceVolume)
        );

describe("Splat Toolbox job work folder", () => {
    let props: any;
    let template: Template;

    beforeAll(() => {
        const h = makePipelineHarness("SplatWorkFolderStack", (c) => {
            c.app.pipelines.useSplatToolbox.autoRegisterWithVAMS = false;
        });
        // The constructor syncs the pinned upstream sources over the network; mark them synced.
        (SplatToolboxConstruct as any).syncedCommit = SplatToolboxConstruct.GITHUB_REPO_COMMIT_HASH;
        new SplatToolboxConstruct(h.stack, "SplatToolboxPipeline", {
            config: h.config,
            storageResources: h.storage,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
            codeBuildImage: h.codeBuildImage,
        });
        template = Template.fromStack(h.stack);
        props = containerProperties(template);
    });

    test("mounts a volume of the job's own at /tmp, never a folder on the instance", () => {
        const volumes = tmpVolumes(props);
        expect(volumes).toHaveLength(1);
        expect(volumes[0]).toBeDefined();
        expect(volumes[0].Host).toBeUndefined();
    });

    test("no instance start-up script prepares a shared work folder", () => {
        const templates = Object.values(
            template.findResources("AWS::EC2::LaunchTemplate")
        ) as any[];
        expect(templates.length).toBeGreaterThan(0);
        for (const launchTemplate of templates) {
            const userData = launchTemplate.Properties.LaunchTemplateData.UserData;
            const script =
                typeof userData === "string"
                    ? Buffer.from(userData, "base64").toString("utf8")
                    : JSON.stringify(userData ?? "");
            expect(script).not.toContain("/mnt/workspace");
        }
    });
});

describe("GPU Batch construct without the workspace volume", () => {
    test("leaves /tmp to the container instead of mapping the instance's /tmp", () => {
        const h = makePipelineHarness("GpuSharedMemoryOnlyStack");
        const role = (id: string) =>
            new iam.Role(h.stack, id, {
                assumedBy: new iam.ServicePrincipal("ecs-tasks.amazonaws.com"),
            });
        new BatchGpuPipelineConstruct(h.stack, "SharedMemoryOnly", {
            vpc: h.vpc,
            subnets: h.subnets,
            securityGroups: h.securityGroups,
            jobRole: role("JobRole"),
            executionRole: role("ExecutionRole"),
            imageAssetPath: "unused-with-codebuild-image",
            dockerfileName: "Dockerfile",
            codeBuildImage: h.codeBuildImage,
            containerExecutionCommand: ["python", "__main__.py"],
            batchJobDefinitionName: "SharedMemoryOnlyJob",
            enableSharedMemory: true,
        });
        const props = containerProperties(Template.fromStack(h.stack));
        expect(tmpVolumes(props)).toHaveLength(0);
        // The shared memory mount is the one that remains.
        expect(props.MountPoints.map((mount: any) => mount.ContainerPath)).toEqual(["/dev/shm"]);
    });
});

const PCL_BLOCK = {
    enabled: true,
    useCodeBuild: false,
    autoRegisterWithVAMS: false,
    autoRegisterAutoTriggerOnFileUpload: false,
    instanceTypes: ["g5.2xlarge", "g6.2xlarge"],
    maxVCpus: 96,
    maxInputFileBytes: 17179869184,
    weights: {
        existingBucketName: "",
        models: {
            fcaf3d_scannet: {
                key: "models/fcaf3d_scannet/model.pth",
                sha256: "0123456789abcdef".repeat(4),
                versionId: "",
            },
        },
    },
    pretrainedCheckpoints: { allowNonCommercial: false, acceptNonCommercialLicenseTerms: false },
};

/** The Point Cloud Labeling construct alone, on the shared pipeline harness. */
const buildPointCloudLabeling = (id: string): Template => {
    const h = makePipelineHarness(id, (c) => {
        (c.app.pipelines as any).usePointCloudLabeling = PCL_BLOCK;
    });
    new PointCloudLabelingConstruct(h.stack, "PointCloudLabelingPipeline", {
        config: h.config,
        storageResources: h.storage,
        vpc: h.vpc,
        pipelineSubnets: h.subnets,
        pipelineSecurityGroups: h.securityGroups,
        lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        codeBuildImage: h.codeBuildImage,
    });
    return Template.fromStack(h.stack);
};

describe("Point Cloud Labeling job work folder", () => {
    let template: Template;

    beforeAll(() => {
        template = buildPointCloudLabeling("PclWorkFolderStack");
    });

    test("has one job definition and mounts a volume of the job's own at /tmp", () => {
        const props = containerProperties(template);
        const volumes = tmpVolumes(props);
        expect(volumes).toHaveLength(1);
        expect(volumes[0]).toBeDefined();
        expect(volumes[0].Host).toBeUndefined();
    });

    test("no instance start-up script prepares a shared work folder", () => {
        const templates = Object.values(
            template.findResources("AWS::EC2::LaunchTemplate")
        ) as any[];
        expect(templates.length).toBeGreaterThan(0);
        for (const launchTemplate of templates) {
            const userData = launchTemplate.Properties.LaunchTemplateData.UserData;
            const script =
                typeof userData === "string"
                    ? Buffer.from(userData, "base64").toString("utf8")
                    : JSON.stringify(userData ?? "");
            expect(script).not.toContain("/mnt/workspace");
        }
    });
});
