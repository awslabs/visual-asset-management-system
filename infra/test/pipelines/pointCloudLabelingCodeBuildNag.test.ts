/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The CodeBuild image build of Point Cloud Labeling, and the whole pipeline under CDK Nag. The
 * construct is synthesized on the shared harness together with its CodeBuild construct, so the job
 * definition names the tag the build pushes.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import { AwsSolutionsChecks } from "cdk-nag";
import { PointCloudLabelingConstruct } from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/pointCloudLabeling-construct";
import {
    PointCloudLabelingCodeBuildConstruct,
    POINT_CLOUD_LABELING_BUILD_MAX_JOBS,
} from "../../lib/nestedStacks/pipelines/analysis/pointCloudLabeling/constructs/pointCloudLabelingCodeBuild-construct";
import { MAX_IMAGE_REFERENCE_LENGTH, IMAGE_TAG_LENGTH } from "../../lib/helper/containerImageTag";
import { makePipelineHarness } from "../support/pipelineConstructHarness";

const block = {
    enabled: true,
    useCodeBuild: true,
    autoRegisterWithVAMS: true,
    autoRegisterAutoTriggerOnFileUpload: false,
    instanceTypes: ["g6e.xlarge", "g5.2xlarge"],
    maxVCpus: 192,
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

const buildStack = (id: string, withNag: boolean) => {
    const h = makePipelineHarness(id, (c) => {
        (c.app.pipelines as any).usePointCloudLabeling = block;
    });
    const codeBuild = new PointCloudLabelingCodeBuildConstruct(
        h.stack,
        "PointCloudLabelingCodeBuild",
        {
            config: h.config,
            vpc: h.vpc,
            pipelineSubnets: h.subnets,
            pipelineSecurityGroups: h.securityGroups,
            kmsKey: h.kmsKey,
        }
    );
    new PointCloudLabelingConstruct(h.stack, "PointCloudLabelingPipeline", {
        config: h.config,
        storageResources: h.storage,
        vpc: h.vpc,
        pipelineSubnets: h.subnets,
        pipelineSecurityGroups: h.securityGroups,
        lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
        codeBuildImage: {
            repository: codeBuild.pointCloudLabelingRepo.repository,
            tag: codeBuild.pointCloudLabelingRepo.imageTag,
        },
    });
    if (withNag) {
        cdk.Aspects.of(h.stack).add(new AwsSolutionsChecks({ verbose: true }));
    }
    return { h, codeBuild };
};

describe("Point Cloud Labeling CodeBuild", () => {
    let template: Template;
    let imageTag: string;

    beforeAll(() => {
        const built = buildStack("PclCodeBuildStack", false);
        imageTag = built.codeBuild.pointCloudLabelingRepo.imageTag;
        template = Template.fromStack(built.h.stack);
    });

    const single = (type: string): any => {
        const found = Object.values(template.findResources(type)) as any[];
        expect(found).toHaveLength(1);
        return found[0];
    };

    test("the project is X_LARGE, privileged, five hours, with Docker layer caching", () => {
        const project = single("AWS::CodeBuild::Project").Properties;
        expect(project.Environment.ComputeType).toBe("BUILD_GENERAL1_XLARGE");
        expect(project.Environment.PrivilegedMode).toBe(true);
        expect(project.TimeoutInMinutes).toBe(300);
        expect(project.Cache.Modes).toEqual(
            expect.arrayContaining(["LOCAL_DOCKER_LAYER_CACHE", "LOCAL_CUSTOM_CACHE"])
        );
    });

    test("the build receives the content tag, the repository and the compiler job count", () => {
        const variables = single("AWS::CodeBuild::Project").Properties.Environment
            .EnvironmentVariables as Array<{ Name: string; Value: unknown }>;
        const byName = Object.fromEntries(variables.map((v) => [v.Name, v.Value]));
        expect(byName.IMAGE_TAG).toBe(imageTag);
        expect(byName.MAX_JOBS).toBe(POINT_CLOUD_LABELING_BUILD_MAX_JOBS);
        expect(byName.ECR_REPO_URI).toBeDefined();
    });

    test("the job definition names the tag the build pushes", () => {
        const image = single("AWS::Batch::JobDefinition").Properties.ContainerProperties.Image;
        expect(JSON.stringify(image)).toContain(imageTag);
        expect(imageTag).toHaveLength(IMAGE_TAG_LENGTH);
    });

    test("the repository has a short explicit name, encrypted with the key, and is scanned", () => {
        const repository = single("AWS::ECR::Repository").Properties;
        expect(repository.RepositoryName).toMatch(/-pcl-kms$/);
        expect(repository.EncryptionConfiguration.EncryptionType).toBe("KMS");
        expect(repository.ImageScanningConfiguration.ScanOnPush).toBe(true);
        // Host (up to 51) + name + ':' + tag must stay inside the 255-character image reference cap.
        const budget = 51 + repository.RepositoryName.length + 1 + IMAGE_TAG_LENGTH;
        expect(budget).toBeLessThan(MAX_IMAGE_REFERENCE_LENGTH);
    });

    test("the project role pushes to the one repository and holds no other ECR write", () => {
        const statements = (Object.values(template.findResources("AWS::IAM::Policy")) as any[])
            .filter((p) => JSON.stringify(p.Properties.Roles).includes("CodeBuild"))
            .flatMap((p) => p.Properties.PolicyDocument.Statement as any[]);
        const ecr = statements.filter((s) =>
            (Array.isArray(s.Action) ? s.Action : [s.Action]).some((a: string) =>
                a.startsWith("ecr:")
            )
        );
        expect(ecr.length).toBeGreaterThan(0);
        for (const statement of ecr) {
            const actions: string[] = Array.isArray(statement.Action)
                ? statement.Action
                : [statement.Action];
            if (statement.Resource === "*") {
                expect(actions).toEqual(["ecr:GetAuthorizationToken"]);
            }
        }
    });

    test("the build is started by the shared trigger handler", () => {
        const triggers = (
            Object.values(template.findResources("AWS::Lambda::Function")) as any[]
        ).filter((f) => f.Properties.Handler === "index.handler" && f.Properties.Code.ZipFile);
        expect(triggers.length).toBeGreaterThan(0);
        expect(triggers[0].Properties.Code.ZipFile).toContain("start_build");
    });
});

describe("Point Cloud Labeling under CDK Nag", () => {
    test("the pipeline and its CodeBuild construct raise no error", () => {
        const { h } = buildStack("PclNagStack", true);
        Template.fromStack(h.stack);
        const errors = Annotations.fromStack(h.stack)
            .findError("*", Match.stringLikeRegexp("AwsSolutions-"))
            .filter((e) => /PointCloudLabeling/.test(e.id))
            // The core stack suppresses the Lambda runtime rule for every function and the
            // framework roles of the schema registration provider (see core-stack.ts and
            // suppressCdkNagLambdaFrameworkResources), which this harness stack does not run.
            .filter((e) => !/AwsSolutions-L1/.test(JSON.stringify(e.entry.data)))
            .filter((e) => !/framework-onEvent/.test(e.id))
            .map((e) => `${e.id}: ${JSON.stringify(e.entry.data)}`.slice(0, 300));
        expect(errors).toEqual([]);
    });
});
