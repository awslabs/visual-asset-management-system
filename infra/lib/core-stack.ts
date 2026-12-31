/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { AspectPriority } from "aws-cdk-lib";
import { OverflowPolicyNagSuppressionAspect } from "./aspects/overflow-policy-nag.aspect";
import * as cloudTrail from "aws-cdk-lib/aws-cloudtrail";
import * as logs from "aws-cdk-lib/aws-logs";
import { ApiBuilderNestedStack } from "./nestedStacks/apiLambda/apiBuilder-nestedStack";
import { ApiBuilder2NestedStack } from "./nestedStacks/apiLambda/apiBuilder2-nestedStack";
import { ApiBuilder3NestedStack } from "./nestedStacks/apiLambda/apiBuilder3-nestedStack";
import { StorageResourcesBuilder2NestedStack } from "./nestedStacks/storage/storageBuilder2-nestedStack";
import { StorageResourcesBuilderNestedStack } from "./nestedStacks/storage/storageBuilder-nestedStack";
import { AuthBuilderNestedStack } from "./nestedStacks/auth/authBuilder-nestedStack";
import { RouteRegistry } from "./nestedStacks/apiLambda/apiRouteRegistry";
import { ResourceNameRegistry } from "./nestedStacks/resourceNames/resourceNameRegistry";
import { ResourceNamesBuilderNestedStack } from "./nestedStacks/resourceNames/resourceNamesBuilder-nestedStack";
import { buildResourceNameChunks } from "./nestedStacks/resourceNames/resourceNameChunks";
import { ApiNestedStack } from "./nestedStacks/apiLambda/api-nestedStack";
import { RestApiGatewayConstruct } from "./nestedStacks/apiLambda/constructs/rest-api-gateway-construct";
import { configureApiCloudWatchRoleReuse } from "./nestedStacks/apiLambda/constructs/api-cloudwatch-role-reuse";
import { Construct } from "constructs";
import { NagSuppressions } from "cdk-nag";
import { CustomFeatureEnabledConfigNestedStack } from "./nestedStacks/featureEnabled/custom-featureEnabled-config-nestedStack";
import { LocationServiceNestedStack } from "./nestedStacks/locationService/location-service-nestedStack";
import { SearchBuilderNestedStack } from "./nestedStacks/searchAndIndexing/searchBuilder-nestedStack";
import { StaticWebBuilderNestedStack } from "./nestedStacks/staticWebApp/staticWebBuilder-nestedStack";
import * as Config from "../config/config";
import { VAMS_APP_FEATURES } from "../common/vamsAppFeatures";
import { ADDON_FEATURES_ENABLED_ENV } from "../common/addonAppFeatures";
import { PipelineBuilderNestedStack } from "./nestedStacks/pipelines/pipelineBuilder-nestedStack";
import { LambdaLayersBuilderNestedStack } from "./nestedStacks/apiLambda/lambdaLayersBuilder-nestedStack";
import { VPCBuilderNestedStack } from "./nestedStacks/vpc/vpcBuilder-nestedStack";
import { AddonBuilderNestedStack } from "./nestedStacks/addon/addonBuilder-nestedStack";
import { CustomBuilderNestedStack } from "./nestedStacks/custom/customBuilder-nestedStack";
import { IamRoleTransform } from "./aspects/iam-role-transform.aspect";
import { LogRetentionAspect } from "./aspects/log-retention.aspect";
import { LambdaVpcEniPermissionsAspect } from "./aspects/lambda-vpc-eni-permissions.aspect";
import { StateMachineRoleSourceAccountInjector } from "./aspects/state-machine-role-source-account";
import * as s3AssetBuckets from "./helper/s3AssetBuckets";
import { Aspects } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import {
    generateUniqueNameHash,
    recordRuntimeBucketSwitch,
    suppressCdkNagLambdaFrameworkResources,
} from "./helper/security";
import { ApiOriginVerifySecretRef } from "./helper/apiOriginVerify";
import { CfnStack } from "aws-cdk-lib";

export interface EnvProps {
    env: cdk.Environment;
    stackName: string;
    // Regional-scoped WAF web ACL ARN (core region) — attaches to the API Gateway stage
    // and, for ALB deployments, the ALB. Empty string when WAF is disabled.
    ssmWafArnRegional: string;
    // CloudFront-scoped WAF web ACL ARN (us-east-1) — attaches to the CloudFront
    // distribution. Empty string when CloudFront or WAF is disabled.
    ssmWafArnCloudfront: string;
    // The API origin verification secret (ApiOriginVerifyStack). Required when CloudFront is
    // enabled; undefined otherwise.
    apiOriginVerifySecret?: ApiOriginVerifySecretRef;
    // Notification topic ARNs for external asset buckets in other Regions, created by the
    // per-Region CrossRegionBucketNotificationsStack and keyed by bucket ARN + prefix. Empty
    // (or omitted) when every asset bucket is in the deployment Region.
    crossRegionBucketTopics?: s3AssetBuckets.CrossRegionBucketTopics;
    config: Config.Config;
    description: string;
    synthesizer?: cdk.IStackSynthesizer;
}

export class CoreVAMSStack extends cdk.Stack {
    private enabledFeatures: string[] = [];
    private webAppBuildPath = "../web/dist";

    private vpc: ec2.IVpc;
    private subnetsIsolated: ec2.ISubnet[];
    private subnetsPrivate: ec2.ISubnet[];
    private subnetsPublic: ec2.ISubnet[];
    private vpceSecurityGroup: ec2.ISecurityGroup;
    private apiGatewayVpcEndpointId?: string;

