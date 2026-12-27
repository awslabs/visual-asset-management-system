/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2024 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { storageResources } from "../../../../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { NestedStack } from "aws-cdk-lib";
import { Gr00tCommonConstruct } from "./constructs/gr00tCommon-construct";
import {
    Gr00tFinetuneConstruct,
    GR00T_FINETUNE_MODELS,
} from "./constructs/gr00tFinetune-construct";
import { Gr00tCodeBuildConstruct } from "./constructs/gr00tCodeBuild-construct";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../../../../config/config";

export interface Gr00tBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    pipelineSubnets: ec2.ISubnet[];
    pipelineSecurityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    importGlobalPipelineWorkflowV2FunctionName: string;
}

/**
 * Default input properties
 */
const defaultProps: Partial<Gr00tBuilderNestedStackProps> = {};

/**
 * Gr00tBuilderNestedStack
 *
 * Nested stack entry point for NVIDIA Gr00t fine-tuning pipeline.
 * Creates shared resources (S3 model cache, EFS) via Gr00tCommonConstruct,
 * then conditionally creates one fine-tuning construct per enabled model.
 *
 * Current model types:
 * - Finetune GR00T-N1.7-3B (gr00tN1_7_3B, construct Gr00tFinetuneN17)
 * - Finetune GR00T-N1.5-3B (gr00tN1_5_3B, construct Gr00tFinetune; deprecated in v2.8.0)
 *
 * Future model types (will be added here):
 * - Inference / Deployment pipelines for trained checkpoints
 */
export class Gr00tBuilderNestedStack extends NestedStack {
    public pipelineGr00tFinetuneVamsLambdaFunctionName = "";
    public pipelineGr00tFinetuneN17VamsLambdaFunctionName = "";

    constructor(parent: Construct, name: string, props: Gr00tBuilderNestedStackProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        // Create shared Gr00t resources (S3 model cache bucket, EFS filesystem)
        const gr00tCommon = new Gr00tCommonConstruct(this, "Gr00tCommon", {
            config: props.config,
            vpc: props.vpc,
            subnets: props.pipelineSubnets,
            securityGroups: props.pipelineSecurityGroups,
            storageResources: props.storageResources,
        });

        // Conditionally create CodeBuild construct for container image builds
        const gr00tConfig = props.config.app.pipelines.useNvidiaGr00t;
        let codeBuildConstruct: Gr00tCodeBuildConstruct | undefined;
        if (gr00tConfig.useCodeBuild) {
            codeBuildConstruct = new Gr00tCodeBuildConstruct(this, "Gr00tCodeBuild", {
                config: props.config,
                modelCacheBucket: gr00tCommon.modelCacheBucket,
                vpc: props.vpc,
                pipelineSubnets: props.pipelineSubnets,
                pipelineSecurityGroups: props.pipelineSecurityGroups,
                kmsKey: props.storageResources.encryption.kmsKey,
            });
        }

        // What every fine-tune model's construct shares: the network, the Lambda layer, the registration function
        // and the common model cache bucket and EFS file system.
        const finetuneProps = {
            config: props.config,
            storageResources: props.storageResources,
            vpc: props.vpc,
            pipelineSubnets: props.pipelineSubnets,
            pipelineSecurityGroups: props.pipelineSecurityGroups,
            lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
            importGlobalPipelineWorkflowV2FunctionName:
                props.importGlobalPipelineWorkflowV2FunctionName,
            modelCacheBucket: gr00tCommon.modelCacheBucket,
            efsFileSystem: gr00tCommon.efsFileSystem,
            efsSecurityGroup: gr00tCommon.efsSecurityGroup,
        };

        // Create Fine-Tuning pipeline (conditional on gr00tN1_5_3B.enabled). Construct id unchanged since before the
        // N1.7 model existed, so an N1.5 deployment keeps every logical id.
        if (gr00tConfig.modelsFinetune.gr00tN1_5_3B?.enabled) {
            // GR00T N1.5 is deprecated in v2.8.0 (getConfig() logs GR00T_N1_5_DEPRECATION_WARNING too).
            cdk.Annotations.of(this).addWarningV2(
                "vams:gr00tN1_5_3BDeprecated",
                Config.GR00T_N1_5_DEPRECATION_WARNING
            );
            const gr00tFinetune = new Gr00tFinetuneConstruct(this, "Gr00tFinetune", {
                ...finetuneProps,
                model: GR00T_FINETUNE_MODELS.gr00tN1_5_3B,
                // CodeBuild-built image (optional)
                ...(codeBuildConstruct?.finetuneRepo
                    ? {
                          codeBuildImageUri: codeBuildConstruct.finetuneRepo.imageUri,
                      }
                    : {}),
            });

            this.pipelineGr00tFinetuneVamsLambdaFunctionName =
                gr00tFinetune.vamsExecuteFunctionName;
        }

        // GR00T N1.7 fine-tuning (conditional on gr00tN1_7_3B.enabled): its own image, compute environment, job queue,
        // state machine, Lambda functions and registration, beside N1.5 when both are on.
        if (gr00tConfig.modelsFinetune.gr00tN1_7_3B?.enabled) {
            const gr00tFinetuneN17 = new Gr00tFinetuneConstruct(this, "Gr00tFinetuneN17", {
                ...finetuneProps,
                model: GR00T_FINETUNE_MODELS.gr00tN1_7_3B,
                ...(codeBuildConstruct?.finetuneN17Repo
                    ? {
                          codeBuildImageUri: codeBuildConstruct.finetuneN17Repo.imageUri,
                      }
                    : {}),
            });

            this.pipelineGr00tFinetuneN17VamsLambdaFunctionName =
                gr00tFinetuneN17.vamsExecuteFunctionName;
        }

        // Future: other Gr00t pipelines would be added here
        // if (props.config.app.pipelines.useGr00tInference.enabled) { ... }
    }
}
