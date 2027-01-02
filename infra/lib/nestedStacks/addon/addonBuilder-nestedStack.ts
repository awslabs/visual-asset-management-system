/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Construct } from "constructs";
import { storageResources } from "../storage/storageBuilder-nestedStack";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as cdk from "aws-cdk-lib";
import { Stack, NestedStack } from "aws-cdk-lib";
import { GarnetFrameworkBuilderNestedStack } from "./garnetFramework/garnetFrameworkBuilder-nestedStack";
import { PhysnaSyncBuilderNestedStack } from "./physna/physnaSyncBuilder-nestedStack";
import { EdhWorkstationsBuilderNestedStack } from "./edhWorkstations/edhWorkstationsBuilder-nestedStack";
import { AssetDataCatalogBuilderNestedStack } from "./assetDataCatalog/assetDataCatalogBuilder-nestedStack";
import { MirisBuilderNestedStack } from "./miris/mirisBuilder-nestedStack";
import { MirisUploadBuilderNestedStack } from "./miris/upload/mirisUploadBuilder-nestedStack";
import { SecurityGroupGatewayPipelineConstruct } from "../pipelines/constructs/securitygroup-gateway-pipeline-construct";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import { RouteRegistry } from "../apiLambda/apiRouteRegistry";
import * as Config from "../../../config/config";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LAMBDA_NODE_RUNTIME } from "../../../config/config";
import * as kms from "aws-cdk-lib/aws-kms";
import { NagSuppressions } from "cdk-nag";
import type { JobKindResources } from "../../../common/jobKinds";
import {
    ASSET_DATA_CATALOG_QUERY_JOB_FUNCTION_KEY,
    ASSET_DATA_CATALOG_ROS2_JOB_FUNCTION_KEY,
} from "../../../common/addonJobKinds";
import { suppressCdkNagLambda } from "../../helper/security";
import { ADDON_APP_FEATURES } from "../../../common/addonAppFeatures";
import { assetDataCatalogRos2FeatureSwitches } from "../../../config/addon/assetDataCatalogRos2Config";
import { VAMS_APP_FEATURES } from "../../../common/vamsAppFeatures";

export interface AddonBuilderNestedStackProps extends cdk.StackProps {
    config: Config.Config;
    vpc: ec2.IVpc;
    privateSubnets: ec2.ISubnet[];
    isolatedSubnets: ec2.ISubnet[];
    vpceSecurityGroup: ec2.ISecurityGroup;
    storageResources: storageResources;
    lambdaCommonBaseLayer: LayerVersion;
    registry: RouteRegistry;
    apiKeyServiceFunction: lambda.IFunction;
    // vamsSchema import CR lambda name (ApiBuilder2), for add-on pipelines that register with VAMS.
    importGlobalPipelineWorkflowV2FunctionName: string;
    // Names of the ApiBuilder2 functions an add-on invokes (never function objects, so nothing crosses the
    // stack boundary but a string): the asset-less execute-workflow function, the execution service function
    // (abort) and the execution details function (status read).
    executeWorkflowV2FunctionName: string;
    executionAbortFunctionName: string;
    executionDetailsFunctionName: string;
    /**
     * Where an add-on publishes the resources its job kinds grant on (a function the jobs service
     * invokes), by a key the add-on owns; read by its entry in infra/common/addonJobKinds.ts.
     */
    jobKindResources?: JobKindResources;
}

/**
 * Default input properties
 */
const defaultProps: Partial<AddonBuilderNestedStackProps> = {};

export class AddonBuilderNestedStack extends NestedStack {
    public pipelineVamsLambdaFunctionNames: string[] = [];
    /** Feature switches for the enabled add-ons, pushed by the core stack. */
    public readonly enabledFeatures: string[] = [];
    /**
     * True when an enabled add-on invokes `apiKeyServiceFunction`, so the core stack deploys this
     * stack after ApiBuilder. With no such add-on the stack keeps the dependencies it has without one.
     */
    public readonly usesApiKeyService: boolean = false;
    /**
     * True when an enabled add-on invokes a function ApiBuilder2 builds, by name: the vamsSchema import
     * Lambda a pipeline registers through, or the execute, execution service or execution details
     * functions. The core stack then deploys this stack after ApiBuilder2. With no such add-on the stack
     * keeps the dependencies it has without one.
     */
    public invokesVamsSchemaImportFunction = false;

