/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Whole-app synth matrix of the 3D Basic Conversion native CAD resources (issue 2852), with the
 * AwsSolutions rule pack applied: the commercial default (nothing emitted), native CAD on with the image
 * built on the host and in AWS CodeBuild, on GPU instances (the default) and CPU-only, with and without AutoCAD and Revit input, the hardened cell
 * (customer managed key, global VPC for all Lambdas), and the GovCloud and EU Sovereign templates. The
 * CAD job definition is X86_64 on Fargate and an NVIDIA GPU job on EC2, and no cell carries a cdk-nag error from the
 * conversion pipeline.
 */

import { synthTemplate, TemplateName } from "../support/templateSynth";

const nativeOn =
    (
        options: { codeBuild: boolean; autoCadRevit: boolean; cpuOnly?: boolean },
        extra?: (c: any) => void
    ) =>
    (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        const block = c.app.pipelines.useConversion3dBasic;
        block.enabled = true;
        block.autoRegisterWithVAMS = true;
        block.batchTier = { enabled: true, maxMemoryGiB: 120 };
        // The template's own instance list is kept, so each cell synthesizes what that template ships.
        block.nvidiaCadConverter = {
            enabled: true,
            enableAutoCadRevitInput: options.autoCadRevit,
            cpuOnlyWithLicense: options.cpuOnly === true,
            useCodeBuild: options.codeBuild,
            instanceTypes: block.nvidiaCadConverter.instanceTypes,
        };
        extra?.(c);
    };

const cells: Array<[string, TemplateName, string, (c: any) => void, boolean, boolean, boolean]> = [
    [
        "commercial default (native CAD off)",
        "commercial",
        "t2852-default",
        (c: any) => c,
        false,
        false,
        false,
    ],
    [
        "minimal: 3D Basic on without the Batch tier, native CAD off",
        "commercial",
        "t2852-minimal",
        (c: any) => {
            const block = c.app.pipelines.useConversion3dBasic;
            block.enabled = true;
            block.autoRegisterWithVAMS = true;
        },
        false,
        false,
        false,
    ],
    [
        "native CAD switched off again: Batch tier on, no CAD resources",
        "commercial",
        "t2852-switched-off",
        (c: any) => {
            c.app.useGlobalVpc.enabled = true;
            const block = c.app.pipelines.useConversion3dBasic;
            block.enabled = true;
            block.autoRegisterWithVAMS = true;
            block.batchTier = { enabled: true, maxMemoryGiB: 120 };
            block.nvidiaCadConverter = {
                enabled: false,
                enableAutoCadRevitInput: false,
                cpuOnlyWithLicense: false,
                useCodeBuild: false,
            };
        },
        false,
        false,
        false,
    ],
    [
        "commercial, native CAD on, host build",
        "commercial",
        "t2852-host",
        nativeOn({ codeBuild: false, autoCadRevit: false }),
        true,
        false,
        false,
    ],
    [
        "commercial, native CAD on, host build, CPU-only with a licence",
        "commercial",
        "t2852-host-cpu",
        nativeOn({ codeBuild: false, autoCadRevit: false, cpuOnly: true }),
        true,
        false,
        true,
    ],
    [
        "commercial, native CAD on, CodeBuild",
        "commercial",
        "t2852-cb",
        nativeOn({ codeBuild: true, autoCadRevit: false }),
        true,
        true,
        false,
    ],
    [
        "commercial, native CAD on, CodeBuild, CPU-only with a licence",
        "commercial",
        "t2852-cb-cpu",
        nativeOn({ codeBuild: true, autoCadRevit: false, cpuOnly: true }),
        true,
        true,
        true,
    ],
    [
        "commercial, native CAD plus AutoCAD and Revit, CodeBuild",
        "commercial",
        "t2852-cb-ar",
        nativeOn({ codeBuild: true, autoCadRevit: true }),
        true,
        true,
        false,
    ],
    [
        "hardened: KMS key, global VPC for all Lambdas, CodeBuild",
        "commercial",
        "t2852-hardened",
        nativeOn({ codeBuild: true, autoCadRevit: true }, (c) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
        }),
        true,
        true,
        false,
    ],
    [
        "hardened: KMS key, global VPC for all Lambdas, CodeBuild, CPU-only with a licence",
        "commercial",
        "t2852-hardened-cpu",
        nativeOn({ codeBuild: true, autoCadRevit: true, cpuOnly: true }, (c) => {
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
        }),
        true,
        true,
        true,
    ],
    [
        "GovCloud, native CAD on, CodeBuild",
        "govcloud",
        "t2852-gov",
        nativeOn({ codeBuild: true, autoCadRevit: false }),
        true,
        true,
        false,
    ],
    [
        "GovCloud, native CAD on, CodeBuild, CPU-only with a licence",
        "govcloud",
        "t2852-gov-cpu",
        nativeOn({ codeBuild: true, autoCadRevit: false, cpuOnly: true }),
        true,
        true,
        true,
    ],
    [
        "EU Sovereign, native CAD on, host build",
        "eusovereign",
        "t2852-eusc",
        nativeOn({ codeBuild: false, autoCadRevit: false }),
        true,
        false,
        false,
    ],
    [
        "EU Sovereign, native CAD on, host build, CPU-only with a licence",
        "eusovereign",
        "t2852-eusc-cpu",
        nativeOn({ codeBuild: false, autoCadRevit: false, cpuOnly: true }),
        true,
        false,
        true,
    ],
    [
        "GovCloud, native CAD plus AutoCAD and Revit, host build",
        "govcloud",
        "t2852-gov-ar",
        nativeOn({ codeBuild: false, autoCadRevit: true }),
        true,
        false,
        false,
    ],
    [
        "commercial, native CAD plus AutoCAD and Revit, CPU-only with a licence",
        "commercial",
        "t2852-ar-cpu",
        nativeOn({ codeBuild: false, autoCadRevit: true, cpuOnly: true }),
        true,
        false,
        true,
    ],
    [
        "EU Sovereign, native CAD plus AutoCAD and Revit, CodeBuild",
        "eusovereign",
        "t2852-eusc-ar",
        nativeOn({ codeBuild: true, autoCadRevit: true }),
        true,
        true,
        false,
    ],
];

