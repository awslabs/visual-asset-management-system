/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { CfnOutput } from "aws-cdk-lib";
import { Stack, NestedStack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { LogGroup, RetentionDays } from "aws-cdk-lib/aws-logs";
import { NagSuppressions } from "cdk-nag";
import * as Config from "../../../config/config";
import { generateUniqueNameHash } from "../../helper/security";
import { searchLambdasInVpc } from "../../helper/searchPlacement";
import { addonInterfaceEndpoints, addonNeedsPrivateSubnets } from "../addon/addonVpcEndpoints";

export interface VPCBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
}

/**
 * The Amazon S3 interface endpoint service name in another Region, e.g. com.amazonaws.us-east-1.s3.
 * The partition prefix comes from CDK's Region table (the VPC endpoint service prefix minus its
 * ".vpce" suffix), so no partition string is hardcoded. Exported for unit tests.
 */
export function crossRegionS3ServiceName(bucketRegion: string): string {
    const vpcePrefix =
        cdk.region_info.RegionInfo.get(bucketRegion).vpcEndpointServiceNamePrefix ||
        cdk.region_info.Default.VPC_ENDPOINT_SERVICE_NAME_PREFIX;
    const servicePrefix = vpcePrefix.replace(/\.vpce$/, "");
    return `${servicePrefix}.${bucketRegion}.s3`;
}

/**
 * Default input properties
 */
const defaultProps: Partial<VPCBuilderNestedStackProps> = {};

export class VPCBuilderNestedStack extends NestedStack {
    public vpc: ec2.IVpc;
    public isolatedSubnets: ec2.ISubnet[] = []; // isolated
    public privateSubnets: ec2.ISubnet[] = []; // private + egress
    public publicSubnets: ec2.ISubnet[] = [];
    public vpceSecurityGroup: ec2.ISecurityGroup;
    public apiGatewayVpcEndpointId?: string;

    private azCount: number;