    constructor(parent: Construct, name: string, props: AddonBuilderNestedStackProps) {
        super(parent, name);

        props = { ...defaultProps, ...props };

        //Garnet Framework
        if (props.config.app.addons.useGarnetFramework.enabled) {
            const garnetFrameworkBuilderNestedStack = new GarnetFrameworkBuilderNestedStack(
                this,
                "GarnetFrameworkBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    isolatedSubnets: props.isolatedSubnets,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                }
            );
        }

        //Physna Sync
        if (props.config.app.addons.usePhysnaSync.enabled) {
            const physnaSyncBuilderNestedStack = new PhysnaSyncBuilderNestedStack(
                this,
                "PhysnaSyncBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    isolatedSubnets: props.isolatedSubnets,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    registry: props.registry,
                }
            );

            // The Physna add-on frontend features (viewer today, more planned)
            // are gated by a single feature flag so the web UI only surfaces
            // them when the add-on is deployed.
            this.enabledFeatures.push(ADDON_APP_FEATURES.PHYSNA_ADDON);
        }

        //EDH Workstations
        if (props.config.app.addons.useEdhWorkstations.enabled) {
            const edhWorkstationsBuilderNestedStack = new EdhWorkstationsBuilderNestedStack(
                this,
                "EdhWorkstationsBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    privateSubnets: props.privateSubnets,
                    isolatedSubnets: props.isolatedSubnets,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    registry: props.registry,
                    apiKeyServiceFunction: props.apiKeyServiceFunction,
                }
            );

            // The add-on mints the desktop session keys through the API key service.
            this.usesApiKeyService = true;

