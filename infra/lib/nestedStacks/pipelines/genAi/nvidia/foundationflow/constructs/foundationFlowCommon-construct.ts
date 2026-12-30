/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { storageResources } from "../../../../../storage/storageBuilder-nestedStack";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as efs from "aws-cdk-lib/aws-efs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as cdk from "aws-cdk-lib";
import { RemovalPolicy } from "aws-cdk-lib";
import { Construct } from "constructs";
import { NagSuppressions } from "cdk-nag";
import * as Config from "../../../../../../../config/config";
import { requireTLSAndAdditionalPolicyAddToResourcePolicy } from "../../../../../../helper/security";

export interface FoundationFlowCommonConstructProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    securityGroups: ec2.ISecurityGroup[];
    storageResources: storageResources;
}

/**
 * FoundationFlowCommonConstruct
 *
 * The model cache of the NVIDIA FoundationFlow pipeline:
 * - S3 Model Cache Bucket: a backup of the checkpoint downloaded from Hugging Face
 * - EFS FileSystem: keeps the checkpoint across Batch jobs so a run does not download it again
 * - EFS Security Group: controls NFS access to the file system
 */
export class FoundationFlowCommonConstruct extends Construct {
    public readonly modelCacheBucket: s3.Bucket;
    public readonly efsFileSystem: efs.FileSystem;
    public readonly efsSecurityGroup: ec2.SecurityGroup;

    constructor(parent: Construct, name: string, props: FoundationFlowCommonConstructProps) {
        super(parent, name);

        /**
         * S3 Model Cache Bucket: the checkpoint's backup, read when the EFS copy is missing
         */
        this.modelCacheBucket = new s3.Bucket(this, "FoundationFlowModelCacheBucket", {
            encryption: props.storageResources.encryption.kmsKey
                ? s3.BucketEncryption.KMS
                : s3.BucketEncryption.S3_MANAGED,
            encryptionKey: props.storageResources.encryption.kmsKey,
            // An S3 Bucket Key lets object requests reuse a data key instead of calling AWS KMS each time
            bucketKeyEnabled: props.storageResources.encryption.kmsKey ? true : undefined,
            blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
            removalPolicy: RemovalPolicy.RETAIN,
            versioned: false,
        });
        requireTLSAndAdditionalPolicyAddToResourcePolicy(this.modelCacheBucket, props.config);

        /**
         * EFS FileSystem for the checkpoint, mounted on each Batch instance
         */
        this.efsSecurityGroup = new ec2.SecurityGroup(this, "FoundationFlowEfsSecurityGroup", {
            vpc: props.vpc,
            description: "Security group for the NVIDIA FoundationFlow EFS file system",
            allowAllOutbound: false,
        });

        this.efsFileSystem = new efs.FileSystem(this, "FoundationFlowModelEfs", {
            vpc: props.vpc,
            vpcSubnets: props.subnets.length > 0 ? { subnets: props.subnets } : undefined,
            securityGroup: this.efsSecurityGroup,
            encrypted: true,
            kmsKey: props.storageResources.encryption.kmsKey,
            performanceMode: efs.PerformanceMode.GENERAL_PURPOSE,
            throughputMode: efs.ThroughputMode.ELASTIC,
            removalPolicy: RemovalPolicy.DESTROY,
        });

        // The non-root container (uid 10000) reaches this cache through the launch-template userdata,
        // which mounts the EFS root at /mnt/efs/foundationflow-models and `chown -R 10000:10000` it after
        // the mount. No EFS access point is used: the mount is a plain root mount.

        /**
         * CDK Nag Suppressions
         */
        NagSuppressions.addResourceSuppressions(
            this.modelCacheBucket,
            [
                {
                    id: "AwsSolutions-S1",
                    reason: "Model cache bucket does not require access logging as it contains only the NVIDIA FoundationFlow checkpoint downloaded from Hugging Face",
                },
            ],
            true
        );
    }
}