    constructor(parent: Construct, name: string, props: VPCBuilderNestedStackProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        //Set how many AZ's we need. Note: GovCloud only has max 3 AZs as of 11/09/2023
        //Baseline - 2AZ - any subnet type is created across at least 2 AZs for resiliency and to
        //keep the synthesized subnet set stable across feature toggles (avoids subnet add/remove churn).
        //OpenSearchProvisioned - configurable (2 or 3) - Private Subnet (Each)
        //OpenSearchServerless (non-public) - 2 AZs - the AOSS VPC endpoint is placed across 2 AZs for high availability.
        if (props.config.app.openSearch.useProvisioned.enabled) {
            this.azCount = props.config.app.openSearch.useProvisioned.availabilityZoneCount;
        } else {
            //2 AZs covers the baseline as well as a non-public Serverless collection, whose VPC endpoint
            //requires at least 2 Availability Zones.
            this.azCount = 2;
        }

        console.log("VPC AZ Count: ", this.azCount);

        if (
            props.config.app.useGlobalVpc.optionalExternalVpcId &&
            props.config.app.useGlobalVpc.optionalExternalVpcId != "" &&
            props.config.app.useGlobalVpc.optionalExternalVpcId != "UNDEFINED"
        ) {
            //Use Existing VPC
            this.vpc = ec2.Vpc.fromLookup(this, "ImportedVPC", {
                isDefault: false,
                vpcId: props.config.app.useGlobalVpc.optionalExternalVpcId.trim(),
            });

            //Get subnet IDs provided (treat null/undefined as an empty string so split() never throws)
            const subnetPrivateIds = (
                props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds || ""
            ).split(",");
            const subnetIsolatedIds = (
                props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds || ""
            ).split(",");
            const subnetPublicIds = (
                props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds || ""
            ).split(",");

            //(Should run after CDK context is loaded) Resolve Subnets, Check if exists , and check for errors
            if (!props.config.env.loadContextIgnoreVPCStacks) {
                if (
                    props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds &&
                    props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds != "" &&
                    props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds != "UNDEFINED"
                ) {
                    subnetIsolatedIds.forEach((element) => {
                        let foundVPCSubnet = false;

                        //Check all VPC subnets (even public) - user is defining public/private use based on configuration input and not what the VPC says
                        if (this.vpc.isolatedSubnets && this.vpc.isolatedSubnets.length > 0) {
                            this.vpc.isolatedSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "I")
                                if (vpcSubnet.subnetId == element.trim() && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.isolatedSubnets.push(vpcSubnet);
                                }
                            });
                        }
                        if (this.vpc.privateSubnets && this.vpc.privateSubnets.length > 0) {
                            this.vpc.privateSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "Pr")
                                if (vpcSubnet.subnetId == element.trim() && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.isolatedSubnets.push(vpcSubnet);
                                }
                            });
                        }
                        if (this.vpc.publicSubnets && this.vpc.publicSubnets.length > 0) {
                            this.vpc.publicSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "Pu")
                                if (vpcSubnet.subnetId == element && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.isolatedSubnets.push(vpcSubnet);
                                }
                            });
                        }

                        if (!foundVPCSubnet) {
                            throw new Error(
                                `Existing Isolated Subnet ID ${element} provided does not exist in the provided VPC! Note: This may indiciate you need to synth/deploy the stack with the loadContextIgnoreVPCStacks configuration flag set to 'true' first. `
                            );
                        }
                    });
                }

                if (
                    props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds &&
                    props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds != "" &&
                    props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds != "UNDEFINED"
                ) {
                    subnetPrivateIds.forEach((element) => {
                        let foundVPCSubnet = false;

                        //Check all VPC subnets (even public) - user is defining public/private use based on configuration input and not what the VPC says
                        if (this.vpc.isolatedSubnets && this.vpc.isolatedSubnets.length > 0) {
                            this.vpc.isolatedSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "I")
                                if (vpcSubnet.subnetId == element.trim() && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.privateSubnets.push(vpcSubnet);
                                }
                            });
                        }
                        if (this.vpc.privateSubnets && this.vpc.privateSubnets.length > 0) {
                            this.vpc.privateSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "Pr")
                                if (vpcSubnet.subnetId == element.trim() && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.privateSubnets.push(vpcSubnet);
                                }
                            });
                        }
                        if (this.vpc.publicSubnets && this.vpc.publicSubnets.length > 0) {
                            this.vpc.publicSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "Pu")
                                if (vpcSubnet.subnetId == element && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.privateSubnets.push(vpcSubnet);
                                }
                            });
                        }

                        if (!foundVPCSubnet) {
                            throw new Error(
                                `Existing Private Subnet ID ${element} provided does not exist in the provided VPC! Note: This may indiciate you need to synth/deploy the stack with the loadContextIgnoreVPCStacks configuration flag set to 'true' first. `
                            );
                        }
                    });
                }

                if (
                    props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds &&
                    props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds != "" &&
                    props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds != "UNDEFINED"
                ) {
                    subnetPublicIds.forEach((element) => {
                        //Check all VPC subnets (even private/isolated) - user is defining public/private use based on configuration input and not what the VPC says
                        let foundVPCSubnet = false;

                        if (this.vpc.publicSubnets && this.vpc.publicSubnets.length > 0) {
                            this.vpc.publicSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "Pu")
                                if (vpcSubnet.subnetId == element && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.publicSubnets.push(vpcSubnet);
                                }
                            });
                        }

                        if (this.vpc.isolatedSubnets && this.vpc.isolatedSubnets.length > 0) {
                            this.vpc.isolatedSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "I")
                                if (vpcSubnet.subnetId == element.trim() && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.publicSubnets.push(vpcSubnet);
                                }
                            });
                        }

                        if (this.vpc.privateSubnets && this.vpc.privateSubnets.length > 0) {
                            this.vpc.privateSubnets.forEach((vpcSubnet) => {
                                //console.log(element.subnetId, vpcSubnet.subnetId, "Pr")
                                if (vpcSubnet.subnetId == element.trim() && !foundVPCSubnet) {
                                    foundVPCSubnet = true;
                                    this.publicSubnets.push(vpcSubnet);
                                }
                            });
                        }

                        if (!foundVPCSubnet) {
                            throw new Error(
                                `Existing Public Subnet ID ${element} provided does not exist in the provided VPC!  Note: This may indiciate you need to synth/deploy the stack with the loadContextIgnoreVPCStacks configuration flag set to 'true' first.`
                            );
                        }
                    });
                }

                //Error checks
                //check to make sure we have at least X subnets in different AZs, X being the azCount
                const azPrivateUsed: string[] = [];
                const azIsolatedUsed: string[] = [];
                const azPublicUsed: string[] = [];

                this.isolatedSubnets.forEach((element) => {
                    if (azIsolatedUsed.indexOf(element.availabilityZone) == -1) {
                        azIsolatedUsed.push(element.availabilityZone);
                    }
                });

                if (
                    props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds &&
                    props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds != "" &&
                    props.config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds !=
                        "UNDEFINED" &&
                    azIsolatedUsed.length < this.azCount
                ) {
                    throw new Error(
                        `Existing Isolated VPC Subnets must be spread across a minimum of ${this.azCount} availabilty zones based on the confiuguration options chosen, currently only representing ${azPrivateUsed.length}!`
                    );
                }

                // this.privateSubnets.forEach((element) => {
                //     if (azPrivateUsed.indexOf(element.availabilityZone) == -1) {
                //         azPrivateUsed.push(element.availabilityZone);
                //     }
                // });

                // if (
                //     props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds &&
                //     props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds != "" &&
                //     props.config.app.useGlobalVpc.optionalExternalPrivateSubnetIds != "UNDEFINED" &&
                //     azPrivateUsed.length < this.azCount
                // ) {
                //     throw new Error(
                //         `Existing Private VPC Subnets must be spread across a minimum of ${this.azCount} availabilty zones based on the confiuguration options chosen, currently only representing ${azPrivateUsed.length}!`
                //     );
                // }

                this.publicSubnets.forEach((element) => {
                    if (azPublicUsed.indexOf(element.availabilityZone) == -1) {
                        azPublicUsed.push(element.availabilityZone);
                    }
                });

                if (
                    props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds &&
                    props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds != "" &&
                    props.config.app.useGlobalVpc.optionalExternalPublicSubnetIds != "UNDEFINED" &&
                    azPublicUsed.length < this.azCount
                ) {
                    throw new Error(
                        `Existing Public VPC Subnets must be spread across a minimum of ${this.azCount} availabilty zones based on the confiuguration options chosen, currently only representing ${azPublicUsed.length}!`
                    );
                }

                //TODO: Make sure we have at least 1 private subnet as these are required for almost everything except ALB Public Subnet piece
                // if (this.isolatedSubnets.length == 0) {
                //     throw new Error(
                //         "Existing VPC and provided subnets must have at least 1 private subnet provided!"
                //     );
                // }

                if (
                    props.config.app.openSearch.useProvisioned.enabled &&
                    this.isolatedSubnets.length <
                        props.config.app.openSearch.useProvisioned.availabilityZoneCount
                ) {
                    throw new Error(
                        `Existing VPC and provided subnets must have at least ${props.config.app.openSearch.useProvisioned.availabilityZoneCount} private subnets in different AZs already setup when using OpenSearch provisioned!`
                    );
                }

                if (
                    props.config.app.useAlb.enabled &&
                    ((!props.config.app.useAlb.usePublicSubnet &&
                        this.isolatedSubnets.length < 2) ||
                        (props.config.app.useAlb.usePublicSubnet && this.publicSubnets.length < 2))
                ) {
                    throw new Error(
                        "Existing VPC and provided subnets must have at least 2 public or private subnets already setup when specifying the use of a ALB!"
                    );
                }
            }
        } else {
            /**
             * Subnets
             */
            const subnetIsolatedConfig: ec2.SubnetConfiguration = {
                name: "isolated-subnet",
                subnetType: ec2.SubnetType.PRIVATE_ISOLATED,
                cidrMask: 23, // 507 usable IPs (AWS reserves 5 per subnet)
            };

            const subnetPrivateConfig: ec2.SubnetConfiguration = {
                name: "private-subnet",
                subnetType: ec2.SubnetType.PRIVATE_WITH_EGRESS,
                cidrMask: 26, // 59 usable IPs (AWS reserves 5 per subnet)
            };

            const subnetPublicConfig: ec2.SubnetConfiguration = {
                name: "public-subnet",
                subnetType: ec2.SubnetType.PUBLIC,
                cidrMask: 26, // 59 usable IPs (AWS reserves 5 per subnet)
            };

            /**
             * VPC
             */
            const vpcLogsGroups = new LogGroup(this, "CloudWatchVAMSVpc", {
                logGroupName:
                    "/aws/vendedlogs/VAMSCloudWatchVPCLogs" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        "VAMSCloudWatchVPCLogs",
                        10
                    ),
                retention: RetentionDays.ONE_YEAR,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            });

            const subnetConfigurations: ec2.SubnetConfiguration[] = [subnetIsolatedConfig];

            if (
                (props.config.app.useAlb.enabled && props.config.app.useAlb.usePublicSubnet) ||
                props.config.app.pipelines.useRapidPipeline.useEcs.enabled ||
                props.config.app.pipelines.useRapidPipeline.useEks.enabled ||
                props.config.app.pipelines.useModelOps.enabled ||
                props.config.app.pipelines.useSplatToolbox.enabled ||
                props.config.app.pipelines.useIsaacLabTraining.enabled ||
                props.config.app.pipelines.useNvidiaCosmos.enabled ||
                props.config.app.pipelines.useNvidiaCosmos3?.enabled ||
                props.config.app.pipelines.useNvidiaGr00t.enabled ||
                (props.config.app.pipelines.useGenAiCadStepAgent?.enabled &&
                    props.config.app.pipelines.useGenAiCadStepAgent.runtime === "fargate") ||
                props.config.app.pipelines.useImageTo3d?.enabled ||
                addonNeedsPrivateSubnets(props.config)
            ) {
                // Only features whose compute is placed in PRIVATE subnets belong here: those
                // pipelines, and an add-on that asks for private subnets (addonNeedsPrivateSubnets).
                // A pipeline running in isolated subnets reaches AWS through the interface endpoints
                // created below, so listing it would add public subnets and one NAT gateway per
                // Availability Zone that nothing routes through. The CAD STEP agent counts only on
                // its Fargate runtime: on AgentCore the agent container runs outside the VPC entirely.
                // The isolated group stays first, so adding these groups keeps its subnet CIDRs.
                subnetConfigurations.push(subnetPublicConfig);
                subnetConfigurations.push(subnetPrivateConfig);
            }

            // const cidrRange = "10.0.0.0/16"; // 4096

            this.vpc = new ec2.Vpc(this, "Vpc", {
                ipAddresses: ec2.IpAddresses.cidr(props.config.app.useGlobalVpc.vpcCidrRange),
                subnetConfiguration: subnetConfigurations,
                maxAzs: this.azCount,
                enableDnsHostnames: true,
                enableDnsSupport: true,
                flowLogs: {
                    "vpc-logs": {
                        destination: ec2.FlowLogDestination.toCloudWatchLogs(vpcLogsGroups),
                        trafficType: ec2.FlowLogTrafficType.ALL,
                    },
                },
            });

            //Get subnets from created VPC (one per AZ per subnet type)
            const azIsolatedUsed: string[] = [];
            const azPrivateUsed: string[] = [];
            const azPublicUsed: string[] = [];

            this.vpc.isolatedSubnets.forEach((element) => {
                if (azIsolatedUsed.indexOf(element.availabilityZone) == -1) {
                    azIsolatedUsed.push(element.availabilityZone);
                    this.isolatedSubnets.push(element);
                }
            });

            this.vpc.privateSubnets.forEach((element) => {
                if (azPrivateUsed.indexOf(element.availabilityZone) == -1) {
                    azPrivateUsed.push(element.availabilityZone);
                    this.privateSubnets.push(element);
                }
            });

            this.vpc.publicSubnets.forEach((element) => {
                if (azPublicUsed.indexOf(element.availabilityZone) == -1) {
                    azPublicUsed.push(element.availabilityZone);
                    this.publicSubnets.push(element);
                }
            });
        }

        /**
         * Security Groups
         */
        const vpceSecurityGroup = new ec2.SecurityGroup(this, "VPCeSecurityGroup", {
            vpc: this.vpc,
            allowAllOutbound: true,
            description: "VPC Endpoints Security Group",
        });

        this.vpceSecurityGroup = vpceSecurityGroup;

        // add ingress rules for most service to service oriented communications
        vpceSecurityGroup.addIngressRule(
            ec2.Peer.ipv4(this.vpc.vpcCidrBlock),
            ec2.Port.tcp(443),
            "Allow HTTPS Access"
        );
        vpceSecurityGroup.addIngressRule(
            ec2.Peer.ipv4(this.vpc.vpcCidrBlock),
            ec2.Port.tcp(53),
            "Allow TCP for ECR Access"
        );
        vpceSecurityGroup.addIngressRule(
            ec2.Peer.ipv4(this.vpc.vpcCidrBlock),
            ec2.Port.udp(53),
            "Allow UDP for ECR Access"
        );

        /**
         * VPC Endpoints
         */

        //Add VPC endpoints based on configuration options
        //Note: This is mostly to not duplicate endpoints if bringing in an external VPC that already has the needed endpoints for the services
        //Note: More switching is done to avoid creating endpoints when not needed (mostly for cost)
        //Note: Don't add any end points if we are just loading context

        if (
            props.config.app.useGlobalVpc.addVpcEndpoints &&
            !props.config.env.loadContextIgnoreVPCStacks
        ) {
            ///Common endpoints needed for VAMS
            // Create the execute-api VPC endpoint only for a PRIVATE API Gateway REST API —
            // that is the only configuration that routes through it. A REGIONAL endpoint is
            // public and ignores any execute-api endpoint, so it is not created there.
            // Gated additionally on apiType (like the pipeline-specific endpoints below) so
            // a future non-REST API type does not create an unused execute-api endpoint.
            if (
                props.config.app.api.apiType === Config.API_TYPE_APIGATEWAY_REST &&
                props.config.app.api.apiGatewayRest.endpointType === "PRIVATE"
            ) {
                const apiGatewayEndpoint = new ec2.InterfaceVpcEndpoint(
                    this,
                    "APIGatewayEndpoint",
                    {
                        vpc: this.vpc,
                        privateDnsEnabled: true,
                        service: ec2.InterfaceVpcEndpointAwsService.APIGATEWAY,
                        subnets: { subnets: this.isolatedSubnets },
                        securityGroups: [vpceSecurityGroup],
                    }
                );
                this.apiGatewayVpcEndpointId = apiGatewayEndpoint.vpcEndpointId;
            }

            // Create VPC endpoint for SSM
            new ec2.InterfaceVpcEndpoint(this, "SSMEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.SSM,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for Lambda
            new ec2.InterfaceVpcEndpoint(this, "LambdaEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.LAMBDA,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for STS
            new ec2.InterfaceVpcEndpoint(this, "STSEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.STS,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for CloudWatch Logs
            new ec2.InterfaceVpcEndpoint(this, "CloudWatchEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.CLOUDWATCH_LOGS,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for SFN
            new ec2.InterfaceVpcEndpoint(this, "SFNEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.STEP_FUNCTIONS,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for SNS
            new ec2.InterfaceVpcEndpoint(this, "SNSEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.SNS,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for SQS
            new ec2.InterfaceVpcEndpoint(this, "SQSEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.SQS,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for EventBridge.
            new ec2.InterfaceVpcEndpoint(this, "EventBridgeEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.EVENTBRIDGE,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for Secrets Manager. Part of the core endpoint set rather than
            // gated on any one feature, since secrets are read by add-on lambdas and by the
            // pipeline container execution roles that inject tokens into batch jobs. Only the
            // standard endpoint is created — VAMS lambdas and batch task execution roles resolve
            // the default regional endpoint, not the secretsmanager-fips variant.
            new ec2.InterfaceVpcEndpoint(this, "SecretsManagerEndpoint", {
                vpc: this.vpc,
                privateDnsEnabled: true,
                service: ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER,
                subnets: { subnets: this.isolatedSubnets },
                securityGroups: [vpceSecurityGroup],
            });

            // Create VPC endpoint for AWS Deadline Cloud (management API) when the DeadlineCloud
            // execution type is enabled. The in-VPC callers are the job-callback lambda
            // (deadline:GetJob) and the abort and error-handler lambdas that cancel a registered
            // farm job, so the endpoint is created only when lambdas run in the VPC — job
            // submission itself is a Step Functions service integration and never traverses
            // the VPC. AWS Deadline Cloud is unavailable in GovCloud / EU Sovereign, so config
            // validation blocks enabling the type there and this endpoint is never created in
            // those partitions.
            if (
                props.config.app.useGlobalVpc.useForAllLambdas &&
                props.config.app.pipelines.deadlineCloudExecutionTypeEnabled
            ) {
                new ec2.InterfaceVpcEndpoint(this, "DeadlineManagementEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: new ec2.InterfaceVpcEndpointAwsService("deadline.management"),
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            //Placeholder for the Cognito interface endpoints (cognito-idp, cognito-identity and
            //their FIPS variants). The endpoint constructors in this block are commented out, so
            //VAMS creates no Cognito interface endpoint: the web client reaches Amazon Cognito
            //over its public regional endpoint, and a Lambda function in the VPC has no in-VPC
            //path to it (isCognitoMfaCheckEnabled turns the authorizer MFA check off for that
            //placement). Amazon Cognito PrivateLink (interface endpoints) is not available in the
            //AWS GovCloud (US), AWS European Sovereign Cloud, or ISO partitions, so the block is
            //skipped there; creating the endpoints would fail the deployment. This is a
            //deny-list rather than an allow-list of "aws" because Cognito PrivateLink IS
            //available in the AWS China partition (aws-cn).
            const cognitoVpcEndpointsSupported =
                props.config.env.partition !== "aws-us-gov" &&
                props.config.env.partition !== "aws-eusc" &&
                !props.config.env.partition.startsWith("aws-iso");
            if (props.config.app.authProvider.useCognito.enabled && cognitoVpcEndpointsSupported) {
                // // Cognito User Pools (cognito-idp)
                // new ec2.InterfaceVpcEndpoint(this, "CognitoIdpEndpoint", {
                //     vpc: this.vpc,
                //     privateDnsEnabled: true,
                //     service: ec2.InterfaceVpcEndpointAwsService.COGNITO_IDP,
                //     subnets: { subnets: this.isolatedSubnets },
                //     securityGroups: [vpceSecurityGroup],
                // });
                // // Cognito Identity Pools (cognito-identity) — no CDK enum member, so use the
                // // generic service constructor. Omit the prefix argument so CDK derives the
                // // partition-aware default (e.g. "cn.com.amazonaws" + ".cn" suffix in China);
                // // passing "com.amazonaws" explicitly would override that and break China.
                // new ec2.InterfaceVpcEndpoint(this, "CognitoIdentityEndpoint", {
                //     vpc: this.vpc,
                //     privateDnsEnabled: true,
                //     service: new ec2.InterfaceVpcEndpointAwsService("cognito-identity"),
                //     subnets: { subnets: this.isolatedSubnets },
                //     securityGroups: [vpceSecurityGroup],
                // });
                // // FIPS variants for FIPS or GovCloud deployments
                // if (props.config.app.useFips) {
                //     new ec2.InterfaceVpcEndpoint(this, "CognitoIdpEndpoint_FIPS", {
                //         vpc: this.vpc,
                //         privateDnsEnabled: true,
                //         service: ec2.InterfaceVpcEndpointAwsService.COGNITO_IDP_FIPS,
                //         subnets: { subnets: this.isolatedSubnets },
                //         securityGroups: [vpceSecurityGroup],
                //     });
                // new ec2.InterfaceVpcEndpoint(this, "CognitoIdentityEndpoint_FIPS", {
                //     vpc: this.vpc,
                //     privateDnsEnabled: true,
                //     // Omit the prefix so CDK derives the partition-aware default.
                //     service: new ec2.InterfaceVpcEndpointAwsService("cognito-identity-fips"),
                //     subnets: { subnets: this.isolatedSubnets },
                //     securityGroups: [vpceSecurityGroup],
                // });
                //}
            }

            //Add for all endpoints if using KMS
            if (props.config.app.useKmsCmkEncryption.enabled) {
                // Create VPC endpoint for KMS
                new ec2.InterfaceVpcEndpoint(this, "KMSEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.KMS,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });

                //Add KMS FIPS endpoints if we are using FIPS
                if (props.config.app.useFips) {
                    // Create VPC endpoint for KMS FIPS
                    new ec2.InterfaceVpcEndpoint(this, "KMSEndpoint_FIPS", {
                        vpc: this.vpc,
                        privateDnsEnabled: true,
                        service: ec2.InterfaceVpcEndpointAwsService.KMS_FIPS,
                        subnets: { subnets: this.isolatedSubnets },
                        securityGroups: [vpceSecurityGroup],
                    });
                }
            }

            // Amazon S3 interface endpoints for external asset buckets in other Regions. The S3
            // gateway endpoint below serves the deployment Region only, so each other Region that
            // holds an asset bucket gets a cross-Region interface endpoint (service in the bucket
            // Region, endpoint in this VPC) with private DNS, which resolves that Region's
            // s3.<region> hostnames to the endpoint from inside the VPC. Cross-Region AWS
            // PrivateLink is offered in the commercial partition only; getConfig() rejects the flag
            // elsewhere when a cross-Region bucket is configured. The same helper gives the
            // isolated-subnet pipelines the Regions their compute can read an input from.
            for (const bucketRegion of Config.crossRegionS3EndpointRegions(props.config)) {
                new ec2.InterfaceVpcEndpoint(this, `S3CrossRegionEndpoint-${bucketRegion}`, {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: new ec2.InterfaceVpcEndpointService(
                        crossRegionS3ServiceName(bucketRegion)
                    ),
                    serviceRegion: bucketRegion,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            //Pipeline-Only Required Endpoints
            if (
                props.config.app.pipelines.usePreviewPcPotreeViewer.enabled ||
                props.config.app.pipelines.usePreview3dThumbnail.enabled ||
                props.config.app.pipelines.useMediaPreviews?.enabled ||
                (props.config.app.pipelines.useConversion3dBasic.enabled &&
                    props.config.app.pipelines.useConversion3dBasic.batchTier?.enabled) ||
                (props.config.app.pipelines.useSystemGenAiMetadata.enabled &&
                    props.config.app.pipelines.useSystemGenAiMetadata.useFargateRenderer) ||
                props.config.app.pipelines.useConversionCoordinateTransform?.enabled ||
                props.config.app.pipelines.useCogConversion?.enabled ||
                props.config.app.pipelines.useGenAiVideoSopBom?.enabled ||
                props.config.app.pipelines.useRapidPipeline.useEcs.enabled ||
                props.config.app.pipelines.useRapidPipeline.useEks.enabled ||
                props.config.app.pipelines.useModelOps.enabled ||
                props.config.app.pipelines.useSplatToolbox.enabled ||
                props.config.app.pipelines.useIsaacLabTraining?.enabled ||
                props.config.app.pipelines.useNvidiaCosmos.enabled ||
                props.config.app.pipelines.useNvidiaCosmos3?.enabled ||
                props.config.app.pipelines.useNvidiaGr00t.enabled ||
                (props.config.app.pipelines.useGenAiCadStepAgent?.enabled &&
                    props.config.app.pipelines.useGenAiCadStepAgent.runtime === "fargate") ||
                props.config.app.pipelines.useImageTo3d?.enabled ||
                // Download as Zip: the zipArchive system pipeline's Fargate jobs (isolated subnets).
                props.config.app.pipelines.useZipDownloads?.enabled
            ) {
                // Create VPC endpoint for Batch
                new ec2.InterfaceVpcEndpoint(this, "BatchEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.BATCH,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });

                // Create VPC endpoint for ECR API
                new ec2.InterfaceVpcEndpoint(this, "ECRAPIEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true, // Needed for Fargate<->ECR
                    service: ec2.InterfaceVpcEndpointAwsService.ECR,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });

                // Create VPC endpoint for ECR Docker API
                new ec2.InterfaceVpcEndpoint(this, "ECRDockerEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true, // Needed for Fargate<->ECR
                    service: ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });

                // Create VPC endpoint for EFS (Cosmos Predict pipeline)
                if (
                    props.config.app.pipelines.useNvidiaCosmos.enabled ||
                    props.config.app.pipelines.useNvidiaCosmos3?.enabled ||
                    props.config.app.pipelines.useNvidiaGr00t.enabled ||
                    props.config.app.pipelines.useImageTo3d?.enabled
                ) {
                    new ec2.InterfaceVpcEndpoint(this, "EFSEndpoint", {
                        vpc: this.vpc,
                        privateDnsEnabled: true,
                        service: ec2.InterfaceVpcEndpointAwsService.ELASTIC_FILESYSTEM,
                        subnets: { subnets: this.isolatedSubnets },
                        securityGroups: [vpceSecurityGroup],
                    });
                }
            }

            // Amazon Bedrock AgentCore data plane. The GenAI CAD STEP agent's invoke Lambda calls
            // InvokeAgentRuntime from the isolated subnets when every Lambda is in the VPC; the agent
            // itself runs on AgentCore outside the VPC, so only the `agentcore` runtime needs it.
            // Commercial partition only: getConfig() rejects the `agentcore` runtime elsewhere.
            if (
                props.config.app.useGlobalVpc.useForAllLambdas &&
                props.config.app.pipelines.useGenAiCadStepAgent?.enabled &&
                props.config.app.pipelines.useGenAiCadStepAgent.runtime === "agentcore"
            ) {
                new ec2.InterfaceVpcEndpoint(this, "BedrockAgentCoreEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: new ec2.InterfaceVpcEndpointAwsService("bedrock-agentcore"),
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            // Amazon Bedrock Runtime endpoint. A VPC allows one private-DNS endpoint per service, so its
            // in-VPC callers share it and only its condition is the union: the SYSTEM GenAI analysis and
            // embedding Lambdas, which call Bedrock from the isolated subnets when every Lambda runs in
            // the VPC and the pipeline makes Bedrock calls (its GenAI analysis layer, or the embeddings
            // vector search needs; an attributes-only pipeline with vector search off calls none); the
            // vector search Lambda, whenever the search stack's placement puts it in the VPC; and the
            // video SOP/BOM Batch container, which always runs in the isolated subnets.
            const bedrockFromAllLambdas =
                props.config.app.useGlobalVpc.useForAllLambdas &&
                ((props.config.app.pipelines.useSystemGenAiMetadata.enabled &&
                    props.config.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis !== false) ||
                    props.config.app.vectorSearch.enabled);
            const bedrockFromSearch =
                props.config.app.vectorSearch.enabled && searchLambdasInVpc(props.config);
            const bedrockRuntimeFromContainer =
                props.config.app.pipelines.useGenAiVideoSopBom?.enabled === true;
            if (bedrockFromAllLambdas || bedrockFromSearch || bedrockRuntimeFromContainer) {
                new ec2.InterfaceVpcEndpoint(this, "BedrockEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.BEDROCK_RUNTIME,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            // Amazon Transcribe batch API (StartTranscriptionJob, GetTranscriptionJob,
            // DeleteTranscriptionJob), called by the video SOP/BOM container from the isolated subnets.
            // Standard endpoint only: the container resolves the default regional hostname, not the
            // FIPS variant.
            if (bedrockRuntimeFromContainer) {
                new ec2.InterfaceVpcEndpoint(this, "TranscribeEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.TRANSCRIBE,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            // ECS VPC Endpoint - needed by marketplace/splat pipelines (private subnets)
            // and IsaacLab (isolated subnets). Only one ECS endpoint per VPC is allowed
            // when privateDnsEnabled is true, so we consolidate into a single endpoint
            // and combine the subnets from both pipeline types as needed.
            // Private only for pipelines whose compute actually runs in the private subnets.
            // coordinateTransform runs in isolated ones and needs no ECS endpoint at all: this is the
            // ECS control-plane endpoint, which an EC2-launch-type container instance's agent uses, and
            // its AWS Batch jobs are Fargate — they reach ECR, Amazon S3 and CloudWatch Logs through the
            // isolated-subnet endpoints created above. Its five isolated-subnet peers are likewise
            // absent from this list and run without it.
            const needsEcsPrivate =
                props.config.app.pipelines.useModelOps.enabled ||
                props.config.app.pipelines.useRapidPipeline.useEcs.enabled ||
                props.config.app.pipelines.useRapidPipeline.useEks.enabled ||
                props.config.app.pipelines.useSplatToolbox.enabled ||
                props.config.app.pipelines.useNvidiaCosmos.enabled ||
                props.config.app.pipelines.useNvidiaCosmos3?.enabled ||
                props.config.app.pipelines.useNvidiaGr00t.enabled ||
                (props.config.app.pipelines.useGenAiCadStepAgent?.enabled &&
                    props.config.app.pipelines.useGenAiCadStepAgent.runtime === "fargate") ||
                props.config.app.pipelines.useImageTo3d?.enabled;
            const needsEcsIsolated = props.config.app.pipelines.useIsaacLabTraining?.enabled;

            if (needsEcsPrivate || needsEcsIsolated) {
                // VPC endpoints allow only one subnet per AZ. When both private and
                // isolated subnets are needed, we deduplicate by AZ — private subnets
                // take priority (marketplace/splat pipelines need egress), and isolated
                // subnets fill in any AZs not already covered.
                const ecsEndpointSubnets: ec2.ISubnet[] = [];
                const azUsed = new Set<string>();

                if (needsEcsPrivate) {
                    for (const subnet of this.privateSubnets) {
                        if (!azUsed.has(subnet.availabilityZone)) {
                            azUsed.add(subnet.availabilityZone);
                            ecsEndpointSubnets.push(subnet);
                        }
                    }
                }
                if (needsEcsIsolated) {
                    for (const subnet of this.isolatedSubnets) {
                        if (!azUsed.has(subnet.availabilityZone)) {
                            azUsed.add(subnet.availabilityZone);
                            ecsEndpointSubnets.push(subnet);
                        }
                    }
                }

                // Create single VPC endpoint for ECS with one ENI per AZ
                new ec2.InterfaceVpcEndpoint(this, "ECSEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.ECS,
                    subnets: { subnets: ecsEndpointSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            // IsaacLab Pipeline Required Endpoints on Isolated Subnet
            // Note: ECS Agent and ECS Telemetry are separate services from ECS,
            // so they don't conflict with the ECS endpoint above.
            if (props.config.app.pipelines.useIsaacLabTraining?.enabled) {
                // Create VPC endpoint for ECS Agent
                new ec2.InterfaceVpcEndpoint(this, "ECSAgentEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.ECS_AGENT,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });

                // Create VPC endpoint for ECS Telemetry
                new ec2.InterfaceVpcEndpoint(this, "ECSTelemetryEndpoint", {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: ec2.InterfaceVpcEndpointAwsService.ECS_TELEMETRY,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            //Add-on Required Endpoints (an endpoint a block above already created is not repeated)
            for (const endpoint of addonInterfaceEndpoints(props.config)) {
                if (this.node.tryFindChild(endpoint.id)) {
                    continue;
                }
                new ec2.InterfaceVpcEndpoint(this, endpoint.id, {
                    vpc: this.vpc,
                    privateDnsEnabled: true,
                    service: endpoint.service,
                    subnets: { subnets: this.isolatedSubnets },
                    securityGroups: [vpceSecurityGroup],
                });
            }

            //Add Global Gateway Endpoints (no cost so we add for everything)
            //Note due to outstanding bugs, won't be able to create Gateway Endpoints when importing a VPC (https://github.com/aws/aws-cdk/issues/22025, https://github.com/aws/aws-cdk/issues/3472)
            this.vpc.addGatewayEndpoint("S3Endpoint", {
                service: ec2.GatewayVpcEndpointAwsService.S3,
                subnets: [{ subnets: this.isolatedSubnets }],
            });

            this.vpc.addGatewayEndpoint("DynamoEndpoint", {
                service: ec2.GatewayVpcEndpointAwsService.DYNAMODB,
                subnets: [{ subnets: this.isolatedSubnets }],
            });
        }

        //Nag Supressions
        NagSuppressions.addResourceSuppressions(vpceSecurityGroup, [
            {
                id: "AwsSolutions-EC23",
                reason: "VPCe Security Group is restricted to VPC cidr range on ports 443 and 53",
            },
            {
                id: "CdkNagValidationFailure",
                reason: "Validation failure due to inherent nature of CDK Nag Validations of CIDR ranges", //https://github.com/cdklabs/cdk-nag/issues/817
            },
        ]);

        /**
         * Outputs
         */
        new CfnOutput(this, "VPCId", {
            value: this.vpc.vpcId,
        });
    }
}