    constructor(scope: Construct, id: string, props: EnvProps) {
        super(scope, id, { ...props, crossRegionReferences: true });

        // Every state machine role built by CDK keeps aws:SourceAccount beside its wildcard aws:SourceArn.
        // Registered before any construct is built: it acts when each role is constructed.
        cdk.PropertyInjectors.of(this).add(new StateMachineRoleSourceAccountInjector());

        // The asset-bucket grant helpers take no configuration: they read the run-time bucket switch from
        // here to decide whether to give a role the access tags (#1735). Recorded before anything is built.
        recordRuntimeBucketSwitch(this, props.config);

        //Add tags to stack with cdk.json "environment" settings (if defined)
        //Modify roles with cdk.json "aws" settings (if defined)
        const environments = this.node.tryGetContext("environments");
        const commonEnv = environments["common"] || undefined;
        const awsEnv = environments["aws"] || undefined;
        if (commonEnv) {
            Object.keys(commonEnv).forEach(function (key) {
                if (commonEnv[key] != "") {
                    cdk.Tags.of(scope).add(key, commonEnv[key]);
                }
            });
        }
        if (awsEnv) {
            Aspects.of(this).add(
                new IamRoleTransform(awsEnv["IamRoleNamePrefix"], awsEnv["PermissionBoundaryArn"])
            );
            //The boundary also covers the app's other stacks (WAF, API origin verification,
            //cross-Region notifications); their role names are left as they are.
            IamRoleTransform.applyPermissionsBoundary(scope, awsEnv["PermissionBoundaryArn"]);
        }

        // Apply the aspect to set log retention for all Log Groups in this stack
        Aspects.of(this).add(new LogRetentionAspect(logs.RetentionDays.ONE_YEAR));

        // CDK's overflow policies carry the cdk-nag suppressions of the role they are split from
        // (#1499). Mutating priority, so it runs on each overflow policy before cdk-nag checks it.
        Aspects.of(this).add(new OverflowPolicyNagSuppressionAspect(), {
            priority: AspectPriority.MUTATING,
        });

        // While there is a VPC, every Lambda role keeps the network interface permissions, so an update
        // that takes a function out of the VPC does not orphan its network interfaces. Runs before
        // CDK Nag so the checks see the result.
        if (props.config.app.useGlobalVpc.enabled) {
            Aspects.of(this).add(new LambdaVpcEniPermissionsAspect(), {
                priority: AspectPriority.MUTATING,
            });
        }

        //Setup GovCloud Feature Enabled
        if (props.config.app.govCloud.enabled) {
            this.enabledFeatures.push(VAMS_APP_FEATURES.GOVCLOUD);
        }

        if (props.config.app.webUi.allowUnsafeEvalFeatures) {
            this.enabledFeatures.push(VAMS_APP_FEATURES.ALLOWUNSAFEEVAL);
        }

        //Deploy VPC (nested stack)
        if (props.config.app.useGlobalVpc.enabled) {
            const vpcBuilderNestedStack = new VPCBuilderNestedStack(this, "VPCBuilder", {
                config: props.config,
            });

            this.vpc = vpcBuilderNestedStack.vpc;
            this.vpceSecurityGroup = vpcBuilderNestedStack.vpceSecurityGroup;
            this.subnetsIsolated = vpcBuilderNestedStack.isolatedSubnets;
            this.subnetsPrivate = vpcBuilderNestedStack.privateSubnets;
            this.subnetsPublic = vpcBuilderNestedStack.publicSubnets;
            this.apiGatewayVpcEndpointId = vpcBuilderNestedStack.apiGatewayVpcEndpointId;

            const vpcIdOutput = new cdk.CfnOutput(this, "VpcIdOutput", {
                value: this.vpc.vpcId,
                description: "VPC ID created or used by VAMS deployment",
            });
        }

        //Deploy Lambda Layers (nested stack)
        const lambdaLayers = new LambdaLayersBuilderNestedStack(this, "LambdaLayers", {});

        // Cross-stack resource-name registry — storage builder registers resource names,
        // the ResourceNames builder materializes them as SSM parameters. Attached to this stack so
        // publishAddonResourceName() / publishCustomResourceName() record their names in it too,
        // for the resource-name chunk parameters built at the end of this constructor.
        const resourceNameRegistry = new ResourceNameRegistry();
        ResourceNameRegistry.attach(this, resourceNameRegistry);

        //Deploy Storage Resources (nested stack)
        const storageResourcesNestedStack = new StorageResourcesBuilderNestedStack(
            this,
            "StorageResourcesBuilder",
            props.config,
            lambdaLayers.lambdaCommonBaseLayer,
            this.vpc,
            this.subnetsIsolated,
            resourceNameRegistry,
            props.crossRegionBucketTopics || {}
        );

        // Second storage stack: the home of every new storage resource (#3122). It depends on the
        // storage stack and is built before ResourceNames so the names it registers are materialised.
        // Its members are merged into the same `storageResources` object every consumer receives.
        const storageResources2NestedStack = new StorageResourcesBuilder2NestedStack(
            this,
            "StorageResourcesBuilder2",
            {
                config: props.config,
                kmsKey: storageResourcesNestedStack.storageResources.encryption.kmsKey,
                resourceNameRegistry: resourceNameRegistry,
            }
        );
        storageResources2NestedStack.addStackDependency(storageResourcesNestedStack);
        Object.assign(
            storageResourcesNestedStack.storageResources.dynamo,
            storageResources2NestedStack.storage2Resources.dynamo
        );
        // The upload session files table handle (the `uploadSessions` object exists in both or in neither:
        // both follow app.uploadSessions.enabled).
        if (storageResources2NestedStack.storage2Resources.uploadSessions) {
            Object.assign(
                storageResourcesNestedStack.storageResources.uploadSessions!,
                storageResources2NestedStack.storage2Resources.uploadSessions
            );
        }

        // Asset bucket registrations whose configured assetLayout differs from the stored layout, which
        // the deployment keeps (#1979). A root-stack output, so cdk deploy prints it.
        new cdk.CfnOutput(this, "AssetBucketLayoutWarnings", {
            value: storageResourcesNestedStack.assetBucketLayoutWarnings,
            description:
                "Asset bucket registrations whose assetLayout in the configuration differs from the stored layout, which is kept ('none' when every one matches)",
        });

        //Deploy Resource Names SSM Parameters (nested stack). Deploys directly after storage
        //and before the downstream Lambda-bearing stacks so the parameters exist before any of
        //their functions resolve them, and so the parameter-creation burst does not race other
        //stacks' SSM writes (shared PutParameter rate limit). Storage is the exception: it holds
        //the bucket-sync Lambdas and cannot depend on this stack, since this stack depends on it,
        //so a bucket-sync invocation arriving before the parameters exist fails at initialization
        //and is retried from its SQS queue.
        const resourceNamesNestedStack = new ResourceNamesBuilderNestedStack(
            this,
            "ResourceNamesBuilder",
            {
                config: props.config,
                resourceNameRegistry: resourceNameRegistry,
            }
        );
        resourceNamesNestedStack.addStackDependency(storageResourcesNestedStack);
        resourceNamesNestedStack.addStackDependency(storageResources2NestedStack);

        //Setup cloud trail and log groups (if enabled)
        if (props.config.app.addStackCloudTrailLogs) {
            const trailLogGroup = new logs.LogGroup(this, "CloudTrailLogGroup", {
                logGroupName:
                    "/aws/vendedlogs/VAMSCloudTrailLogs" +
                    generateUniqueNameHash(
                        props.config.env.coreStackName,
                        props.config.env.account,
                        "VAMSCloudTrailLogs",
                        10
                    ),
                // No encryptionKey: this log group lives in the root stack, so consuming the shared key
                // from the storage nested stack forms a circular dependency between the root stack and
                // every nested stack in it. Encrypted under the CloudWatch Logs AWS-managed key instead.
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            });

            const trail = new cloudTrail.Trail(this, "CloudTrail-VAMS", {
                isMultiRegionTrail: false,
                bucket: storageResourcesNestedStack.storageResources.s3.accessLogsBucket,
                s3KeyPrefix: "cloudtrail-logs",
                sendToCloudWatchLogs: true, //AppSec requirements
                cloudWatchLogGroup: trailLogGroup, //AppSec requirements
            });
            trail.logAllLambdaDataEvents();
            trail.logAllS3DataEvents();
        }

        //Select auth provider
        if (props.config.app.authProvider.useCognito.enabled) {
            this.enabledFeatures.push(VAMS_APP_FEATURES.AUTHPROVIDER_COGNITO);
        } else if (props.config.app.authProvider.useExternalOAuthIdp.enabled) {
            this.enabledFeatures.push(VAMS_APP_FEATURES.AUTHPROVIDER_EXTERNALOAUTHIDP);
        }

        //See if we have enabled SAML settings
        if (props.config.app.authProvider.useCognito.useSaml) {
            this.enabledFeatures.push(VAMS_APP_FEATURES.AUTHPROVIDER_COGNITO_SAML);
        }

        //See if we have enabled OIDC settings (mutually exclusive with SAML)
        if (props.config.app.authProvider.useCognito.useOidc) {
            this.enabledFeatures.push(VAMS_APP_FEATURES.AUTHPROVIDER_COGNITO_OIDC);
        }

        //Setup Auth (Nested Stack)
        const authBuilderNestedStack = new AuthBuilderNestedStack(this, "AuthBuilder", {
            lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
            storageResources: storageResourcesNestedStack.storageResources,
            config: props.config,
            vpc: this.vpc,
            subnets: this.subnetsIsolated,
        });
        authBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
        authBuilderNestedStack.addStackDependency(storageResources2NestedStack);
        authBuilderNestedStack.addStackDependency(resourceNamesNestedStack);

        //Ignore stacks if we are only loading context (mostly for Imported VPC)
        let staticWebBuilderNestedStack: StaticWebBuilderNestedStack | undefined;
        if (!props.config.env.loadContextIgnoreVPCStacks) {
            // Cross-stack route registry — populated by all API-contributing stacks,
            // rendered into a single REST API by the RestApi stack (ApiNestedStack, built last).
            const apiRouteRegistry = new RouteRegistry();

            //Deploy Backend API framework (nested stack)
            const apiBuilderNestedStack = new ApiBuilderNestedStack(
                this,
                "ApiBuilder",
                props.config,
                apiRouteRegistry,
                storageResourcesNestedStack.storageResources,
                authBuilderNestedStack.authResources,
                lambdaLayers.lambdaCommonBaseLayer,
                this.vpc,
                this.subnetsIsolated
            );
            apiBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
            apiBuilderNestedStack.addStackDependency(storageResources2NestedStack);
            apiBuilderNestedStack.addStackDependency(resourceNamesNestedStack);

            //Deploy Backend API framework - secondary stack (nested stack).
            //Holds API domains moved out of ApiBuilder to keep both stacks clear of the
            //per-template CloudFormation ceilings (500 resources, 1 MB template body).
            //Add new API endpoints here. See "API Stack Ceilings" in infra/CLAUDE.md.
            const apiBuilder2NestedStack = new ApiBuilder2NestedStack(this, "ApiBuilder2", {
                config: props.config,
                registry: apiRouteRegistry,
                storageResources: storageResourcesNestedStack.storageResources,
                lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
                vpc: this.vpc,
                subnets: this.subnetsIsolated,
                // Shared functions built in ApiBuilder that the workflow/pipeline/execution domain in
                // ApiBuilder2 depends on: the metadata service and the upload-file lambda.
                metadataServiceFunction: apiBuilderNestedStack.metadataServiceFunction,
                uploadFileFunction: apiBuilderNestedStack.uploadFileFunction,
                sendEmailFunction: apiBuilderNestedStack.sendEmailFunction,
            });
            apiBuilder2NestedStack.addStackDependency(storageResourcesNestedStack);
            apiBuilder2NestedStack.addStackDependency(storageResources2NestedStack);
            apiBuilder2NestedStack.addStackDependency(resourceNamesNestedStack);
            apiBuilder2NestedStack.addStackDependency(apiBuilderNestedStack);

            //Deploy Backend API framework - third stack (nested stack), only when audit log search is on
            //(app.auditLogging.search.enabled, default true; false in the EU Sovereign template) or
            //buckets can be registered at run time (app.assetBuckets.runtimeRegistration.enabled,
            //default false). Holds the audit log search Lambda and its /audit routes and the bucket
            //registration Lambda and its /buckets/register and /buckets/{bucketId} routes (kept out of
            //ApiBuilder2 to leave that template headroom under the 1,000,000 byte limit). It needs only
            //the storage tables and the resource-name parameters, not the other API stacks. With both
            //switches off the stack is not built; with one off, that service's Lambda, routes and IAM
            //are not built (nor, for audit search, the handle table in the storage stack).
            const auditSearchEnabled = Config.isAuditSearchEnabled(props.config);
            const runtimeBucketsEnabled = Config.isRuntimeBucketsEnabled(props.config);
            // The resumable upload session service and its cleanup function (app.uploadSessions.enabled)
            // are built in the same stack, so it exists when either feature is on.
            const uploadSessionsEnabled = Config.isUploadSessionsEnabled(props.config);
            let apiBuilder3NestedStack: ApiBuilder3NestedStack | undefined;
            if (auditSearchEnabled || runtimeBucketsEnabled || uploadSessionsEnabled) {
                apiBuilder3NestedStack = new ApiBuilder3NestedStack(this, "ApiBuilder3", {
                    config: props.config,
                    registry: apiRouteRegistry,
                    storageResources: storageResourcesNestedStack.storageResources,
                    lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
                    vpc: this.vpc,
                    subnets: this.subnetsIsolated,
                    auditSearchEnabled: auditSearchEnabled,
                    runtimeBucketsEnabled: runtimeBucketsEnabled,
                    // The finaliser invokes the subscription email function built in ApiBuilder, as
                    // the upload function does (ApiBuilder never references ApiBuilder3: no cycle).
                    sendEmailFunction: apiBuilderNestedStack.sendEmailFunction,
                });
                apiBuilder3NestedStack.addStackDependency(storageResourcesNestedStack);
                apiBuilder3NestedStack.addStackDependency(storageResources2NestedStack);
                apiBuilder3NestedStack.addStackDependency(apiBuilderNestedStack);
                apiBuilder3NestedStack.addStackDependency(resourceNamesNestedStack);
            }
            if (auditSearchEnabled) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.AUDITLOGSEARCH);
            }
            if (runtimeBucketsEnabled) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.RUNTIMEBUCKETS);
            }

            //Deploy OpenSearch Serverless (nested stack)
            const searchBuilderNestedStack = new SearchBuilderNestedStack(
                this,
                "SearchBuilder",
                props.config,
                apiRouteRegistry,
                storageResourcesNestedStack.storageResources,
                lambdaLayers.lambdaCommonBaseLayer,
                this.vpc,
                this.subnetsIsolated,
                apiBuilder2NestedStack.executeWorkflowV2FunctionName
            );
            searchBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
            searchBuilderNestedStack.addStackDependency(storageResources2NestedStack);
            searchBuilderNestedStack.addStackDependency(resourceNamesNestedStack);
            // The system-workflow launcher invokes the execute-workflow lambda built in ApiBuilder2.
            searchBuilderNestedStack.addStackDependency(apiBuilder2NestedStack);

            //Set feature for no opensearch in neither provisioned or serverless selected
            if (
                !props.config.app.openSearch.useProvisioned.enabled &&
                !props.config.app.openSearch.useServerless.enabled
            ) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.NOOPENSEARCH);
            }

            //Natural-language file search. The web and CLI gate the NLP search surfaces on this switch,
            //independently of NOOPENSEARCH: a deployment may publish both, either, or neither.
            if (props.config.app.vectorSearch.enabled) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.VECTORSEARCH);
            }

            ///Optional Pipelines (Nested Stack)
            const pipelineBuilderNestedStack = new PipelineBuilderNestedStack(
                this,
                "PipelineBuilder",
                {
                    ...props,
                    config: props.config,
                    storageResources: storageResourcesNestedStack.storageResources,
                    lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
                    vpc: this.vpc,
                    vpceSecurityGroup: this.vpceSecurityGroup,
                    isolatedSubnets: this.subnetsIsolated,
                    privateSubnets: this.subnetsPrivate,
                    importGlobalPipelineWorkflowV2FunctionName:
                        apiBuilder2NestedStack.importGlobalPipelineWorkflowV2FunctionName,
                }
            );
            pipelineBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
            pipelineBuilderNestedStack.addStackDependency(storageResources2NestedStack);
            // The V2 vamsSchema registration CRs invoke the import lambda built in ApiBuilder2.
            pipelineBuilderNestedStack.addStackDependency(apiBuilder2NestedStack);
            // The vector reindexer enqueues launches of the system GenAI metadata workflow, which the
            // pipeline stack's vamsSchema registration writes; with reindexOnCdkDeploy the search stack's
            // custom resource reads that row during the deploy, so the pipeline stack must land first.
            // The reindexer exists whenever the system pipeline is on and registered, vector search on
            // or off, so the same ordering holds for both. Neither stack consumes the other's outputs,
            // so the ordering introduces no cycle.
            if (Config.systemWorkflowReindexerEnabled(props.config)) {
                searchBuilderNestedStack.addStackDependency(pipelineBuilderNestedStack);
            }

            ///Optional Addons (Nested Stack)
            const addonBuilderNestedStack = new AddonBuilderNestedStack(this, "AddonBuilder", {
                ...props,
                config: props.config,
                storageResources: storageResourcesNestedStack.storageResources,
                lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
                vpc: this.vpc,
                vpceSecurityGroup: this.vpceSecurityGroup,
                isolatedSubnets: this.subnetsIsolated,
                privateSubnets: this.subnetsPrivate,
                registry: apiRouteRegistry,
                // The API key service built in ApiBuilder; an add-on that mints temporary session
                // keys invokes it.
                apiKeyServiceFunction: apiBuilderNestedStack.apiKeyServiceFunction,
                importGlobalPipelineWorkflowV2FunctionName:
                    apiBuilder2NestedStack.importGlobalPipelineWorkflowV2FunctionName,
            });
            addonBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
            addonBuilderNestedStack.addStackDependency(storageResources2NestedStack);
            addonBuilderNestedStack.addStackDependency(resourceNamesNestedStack);
            // An add-on stack that invokes the API key service Lambda built in ApiBuilder deploys after
            // it. RestApi already depends on both, so the order stays ApiBuilder -> AddonBuilder ->
            // RestApi. With no such add-on enabled, AddonBuilder keeps its two dependencies above.
            if (addonBuilderNestedStack.usesApiKeyService) {
                addonBuilderNestedStack.addStackDependency(apiBuilderNestedStack);
            }
            // An add-on pipeline's V2 vamsSchema registration CRs invoke the import lambda built in
            // ApiBuilder2.
            if (addonBuilderNestedStack.invokesVamsSchemaImportFunction) {
                addonBuilderNestedStack.addStackDependency(apiBuilder2NestedStack);
            }

            this.enabledFeatures.push(...addonBuilderNestedStack.enabledFeatures);

            // The Lambdas that list API routes and permission object types (the constraint editor's
            // lists and the allowed-route checks) leave out the entries of an add-on this deployment
            // does not build. The value is a plain string, so it adds no cross-stack reference.
            // The audit log search switch (a core feature gated like an add-on, so its /audit routes
            // leave the listings when it is off) is carried in the same list.
            // Natural-language search (app.vectorSearch.enabled) is another such core feature: its
            // POST /search/nlp route exists only when it is on (SearchBuilderNestedStack). So is
            // run-time bucket registration (app.assetBuckets.runtimeRegistration.enabled): its
            // /buckets/register and /buckets/{bucketId} routes exist only when it is on (ApiBuilder3).
            // Resumable upload sessions (app.uploadSessions.enabled) are the third: their /uploads/sessions
            // routes leave the listings when the feature is off.
            const addonFeaturesEnabled = [
                ...addonBuilderNestedStack.enabledFeatures,
                ...(auditSearchEnabled ? [VAMS_APP_FEATURES.AUDITLOGSEARCH] : []),
                ...(runtimeBucketsEnabled ? [VAMS_APP_FEATURES.RUNTIMEBUCKETS] : []),
                ...(uploadSessionsEnabled ? [VAMS_APP_FEATURES.UPLOADSESSIONS] : []),
                ...(props.config.app.vectorSearch.enabled ? [VAMS_APP_FEATURES.VECTORSEARCH] : []),
            ].join(",");
            for (const listingFunction of [
                ...apiBuilderNestedStack.addonFeatureListingFunctions,
                ...apiBuilder2NestedStack.addonFeatureListingFunctions,
            ]) {
                listingFunction.addEnvironment(ADDON_FEATURES_ENABLED_ENV, addonFeaturesEnabled);
            }

            ///Fork extension point (Nested Stack; resources defined in custom/customResources.ts)
            const customBuilderNestedStack = new CustomBuilderNestedStack(this, "CustomBuilder", {
                config: props.config,
                storageResources: storageResourcesNestedStack.storageResources,
                lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
                vpc: this.vpc,
                isolatedSubnets: this.subnetsIsolated,
                privateSubnets: this.subnetsPrivate,
                registry: apiRouteRegistry,
            });
            customBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
            customBuilderNestedStack.addStackDependency(storageResources2NestedStack);
            customBuilderNestedStack.addStackDependency(resourceNamesNestedStack);
            this.enabledFeatures.push(...customBuilderNestedStack.enabledFeatures);

            // Deadline Cloud pipeline execution-type support (createJob workflow task
            // states + the job-callback lambda deployed in the API builder stack).
            if (props.config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.DEADLINECLOUD_PIPELINES);
            }

            // Download as Zip: the zipArchive system pipeline and the web/CLI capability. The job table,
            // lifecycle rule and routes deploy regardless; the routes answer 404 while this is off.
            if (props.config.app.pipelines.useZipDownloads.enabled) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.ZIPDOWNLOADS);
            }

            // Resumable upload sessions: the capability marker clients read from /secure-config. Pushed only
            // when app.uploadSessions.enabled is true; the files table, finaliser queue and alarms follow
            // the same switch (storageBuilder-nestedStack.ts).
            if (Config.isUploadSessionsEnabled(props.config)) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.UPLOADSESSIONS);
            }

            // Workflow execution run cap and fair queue: the queue table, promoter and sweeper deploy only
            // with this on, and the launch path takes no queue code path without it.
            if (props.config.app.workflows?.executionQueue?.enabled) {
                this.enabledFeatures.push(VAMS_APP_FEATURES.WORKFLOWQUEUE);
            }

            // Build the API stack last (after all registrars have contributed routes).
            //
            // A CloudFront deployment forwards API requests with the origin verification header, which
            // the REST authorizer and the regional web ACL read; both entry points (bin/infra.ts and the
            // T1 harness) pass the secret through buildApiOriginVerifyStack.
            if (props.config.app.useCloudFront.enabled && !props.apiOriginVerifySecret) {
                throw new Error(
                    "CoreVAMSStack: app.useCloudFront.enabled requires apiOriginVerifySecret, the " +
                        "secret of the stack buildApiOriginVerifyStack() creates (lib/apiOriginVerify-stack.ts)."
                );
            }
            const apiNestedStack = new ApiNestedStack(this, "RestApi", {
                ...props,
                config: props.config,
                authResources: authBuilderNestedStack.authResources,
                storageResources: storageResourcesNestedStack.storageResources,
                lambdaAuthorizerLayer: lambdaLayers.lambdaAuthorizerLayer,
                registry: apiRouteRegistry,
                vpc: this.vpc,
                subnets: this.subnetsIsolated,
                vamsCreatedApiGatewayVpcEndpointId: this.apiGatewayVpcEndpointId,
                wafArn: props.ssmWafArnRegional,
                apiOriginVerifySecret: props.apiOriginVerifySecret,
            });
            // A fresh deploy reuses a retained API Gateway account CloudWatch role of the same
            // name instead of failing on it; a stack that already exists keeps its own role.
            if (apiNestedStack.apiImplementation instanceof RestApiGatewayConstruct) {
                configureApiCloudWatchRoleReuse(
                    this,
                    apiNestedStack.apiImplementation.restApi,
                    awsEnv ? awsEnv["IamRoleNamePrefix"] : undefined,
                    props.config.app.iamRoleConfig?.useCustomVamsStackRoles === true
                );
            }
            apiNestedStack.addStackDependency(storageResourcesNestedStack);
            apiNestedStack.addStackDependency(storageResources2NestedStack);
            apiNestedStack.addStackDependency(authBuilderNestedStack);
            apiNestedStack.addStackDependency(apiBuilderNestedStack);
            apiNestedStack.addStackDependency(apiBuilder2NestedStack);
            if (apiBuilder3NestedStack) {
                apiNestedStack.addStackDependency(apiBuilder3NestedStack);
            }
            apiNestedStack.addStackDependency(searchBuilderNestedStack);
            apiNestedStack.addStackDependency(addonBuilderNestedStack);
            apiNestedStack.addStackDependency(customBuilderNestedStack);

            //Deploy Static Website and any API proxies (nested stack; after REST API for apiUrl)
            if (Config.webDistributionEnabled(props.config)) {
                staticWebBuilderNestedStack = new StaticWebBuilderNestedStack(this, "StaticWeb", {
                    config: props.config,
                    vpc: this.vpc,
                    subnetsIsolated: this.subnetsIsolated,
                    subnetsPublic: this.subnetsPublic,
                    webAppBuildPath: this.webAppBuildPath,
                    apiUrl: apiNestedStack.apiEndpoint,
                    storageResources: storageResourcesNestedStack.storageResources,
                    ssmWafArnCloudfront: props.ssmWafArnCloudfront,
                    ssmWafArnRegional: props.ssmWafArnRegional,
                    authResources: authBuilderNestedStack.authResources,
                    lambdaCommonBaseLayer: lambdaLayers.lambdaCommonBaseLayer,
                    apiOriginVerifySecret: props.apiOriginVerifySecret,
                });
                staticWebBuilderNestedStack.addStackDependency(storageResourcesNestedStack);
                staticWebBuilderNestedStack.addStackDependency(storageResources2NestedStack);
                staticWebBuilderNestedStack.addStackDependency(apiNestedStack);
                staticWebBuilderNestedStack.addStackDependency(authBuilderNestedStack);

                //Set features
                if (props.config.app.useCloudFront.enabled) {
                    this.enabledFeatures.push(VAMS_APP_FEATURES.CLOUDFRONTDEPLOY);
                }

                if (props.config.app.useAlb.enabled) {
                    this.enabledFeatures.push(VAMS_APP_FEATURES.ALBDEPLOY);
                }

                //Write final output configurations (pulling forward from static web nested stacks)
                const endPointURLParamsOutput = new cdk.CfnOutput(
                    this,
                    "WebsiteEndpointURLOutput",
                    {
                        value: staticWebBuilderNestedStack.endpointURL,
                        description: "Website endpoint URL",
                    }
                );

                const webAppS3BucketNameParamsOutput = new cdk.CfnOutput(
                    this,
                    "WebAppS3BucketNameOutput",
                    {
                        value: staticWebBuilderNestedStack.webAppBucket.bucketName,
                        description: "S3 Bucket for static web app files",
                    }
                );

                if (props.config.app.useAlb.enabled) {
                    const albEndpointOutput = new cdk.CfnOutput(this, "AlbEndpointOutput", {
                        value: staticWebBuilderNestedStack.albEndpoint,
                        description:
                            "ALB DNS Endpoint to use for primary domain host DNS routing to static web site",
                    });
                }
            }

            //Write final output configurations (pulling forward from nested stacks)
            // The stage-INCLUSIVE invoke URL, because this output is read by a human and handed to a
            // client (`vamscli setup <url>`), not used as an origin.
            //
            // `apiEndpoint` is a bare hostname with no scheme and no stage. Amazon API Gateway reads the
            // first path segment as the deployment stage, so a client configured with the bare host asks
            // for a stage that does not exist and every request is answered 403 {"message":"Forbidden"}
            // before any authorizer runs — indistinguishable from a permission denial. Publishing the
            // bare form here is how that misconfiguration is created.
            //
            // `apiEndpoint` is still correct for the OTHER consumer: StaticWeb passes it to
            // `cloudfrontOrigins.HttpOrigin(...)` and to the ALB listener rules' `host:`, both of which
            // take a domain name, and `security.ts` prefixes the scheme itself. This is a per-consumer
            // distinction rather than one wrong member.
            const gatewayURLParamsOutput = new cdk.CfnOutput(this, "APIGatewayEndpointOutput", {
                value: `${apiNestedStack.invokeUrlWithStage}`,
                description: "API Gateway endpoint (stage-inclusive invoke URL)",
            });

            const apiCustomDomainHost = Config.apiCustomDomainHost(props.config);
            if (apiCustomDomainHost && apiNestedStack.customDomainTarget) {
                new cdk.CfnOutput(this, "ApiCustomDomainUrl", {
                    value: `https://${apiCustomDomainHost}/${apiNestedStack.stageName}/`,
                    description: "API custom domain base URL (stage-inclusive)",
                });
                new cdk.CfnOutput(this, "ApiCustomDomainTarget", {
                    value: apiNestedStack.customDomainTarget,
                    description:
                        "Regional domain name to point the API custom domain host's DNS record at",
                });
            }

            const importGlobalPipelineWorkflowFunctionNameOutput = new cdk.CfnOutput(
                this,
                "ImportGlobalPipelineWorkflowFunctionNameOutput",
                {
                    value: apiBuilder2NestedStack.importGlobalPipelineWorkflowV2FunctionName,
                    description:
                        "Lambda function name for importing global pipelines and workflows from IaC deployments",
                }
            );

            if (searchBuilderNestedStack.reindexerFunctionName) {
                const reindexerFunctionNameOutput = new cdk.CfnOutput(
                    this,
                    "OpenSearchReindexerFunctionNameOutput",
                    {
                        value: searchBuilderNestedStack.reindexerFunctionName,
                        description:
                            "Lambda function name for the OpenSearch reindexer (used by data-migration scripts)",
                    }
                );
            }

            let useCasefunctionNumber = 1;
            for (const pipelineVamsExecuteLambdaFunction of [
                ...pipelineBuilderNestedStack.pipelineVamsLambdaFunctionNames,
                ...addonBuilderNestedStack.pipelineVamsLambdaFunctionNames,
            ]) {
                const pipelineVamsExecuteLambdaFunctionOutput = new cdk.CfnOutput(
                    this,
                    `VamsPipelineExecuteLambdaFunctionOutput_${useCasefunctionNumber}`,
                    {
                        value: pipelineVamsExecuteLambdaFunction,
                        description: "Use-case Pipeline - VAMS Execute Lambda Function to Register",
                    }
                );
                useCasefunctionNumber = useCasefunctionNumber + 1;
            }

            //Nag supressions
            const refactorPaths = [`/${props.stackName}/ApiBuilder2/VAMSWorkflowIAMRole/Resource`];

            for (const path of refactorPaths) {
                const reason = `Intention is to refactor this model away moving forward
                so that this type of access is not required within the stack.
                Customers are advised to isolate VAMS to its own account in test and prod
                as a substitute to tighter resource access.`;
                NagSuppressions.addResourceSuppressionsByPath(
                    this,
                    path,
                    [
                        {
                            id: "AwsSolutions-IAM5",
                            reason: reason,
                        },
                        {
                            id: "AwsSolutions-IAM4",
                            reason: reason,
                        },
                    ],
                    true
                );
            }
        }

        //Deploy Location Services (Nested Stack) and setup feature enabled
        if (props.config.app.useLocationService.enabled) {
            const locationServiceNestedStack = new LocationServiceNestedStack(
                this,
                "LocationService",
                {
                    config: props.config,
                    allowedWebOrigins: staticWebBuilderNestedStack?.webOrigins,
                }
            );
            if (staticWebBuilderNestedStack) {
                locationServiceNestedStack.addStackDependency(staticWebBuilderNestedStack);
            }

            this.enabledFeatures.push(VAMS_APP_FEATURES.LOCATIONSERVICES);
        }

        //Deploy Enabled Feature Tracking (Nested Stack)
        const customFeatureEnabledConfigNestedStack = new CustomFeatureEnabledConfigNestedStack(
            this,
            "CustomFeatureEnabledConfig",
            {
                appFeatureEnabledTable:
                    storageResourcesNestedStack.storageResources.dynamo
                        .appFeatureEnabledStorageTable,
                featuresEnabled: this.enabledFeatures,
                kmsKey: storageResourcesNestedStack.storageResources.encryption.kmsKey,
            }
        );

        //Resource-name chunk parameters: every registered name again, as JSON in a few numbered
        //parameters, so a Lambda cold start reads them all in one GetParameters call per 10 chunks.
        //Built last, once every stack that publishes resource names (core, add-on, custom) exists.
        //Every chunk is a resource of this root stack, so a layout change (an add-on turned on or
        //off, more core names) only updates a chunk in place and never moves one between stacks.
        buildResourceNameChunks({
            config: props.config,
            registry: resourceNameRegistry,
            scope: this,
            coreSource: resourceNamesNestedStack,
        });

        const resourceNamesSSMParamPrefixOutput = new cdk.CfnOutput(
            this,
            "ResourceNamesSSMParamPrefixOutput",
            {
                value: props.config.resourceNamesSSMParamPrefix,
                description:
                    "SSM Parameter Store prefix for deployment resource names (tables, buckets, log groups, migration tooling)",
            }
        );

        //Write final output configurations (pulling forward from nested stacks)
        if (storageResourcesNestedStack.storageResources.encryption.kmsKey) {
            const kmsEncryptionKeyOutput = new cdk.CfnOutput(this, "KMSEncryptionKeyARNOutput", {
                value: storageResourcesNestedStack.storageResources.encryption.kmsKey!.keyArn,
                description: "VAMS KMS Encryption key ARN used",
            });
        }

        if (props.config.app.authProvider.useCognito.enabled) {
            const authCognitoUserPoolIdParamsOutput = new cdk.CfnOutput(
                this,
                "AuthCognito_UserPoolId",
                {
                    value: authBuilderNestedStack.authResources.cognito.userPoolId,
                }
            );
            const authCognitoIdentityPoolIdParamsOutput = new cdk.CfnOutput(
                this,
                "AuthCognito_IdentityPoolId",
                {
                    value: authBuilderNestedStack.authResources.cognito.identityPoolId,
                }
            );
            const authCognitoUserWebClientIdParamsOutput = new cdk.CfnOutput(
                this,
                "AuthCognito_WebClientId",
                {
                    value: authBuilderNestedStack.authResources.cognito.webClientId,
                }
            );
        }

        const assetBucketRecords = s3AssetBuckets.getS3AssetBucketRecords();
        let assetBucketIndex = 0;
        for (const record of assetBucketRecords) {
            const assetBucketOutput = new cdk.CfnOutput(
                this,
                "AssetS3BucketNameOutput" + assetBucketIndex,
                {
                    value: record.bucket.bucketName,
                    description: "S3 bucket for asset storage - IndexCount:" + assetBucketIndex,
                }
            );
            assetBucketIndex = assetBucketIndex + 1;
        }

        const assetAuxiliaryBucketOutput = new cdk.CfnOutput(
            this,
            "AssetAuxiliaryS3BucketNameOutput",
            {
                value: storageResourcesNestedStack.storageResources.s3.assetAuxiliaryBucket
                    .bucketName,
                description:
                    "S3 bucket for auto-generated auxiliary working objects associated with asset storage to include auto-generated previews, visualizer files, temporary storage for pipelines",
            }
        );

        const artefactsBucketOutput = new cdk.CfnOutput(this, "ArtefactsS3BucketNameOutput", {
            value: storageResourcesNestedStack.storageResources.s3.artefactsBucket.bucketName,
            description: "S3 bucket for template notebooks",
        });

        //Add tags to stack
        cdk.Tags.of(this).add("vams:stackname", props.stackName);

        //Add for Systems Manager->Application Manager Cost Tracking for main VAMS Stack
        //TODO: Figure out why tag is not getting added to stack
        cdk.Tags.of(this).add("AppManagerCFNStackKey", this.stackId, {
            includeResourceTypes: ["AWS::CloudFormation::Stack"],
        });

        //Global Nag Supressions
        this.node.findAll().forEach((item) => {
            if (item instanceof cdk.aws_lambda.Function) {
                const fn = item as cdk.aws_lambda.Function;
                //console.log(fn.runtime.name)
                // python3.11 + 3.13 suppressed for CDK Bucket Deployment which is fixed to python 3.11 (https://docs.aws.amazon.com/cdk/api/v2/python/aws_cdk.aws_s3_deployment/README.html)
                // python3.12 suppressed for all other lambdas. Latest version for non-breaking changes as of 03/2026.
                // nodejs18.x suppressed for use of custom resource to deploy saml in CustomCognitoConfigConstruct
                // nodejs20.x + nodejs22.x suppressed for use of custom resource to deploy saml in CustomCognitoConfigConstruct
                // nodejs24.x suppressed for the CDK framework handlers (cr.Provider, AwsCustomResource), whose runtime the CDK sets
                if (
                    fn.runtime.name === "python3.11" ||
                    fn.runtime.name === "python3.12" ||
                    fn.runtime.name === "python3.13" ||
                    fn.runtime.name === "nodejs18.x" ||
                    fn.runtime.name === "nodejs20.x" ||
                    fn.runtime.name === "nodejs22.x" ||
                    fn.runtime.name === "nodejs24.x"
                ) {
                    //console.log(item.node.path,fn.runtime.name)
                    NagSuppressions.addResourceSuppressions(fn, [
                        {
                            id: "AwsSolutions-L1",
                            reason: "Accepted: Python 3.12 or Node.js 22 (VAMS-tested), or a runtime CDK pins.",
                        },
                    ]);
                }
                return;
            }
            return;
        });

        // NOTE: The Lambda IAM4/IAM5 suppressions (AWSLambdaBasicExecutionRole,
        // AWSLambdaVPCAccessExecutionRole, and wildcard KMS actions) were previously applied
        // here at the stack level with applyToChildren=true. That stamped suppression metadata
        // onto every resource in every nested stack and bloated the synthesized templates.
        // Authored Lambda functions are now suppressed per-function via suppressCdkNagLambda()
        // in the lambda builders. The call below covers only the IAM roles/policies generated by
        // CDK framework constructs (custom-resource providers, bucket deployments, etc.) and VAMS
        // custom-resource roles, which the per-function helper cannot reach — keeping the
        // suppression metadata scoped to the few resources that actually need it.
        suppressCdkNagLambdaFrameworkResources(this);
    }
}
