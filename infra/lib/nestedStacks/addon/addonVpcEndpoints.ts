/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../config/config";
import { edhLambdasInPrivateSubnets } from "../../../config/addon/edhWorkstationsConfig";

/**
 * Whether an enabled add-on places compute in the private subnets. The VPC builder then gives a VPC
 * it creates the public and private subnet groups, with one NAT gateway per Availability Zone, as it
 * does for the pipelines whose compute runs in private subnets.
 */
export function addonNeedsPrivateSubnets(config: Config.Config): boolean {
    // EDH Workstations with lambdaSubnets "private": its Lambdas reach an internet-facing EDH load
    // balancer through the NAT gateways.
    // The Miris upload pipeline: its AWS Batch Fargate jobs reach *.miris.com through the NAT gateways.
    return (
        edhLambdasInPrivateSubnets(config) ||
        config.app.addons.useMirisStreaming?.upload?.enabled === true
    );
}

/** An interface endpoint an enabled add-on needs in the VAMS VPC. */
export interface AddonInterfaceEndpoint {
    /** Construct id in the VPC stack; one a core endpoint block already created is not repeated. */
    id: string;
    service: ec2.InterfaceVpcEndpointAwsService;
}

/**
 * Interface endpoints the enabled add-ons call from the VPC. The VPC builder
 * (`vpcBuilder-nestedStack.ts`) creates each one with the core endpoints when
 * `app.useGlobalVpc.addVpcEndpoints` is on, with private DNS, in the isolated subnets and behind
 * the shared endpoint security group, which admits the VPC CIDR, so a Lambda in the private subnets
 * reaches them too. The ids are construct ids in the VPC stack, so an endpoint
 * keeps its logical id for as long as its id here stays the same.
 */
export function addonInterfaceEndpoints(config: Config.Config): AddonInterfaceEndpoint[] {
    const edh = config.app.addons.useEdhWorkstations;
    const edhEnabled = edh?.enabled === true;
    const catalog = config.app.addons.useAssetDataCatalog;
    const catalogEnabled = catalog?.enabled === true;
    const endpoints: AddonInterfaceEndpoint[] = [
        // Whenever the add-on is enabled, its capacity reservation reads (DescribeCapacityReservations,
        // DescribeSubnets) and its launch worker (DescribeInstances,
        // ModifyInstanceCapacityReservationAttributes) call Amazon EC2 from the isolated subnets; the AMI
        // builds feature shares the endpoint, and so does the root key sync (DescribeInstances on the
        // controller) when it runs in the VPC, only with useGlobalVpc.enabled and useForAllLambdas.
        // VAMS Lambdas resolve the standard regional endpoint, so no FIPS twin is added.
        ...(edhEnabled
            ? [{ id: "EC2Endpoint", service: ec2.InterfaceVpcEndpointAwsService.EC2 }]
            : []),
        // The EDH containers feature registers job definitions with AWS Batch from the isolated
        // subnets; image pulls happen on EDH compute and the image builds run outside the VPC, so
        // it needs the Batch endpoint and neither ECR endpoint.
        ...(edhEnabled && edh?.containers?.enabled === true
            ? [{ id: "BatchEndpoint", service: ec2.InterfaceVpcEndpointAwsService.BATCH }]
            : []),
        // The EDH AMI builds feature creates, starts and deletes Image Builder objects and
        // describes, tags and deregisters AMIs (through the EC2 endpoint above) from the isolated
        // subnets, and a build instance placed in an isolated subnet registers with Systems Manager
        // over ssmmessages and ec2messages. Component and log traffic reaches Amazon S3 through the
        // gateway endpoint.
        ...(edhEnabled && edh?.amiBuilds?.enabled === true
            ? [
                  {
                      id: "ImageBuilderEndpoint",
                      service: ec2.InterfaceVpcEndpointAwsService.IMAGE_BUILDER,
                  },
                  {
                      id: "SSMMessagesEndpoint",
                      service: ec2.InterfaceVpcEndpointAwsService.SSM_MESSAGES,
                  },
                  {
                      id: "EC2MessagesEndpoint",
                      service: ec2.InterfaceVpcEndpointAwsService.EC2_MESSAGES,
                  },
              ]
            : []),
        // The Miris upload pipeline submits AWS Batch jobs and pulls its container image from Amazon
        // ECR. The ids match the container-pipeline endpoints the VPC builder creates, so an endpoint
        // a core pipeline already needs is not repeated.
        ...(config.app.addons.useMirisStreaming?.upload?.enabled === true
            ? [
                  { id: "BatchEndpoint", service: ec2.InterfaceVpcEndpointAwsService.BATCH },
                  { id: "ECRAPIEndpoint", service: ec2.InterfaceVpcEndpointAwsService.ECR },
                  {
                      id: "ECRDockerEndpoint",
                      service: ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER,
                  },
              ]
            : []),
        // The Asset Data Catalog functions call Athena and the AWS Glue Data Catalog from the isolated
        // subnets when every Lambda runs in the VPC. Each interface endpoint bills hourly while it exists.
        ...(catalogEnabled && config.app.useGlobalVpc.useForAllLambdas
            ? [
                  { id: "AthenaEndpoint", service: ec2.InterfaceVpcEndpointAwsService.ATHENA },
                  { id: "GlueEndpoint", service: ec2.InterfaceVpcEndpointAwsService.GLUE },
              ]
            : []),
        // The Asset Data Catalog Fargate extractor runs as an AWS Batch job in the isolated subnets and
        // pulls its image from Amazon ECR; it reaches Amazon S3 through the gateway endpoint. The ids are
        // the core ids, so an endpoint a pipeline block or another add-on created is reused.
        ...(catalogEnabled && catalog?.catalog?.useFargateExtractor === true
            ? [
                  { id: "BatchEndpoint", service: ec2.InterfaceVpcEndpointAwsService.BATCH },
                  { id: "ECRAPIEndpoint", service: ec2.InterfaceVpcEndpointAwsService.ECR },
                  {
                      id: "ECRDockerEndpoint",
                      service: ec2.InterfaceVpcEndpointAwsService.ECR_DOCKER,
                  },
              ]
            : []),
    ];
    return endpoints;
}