describe("3D Basic Conversion native CAD synth matrix", () => {
    test.each(cells)("%s", (_label, template, key, mutate, expectCad, expectCodeBuild, cpuOnly) => {
        const synth = synthTemplate(template, { mutate, mutateKey: key, nag: true });
        // The GovCloud and EU Sovereign templates carry a finding of their own in the Cognito user pool
        // (AwsSolutions-COG8), unrelated to this pipeline; every cell must have none from the conversion
        // pipeline, and the commercial cells none at all.
        const errors = synth.errors
            .filter(
                (e) =>
                    template === "commercial" ||
                    /Conversion3dBasic|NativeCad|conv3dbasiccad/.test(e.path)
            )
            .map((e) => `${e.path}: ${e.message}`.slice(0, 160));
        expect(errors).toEqual([]);

        const cadJobs = synth
            .ofType("AWS::Batch::JobDefinition")
            .filter((r) => /Conversion3dBasic.*NativeCad/.test(r.logicalId));
        expect(cadJobs.length).toBe(expectCad ? 1 : 0);
        for (const job of cadJobs) {
            if (cpuOnly) {
                expect(job.properties.PlatformCapabilities).toEqual(["FARGATE"]);
                expect(job.properties.ContainerProperties.RuntimePlatform.CpuArchitecture).toBe(
                    "X86_64"
                );
            } else {
                // The default: an EC2 job that asks for a GPU, on a compute environment of GPU instances.
                expect(job.properties.PlatformCapabilities).toBeUndefined();
                expect(job.properties.ContainerProperties.ResourceRequirements).toEqual(
                    expect.arrayContaining([{ Type: "GPU", Value: "1" }])
                );
            }
        }
        const gpuEnvironments = synth
            .ofType("AWS::Batch::ComputeEnvironment")
            .filter((r) => r.properties.ComputeResources.Type === "EC2");
        expect(gpuEnvironments.length).toBe(expectCad && !cpuOnly ? 1 : 0);
        for (const environment of gpuEnvironments) {
            expect(environment.properties.ComputeResources.MinvCpus).toBe(0);
            for (const type of environment.properties.ComputeResources.InstanceTypes) {
                expect(type).toMatch(/^g[56]\./);
            }
            if (template !== "commercial") {
                // AWS GovCloud (US-West) offers no G5 instances; the restricted templates ship g6 only.
                expect(environment.properties.ComputeResources.InstanceTypes).toEqual([
                    "g6.4xlarge",
                    "g6.8xlarge",
                    "g6.16xlarge",
                ]);
            }
        }
        const builds = synth
            .ofType("AWS::CodeBuild::Project")
            .filter((r) => /Conversion3dBasic.*NativeCad/.test(r.logicalId));
        expect(builds.length).toBe(expectCodeBuild ? 1 : 0);
    });

    test("the hardened cell encrypts the image repository with the deployment key", () => {
        const [, template, key, mutate] = cells.find((cell) => cell[2] === "t2852-hardened")!;
        const synth = synthTemplate(template, { mutate, mutateKey: key, nag: true });
        const repositories = synth
            .ofType("AWS::ECR::Repository")
            .filter((r) => /Conversion3dBasic.*NativeCad/.test(r.logicalId));
        expect(repositories).toHaveLength(1);
        expect(repositories[0].properties.EncryptionConfiguration.EncryptionType).toBe("KMS");
        expect(repositories[0].properties.RepositoryName).toMatch(/conv3dbasiccad-kms$/);
    });
});