            // The EDH Workstations add-on gates its web pages, CLI group and MCP tools on one flag,
            // with a further flag for each of the optional container-job and AMI recipe surfaces.
            this.enabledFeatures.push(ADDON_APP_FEATURES.EDH_WORKSTATIONS);
            if (props.config.app.addons.useEdhWorkstations.containers.enabled) {
                this.enabledFeatures.push(ADDON_APP_FEATURES.EDH_CONTAINERS);
            }
            if (props.config.app.addons.useEdhWorkstations.amiBuilds.enabled) {
                this.enabledFeatures.push(ADDON_APP_FEATURES.EDH_AMI_RECIPES);
            }
        }

        //Miris Spatial Streaming
        if (props.config.app.addons.useMirisStreaming.enabled) {
            const mirisBuilderNestedStack = new MirisBuilderNestedStack(
                this,
                "MirisBuilderNestedStack",
                {
                    ...props,
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    isolatedSubnets: props.isolatedSubnets,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    registry: props.registry,
                }
            );

            // The Miris streaming viewer is gated by this flag, so the web UI only surfaces it
            // when the add-on is deployed.
            this.enabledFeatures.push(ADDON_APP_FEATURES.MIRIS_ADDON);

            //Miris upload pipeline (AWS Batch on Fargate in the private pipeline subnets)
            if (props.config.app.addons.useMirisStreaming.upload.enabled) {
                const pipelineNetwork = new SecurityGroupGatewayPipelineConstruct(
                    this,
                    "PipelineNetwork",
                    {
                        config: props.config,
                        vpc: props.vpc,
                        vpceSecurityGroup: props.vpceSecurityGroup,
                        privateSubnets: props.privateSubnets,
                        isolatedSubnets: props.isolatedSubnets,
                    }
                );

                const mirisUploadBuilderNestedStack = new MirisUploadBuilderNestedStack(
                    this,
                    "MirisUploadBuilderNestedStack",
                    {
                        config: props.config,
                        storageResources: props.storageResources,
                        vpc: props.vpc,
                        pipelineSubnets: pipelineNetwork.privateSubnets.pipeline,
                        pipelineSecurityGroups: [pipelineNetwork.securityGroups.pipeline],
                        lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                        importGlobalPipelineWorkflowV2FunctionName:
                            props.importGlobalPipelineWorkflowV2FunctionName,
                    }
                );
                this.pipelineVamsLambdaFunctionNames.push(
                    mirisUploadBuilderNestedStack.pipelineVamsLambdaFunctionName
                );
                this.invokesVamsSchemaImportFunction = true;

                // Gates the viewer's "Stream with Miris" action, which runs this pipeline.
                this.enabledFeatures.push(ADDON_APP_FEATURES.MIRIS_UPLOAD);
            }
        }

        //Asset Data Catalog
        if (props.config.app.addons.useAssetDataCatalog.enabled) {
            const assetDataCatalogBuilderNestedStack = new AssetDataCatalogBuilderNestedStack(
                this,
                "AssetDataCatalogBuilderNestedStack",
                {
                    config: props.config,
                    storageResources: props.storageResources,
                    vpc: props.vpc,
                    vpceSecurityGroup: props.vpceSecurityGroup,
                    isolatedSubnets: props.isolatedSubnets,
                    lambdaCommonBaseLayer: props.lambdaCommonBaseLayer,
                    registry: props.registry,
                    executeWorkflowV2FunctionName: props.executeWorkflowV2FunctionName,
                    importGlobalPipelineWorkflowV2FunctionName:
                        props.importGlobalPipelineWorkflowV2FunctionName,
                    executionAbortFunctionName: props.executionAbortFunctionName,
                    executionDetailsFunctionName: props.executionDetailsFunctionName,
                }
            );

            // The add-on invokes the ApiBuilder2 execute, import, execution service and execution
            // details functions by name, so AddonBuilder deploys after ApiBuilder2.
            this.invokesVamsSchemaImportFunction = true;

            this.enabledFeatures.push(ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ADDON);
            // One switch per ROS 2 sub-switch that is on, so the web shows a control only for what runs.
            this.enabledFeatures.push(...assetDataCatalogRos2FeatureSwitches(props.config));
            // The catalog query kind's backend (the query function, always built with the add-on), published for
            // the kind's entry in infra/common/addonJobKinds.ts, which grants the jobs service invoke on it.
            props.jobKindResources?.addFunction(
                ASSET_DATA_CATALOG_QUERY_JOB_FUNCTION_KEY,
                assetDataCatalogBuilderNestedStack.queryFunction
            );
            // The ROS 2 job kinds' backend (exists only while a ROS 2 compute sub-switch is on), published for the
            // kinds' entries in infra/common/addonJobKinds.ts, which grant the jobs service invoke on it.
            if (assetDataCatalogBuilderNestedStack.ros2JobFunction) {
                props.jobKindResources?.addFunction(
                    ASSET_DATA_CATALOG_ROS2_JOB_FUNCTION_KEY,
                    assetDataCatalogBuilderNestedStack.ros2JobFunction
                );
            }
        }

        // Add-on switches are declared in ADDON_APP_FEATURES (common/addonAppFeatures.ts). A core
        // switch is enabled by the core stack only; publishing one from here would tell the web
        // that a core feature is deployed when it is not.
        const coreFeatures = new Set<string>(Object.values(VAMS_APP_FEATURES));
        const coreReturned = this.enabledFeatures.filter((feature) => coreFeatures.has(feature));
        if (coreReturned.length > 0) {
            throw new Error(
                `AddonBuilder: add-on stacks enabled core VAMS_APP_FEATURES values; declare add-on ` +
                    `switches in ADDON_APP_FEATURES: ${coreReturned.join(", ")}`
            );
        }

        ////////////////////////////////////////////////////////////////////////////////////
        ///Create empty lambda with no permissions in case the nested stack has no
        // other components or pipelines enables (otherwise synth will error)
        const lambdaFn = new lambda.Function(this, "AddonNestedStackEmptyLambda", {
            runtime: LAMBDA_NODE_RUNTIME,
            handler: "index.handler",
            code: lambda.Code.fromInline(
                `
                exports.handler = async function(event, context) {
                    return {
                        headers: {
                            'Content-Type': 'application/json'
                        },
                        statusCode: 400,
                        body: '',
                    };
                };
            `
            ),
            vpc:
                props.config.app.useGlobalVpc.enabled &&
                props.config.app.useGlobalVpc.useForAllLambdas
                    ? props.vpc
                    : undefined, //Use VPC when flagged to use for all lambdas
            vpcSubnets:
                props.config.app.useGlobalVpc.enabled &&
                props.config.app.useGlobalVpc.useForAllLambdas
                    ? { subnets: props.isolatedSubnets }
                    : undefined,
            timeout: cdk.Duration.seconds(1),
        });

        suppressCdkNagLambda(lambdaFn);
    }
}
