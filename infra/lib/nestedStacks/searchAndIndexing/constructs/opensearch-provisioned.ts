/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Construct } from "constructs";
import { IAMArn, Service, Partition } from "../../../helper/service-helper";
import { NagSuppressions } from "cdk-nag";
import { CfnOutput, CustomResource } from "aws-cdk-lib";
import * as cr from "aws-cdk-lib/custom-resources";
import { vamsAwsCustomResource } from "../../../helper/customResourceRole";
import * as path from "path";
import { LAMBDA_NODE_RUNTIME } from "../../../../config/config";
import { Port, SecurityGroup, Vpc } from "aws-cdk-lib/aws-ec2";
import * as Config from "../../../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as lambda from "aws-cdk-lib/aws-lambda";
import {
    generateUniqueNameHash,
    kmsKeyLambdaPermissionAddToResourcePolicy,
    schemaDeploySsmParameterArns,
} from "../../../helper/security";
import * as logs from "aws-cdk-lib/aws-logs";
import * as iam from "aws-cdk-lib/aws-iam";
import { storageResources } from "../../storage/storageBuilder-nestedStack";
import * as njslambda from "aws-cdk-lib/aws-lambda-nodejs";

export interface OpensearchProvisionedConstructProps {
    storageResources: storageResources;
    config: Config.Config;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    dataNodeInstanceType?: string;
    dataNodesCount?: number;
    masterNodeInstanceType?: string;
    masterNodesCount?: number;
    ebsVolumeSize?: number;
    ebsVolumeType?: cdk.aws_ec2.EbsDeviceVolumeType;
    zoneAwareness?: cdk.aws_opensearchservice.ZoneAwarenessConfig;
    availabilityZoneCount?: number;
    multiAzWithStandbyEnabled?: boolean;
    numberOfShards?: number;
}

const defaultProps: Partial<OpensearchProvisionedConstructProps> = {
    masterNodeInstanceType: "r7g.large.search",
    dataNodeInstanceType: "r7g.large.search",
    masterNodesCount: 3, //Minimum of 3
    //dataNodesCount intentionally not defaulted here: it is derived from availabilityZoneCount in
    //the constructor so it stays valid for the zone-awareness mode (multiple of 3 for Multi-AZ with
    //Standby at 3 AZs, an even count for 2 AZs).
    ebsVolumeSize: 120,
    ebsVolumeType: cdk.aws_ec2.EbsDeviceVolumeType.GENERAL_PURPOSE_SSD_GP3,
    availabilityZoneCount: 2,
};

/*
Deploys an Amazon Opensearch Domain
*/
export class OpensearchProvisionedConstruct extends Construct {
    public aosName: string;
    /**
     * The custom resource that writes the index-name/endpoint SSM parameters and creates the
     * indexes. Exposed so a consumer can order itself after it: the reindexer reads those
     * parameters to learn which indexes to fill, and CloudFormation gives two custom resources with
     * no declared dependency no particular order (root CLAUDE.md Rule 9). Running first, the
     * reindexer either reads a stale index name and fills an index nothing searches, or fails
     * against an index that does not exist yet and rolls the stack back.
     */
    public schemaDeployResource: CustomResource;

    public domain: cdk.aws_opensearchservice.Domain;
    public domainEndpoint: string;
    config: Config.Config;

    constructor(scope: Construct, name: string, props: OpensearchProvisionedConstructProps) {
        super(scope, name);
        props = { ...defaultProps, ...props };

        this.aosName = name;

        this.config = props.config;

        // The domain runs zone-aware across availabilityZoneCount zones. A 3-AZ domain runs as Multi-AZ
        // with Standby (production posture); a 2-AZ domain runs without Standby. Multi-AZ with Standby
        // requires every index to have copies in a multiple of 3, so it is only enabled at 3 AZs (where
        // 3 data nodes + 2 replicas = 3 copies satisfy that requirement). The default availabilityZoneCount
        // of 2 keeps Standby off, so existing 2-AZ deployments are unchanged.
        const availabilityZoneCount = props.availabilityZoneCount!;
        const multiAzWithStandbyEnabled =
            props.multiAzWithStandbyEnabled ?? availabilityZoneCount === 3;
        // One data node per AZ (2 for a 2-AZ domain, 3 for a 3-AZ domain — a multiple of 3 for Standby).
        const dataNodesCount = props.dataNodesCount ?? availabilityZoneCount;
        // Index copies (primary + replicas) must be a multiple of 3 for Multi-AZ with Standby, so use
        // 2 replicas (3 copies) when Standby is on; otherwise keep 0 replicas. Threaded to the schema-deploy custom resource.
        const numberOfReplicas = multiAzWithStandbyEnabled ? 2 : 0;
        // Primary shard count per index. Defaults to 1. Larger indexes
        // (roughly >60 GB / ~3M records) should increase this; changing it requires re-creating the index.
        const numberOfShards = props.numberOfShards ?? 1;

        //https://github.com/aws-samples/opensearch-vpc-cdk/blob/main/lib/opensearch-vpc-cdk-stack.ts

        // Service-linked role for Amazon OpenSearch Service. The domain cannot be created in a VPC until the
        // "AWSServiceRoleForAmazonOpenSearchService" service-linked role exists in the account.
        //
        // Create it idempotently with a deploy-time custom resource: CreateServiceLinkedRole creates the role
        // when missing and returns InvalidInput ("has been taken in this account") when it already exists, so
        // we ignore InvalidInput to make the call a safe check-or-create. The partition-aware OpenSearch
        // service principal is resolved via the service helper.
        const openSearchServicePrincipal = Service("ES").PrincipalString;
        const serviceLinkedRole = vamsAwsCustomResource(this, "OpensearchServiceLinkedRole", {
            onCreate: {
                service: "IAM",
                action: "createServiceLinkedRole",
                parameters: {
                    AWSServiceName: openSearchServicePrincipal,
                    Description:
                        "Service-linked role for Amazon OpenSearch Service (created by VAMS)",
                },
                //Stable physical id so the role is not recreated/deleted on update or delete. The
                //service-linked role is account-wide and shared, so VAMS does not manage its lifecycle
                //beyond ensuring it exists.
                physicalResourceId: cr.PhysicalResourceId.of(
                    `vams-opensearch-slr-${openSearchServicePrincipal}`
                ),
                //If the role already exists, CreateServiceLinkedRole returns InvalidInput — treat as success.
                ignoreErrorCodesMatching: "InvalidInput",
            },
            //No onUpdate/onDelete: the shared, account-wide service-linked role must not be deleted when
            //this stack is torn down (other resources may depend on it).
            statements: [
                new cdk.aws_iam.PolicyStatement({
                    effect: cdk.aws_iam.Effect.ALLOW,
                    actions: ["iam:CreateServiceLinkedRole"],
                    resources: ["*"],
                    //Same partition-aware principal the createServiceLinkedRole call passes as AWSServiceName.
                    conditions: {
                        StringEquals: { "iam:AWSServiceName": openSearchServicePrincipal },
                    },
                }),
                //Upgrade from a release before v2.7.0 only (#1287): those releases created an account-level
                //CloudWatch Logs resource policy through the CDK Domain's `ESLogGroupPolicy` custom resource.
                //The update removes that resource, and CloudFormation then runs its delete as this stack's
                //custom resource role, which is still in the template. Without this action the delete fails
                //("skipped"), the update still reports success and the account-level policy stays, counting
                //against the 10 per Region limit. The action has no resource level scoping in IAM. Kept to
                //this one action.
                new cdk.aws_iam.PolicyStatement({
                    effect: cdk.aws_iam.Effect.ALLOW,
                    actions: ["logs:DeleteResourcePolicy"],
                    resources: ["*"],
                }),
            ],
            installLatestAwsSdk: false,
        });

        //Select exactly one subnet per AZ, up to the configured Availability Zone count.
        //Note: OpenSearch domains require the number of subnets to match the zone-aware AZ count,
        //so we bound the selection by availabilityZoneCount (not dataNodesCount) and pick one subnet per AZ.
        const subnets: ec2.ISubnet[] = [];
        const azUsed: string[] = [];

        props.subnets.forEach((element) => {
            if (
                azUsed.indexOf(element.availabilityZone) == -1 &&
                subnets.length < availabilityZoneCount
            ) {
                azUsed.push(element.availabilityZone);
                subnets.push(element);
            }
        });

        //OpenSearch engine version is partition-dependent: the AWS European Sovereign Cloud (aws-eusc) does
        //not yet support OpenSearch 3.x, so it uses OPENSEARCH_VERSION_EUSOVEREIGN (2.x). All other partitions
        //use the standard OPENSEARCH_VERSION (3.x).
        const openSearchVersion =
            Partition() === "aws-eusc"
                ? Config.OPENSEARCH_VERSION_EUSOVEREIGN
                : Config.OPENSEARCH_VERSION;

        const osDomain = new cdk.aws_opensearchservice.Domain(this, "OpenSearchDomain", {
            version: openSearchVersion,

            ebs: {
                enabled: true,
                volumeSize: props.ebsVolumeSize,
                volumeType: props.ebsVolumeType,
            },
            nodeToNodeEncryption: true,
            encryptionAtRest: {
                enabled: true,
                kmsKey: props.config.app.useKmsCmkEncryption.enabled
                    ? props.storageResources.encryption.kmsKey
                    : undefined,
            },
            vpc: props.vpc,
            vpcSubnets: [{ subnets: subnets, onePerAz: true }],
            capacity: {
                dataNodeInstanceType: props.dataNodeInstanceType,
                dataNodes: dataNodesCount,
                masterNodeInstanceType: props.masterNodeInstanceType,
                masterNodes: props.masterNodesCount,
                //Multi-AZ with Standby is enabled only for a 3-AZ domain (it requires 3 AZs and data
                //nodes in multiples of 3); a 2-AZ domain runs zone-aware without standby.
                multiAzWithStandbyEnabled: multiAzWithStandbyEnabled,
            },
            enforceHttps: true,
            zoneAwareness: {
                enabled: true,
                availabilityZoneCount: availabilityZoneCount,
            },
            //Disabled fine grained access control to allow the VPC and domain access policy to restrict to IAM roles
            //fineGrainedAccessControl: {
            //    masterUserArn: props.cognitoAuthenticatedRole,
            //},
            removalPolicy: cdk.RemovalPolicy.DESTROY,
            enableVersionUpgrade: true,
            enableAutoSoftwareUpdate: true,
            //Log publishing is NOT enabled through the Domain `logging` prop: that prop makes the CDK create
            //an account-level CloudWatch Logs resource policy (ESLogGroupPolicy) that counts against the
            //10-per-Region account limit (#1287). It is enabled below on the L1 domain, writing to log
            //groups that carry their own resource policy.
        });

        //Log publishing (slow search, slow index and application logs). Each log group carries its own
        //resource policy (AWS::Logs::LogGroup ResourcePolicyDocument), which is not an account-level
        //policy (same approach as the orchestration bus audit log group, #1266).
        const logGroups = this.createLogPublishingGroups(props);
        const cfnDomain = osDomain.node.defaultChild as cdk.aws_opensearchservice.CfnDomain;
        cfnDomain.logPublishingOptions = {
            SEARCH_SLOW_LOGS: {
                enabled: true,
                cloudWatchLogsLogGroupArn: logGroups.slowSearch.logGroupArn,
            },
            INDEX_SLOW_LOGS: {
                enabled: true,
                cloudWatchLogsLogGroupArn: logGroups.slowIndex.logGroupArn,
            },
            ES_APPLICATION_LOGS: {
                enabled: true,
                cloudWatchLogsLogGroupArn: logGroups.application.logGroupArn,
            },
            //AUDIT_LOGS is used only with fine-grained access control, which VAMS leaves off.
        };
        //The groups and their policies must exist before the domain starts publishing to them.
        for (const group of Object.values(logGroups)) {
            osDomain.node.addDependency(group);
        }

        //The domain can only be created in the VPC after the OpenSearch Service service-linked role exists,
        //so order the domain after the check-or-create custom resource.
        osDomain.node.addDependency(serviceLinkedRole);

        this.domain = osDomain;
        this.domainEndpoint = "https://" + osDomain.domainEndpoint;

        const schemaDeploy = new njslambda.NodejsFunction(
            this,
            "OpensearchProvisionedDeploySchema",
            {
                entry: path.join(__dirname, "./schemaDeploy/deployschema.ts"),
                handler: "handler",
                bundling: {
                    externalModules: ["@aws-sdk/*"],
                },
                runtime: LAMBDA_NODE_RUNTIME,
                //A freshly created domain can take several minutes to become reachable. The handler polls with
                //backoff, so allow ample time rather than failing on the first index call.
                timeout: cdk.Duration.minutes(14),
                vpc: props.vpc,
                vpcSubnets: { subnets: props.subnets },
                //Note: This schema deploy resource must run in the VPC in order to communicate with the AOS provisioned running in the VPC.
            }
        );

        kmsKeyLambdaPermissionAddToResourcePolicy(
            schemaDeploy,
            props.storageResources.encryption.kmsKey
        );

        schemaDeploy.addToRolePolicy(
            new cdk.aws_iam.PolicyStatement({
                actions: ["es:*"],
                resources: [this.domain.domainArn, this.domain.domainArn + "/*"],
                effect: cdk.aws_iam.Effect.ALLOW,
            })
        );
        // PutParameter on the three parameters this handler writes, and nothing else. `ssm:*` over
        // `parameter/*<config.name>*` covered the deployment's entire resource-name tree
        // (`/{config.name}-{baseStackName}/resourceNames/...`), which every non-pipeline backend Lambda
        // resolves its DynamoDB table and bucket names from — so code execution in this Lambda, which
        // bundles third-party npm packages at synth, could repoint a table name and have every handler
        // read an attacker-chosen table once the 60-minute cache expired. The handler issues exactly
        // three PutParameterCommand calls (deployschema.ts) and reads nothing.
        schemaDeploy.addToRolePolicy(
            new cdk.aws_iam.PolicyStatement({
                actions: ["ssm:PutParameter", "ssm:GetParameter", "ssm:DeleteParameter"],
                resources: schemaDeploySsmParameterArns(props.config),
                effect: cdk.aws_iam.Effect.ALLOW,
            })
        );

        this.grantOSDomainAccess(schemaDeploy);

        const schemaDeployProvider = new cr.Provider(
            this,
            "OpensearchProvisionedDeploySchemaProvider",
            {
                onEventHandler: schemaDeploy,
            }
        );

        schemaDeployProvider.node.addDependency(schemaDeploy);
        schemaDeployProvider.node.addDependency(osDomain);

        this.schemaDeployResource = new CustomResource(this, "DeploySSMIndexSchema", {
            serviceToken: schemaDeployProvider.serviceToken,
            properties: {
                endpointSSMParam: props.config.openSearchDomainEndpointSSMParam,
                assetIndexNameSSMParam: props.config.openSearchAssetIndexNameSSMParam,
                fileIndexNameSSMParam: props.config.openSearchFileIndexNameSSMParam,
                domainEndpoint: "https://" + osDomain.domainEndpoint,
                assetIndexName: props.config.openSearchAssetIndexName,
                fileIndexName: props.config.openSearchFileIndexName,
                //Index copies must be a multiple of 3 for a Multi-AZ-with-Standby (3-AZ) domain.
                numberOfReplicas: numberOfReplicas,
                //Primary shard count per index. Default 1; increase for large indexes.
                numberOfShards: numberOfShards,
                //A provisioned domain is always created in the VPC and reachable by the schema-deploy
                //function, so index creation is never deferred (only private next-gen Serverless can defer).
                deferIndexCreation: "false",
                version: "3",
                Timestamp: Date.now().toString(), //Used to check index deployment every CDK deployment
            },
        });

        /**
         * Outputs
         */
        new CfnOutput(this, "OpenSearchProvisionedDomainEndpoint", {
            value: this.domainEndpoint,
        });

        //NAG Surpressions
        NagSuppressions.addResourceSuppressions(schemaDeployProvider, [
            {
                id: "AwsSolutions-L1",
                reason: "Runtime is managed by the CDK custom-resources framework (cr.Provider) that backs the OpenSearch schema-deploy custom resource; VAMS does not control this provider function's runtime version.",
            },
        ]);

        NagSuppressions.addResourceSuppressions(
            osDomain,
            [
                {
                    id: "AwsSolutions-OS1",
                    reason: "Configured as intended. Provisioned configuration meant primarily for GovCloud deployment that won't be public and restricted to individual lambda roles for access to the domain.",
                },
                {
                    id: "AwsSolutions-OS3",
                    reason: "Configured as intended. Provisioned configuration meant primarily for GovCloud deployment that won't be public and restricted to individual lambda roles for access to the domain.",
                },
            ],
            true
        );

        NagSuppressions.addResourceSuppressions(
            serviceLinkedRole,
            [
                {
                    id: "AwsSolutions-IAM5",
                    reason: "iam:CreateServiceLinkedRole requires a wildcard resource; it is limited by an iam:AWSServiceName condition to the partition's OpenSearch Service principal, so it can only create the AWS-managed OpenSearch Service service-linked role and creates no other IAM resources. logs:DeleteResourcePolicy has no resource level scoping in IAM; it is granted only so an upgrade from a release before v2.7.0 can remove the legacy account-level CloudWatch Logs resource policy the CDK Domain created (#1287).",
                },
                {
                    id: "AwsSolutions-IAM4",
                    reason: "The AwsCustomResource provider Lambda uses the AWS managed AWSLambdaBasicExecutionRole; acceptable for this short-lived deploy-time helper.",
                },
                {
                    id: "AwsSolutions-L1",
                    reason: "The AwsCustomResource provider Lambda runtime is managed by the CDK custom-resources framework.",
                },
            ],
            true
        );
    }

    /**
     * The three log groups a provisioned domain publishes to, each with its own resource policy that lets
     * only the OpenSearch Service principal write to that group (#1287).
     *
     * The group name is a literal (a Ref to the group inside its own policy is circular). The policy is
     * limited to `logs:CreateLogStream` and `logs:PutLogEvents` on this group's streams, to this account,
     * and to domains of this account and Region. The domain's own ARN cannot be named: the domain depends
     * on these groups and its name is generated.
     */
    private createLogPublishingGroups(props: OpensearchProvisionedConstructProps) {
        const stack = cdk.Stack.of(this);
        const make = (id: string, kind: string, sid: string) => {
            const logGroupName =
                "/aws/OpenSearchService/domains/" +
                generateUniqueNameHash(
                    props.config.env.coreStackName,
                    props.config.env.account,
                    id,
                    10
                ) +
                "/" +
                kind;
            const group = new logs.LogGroup(this, id, {
                logGroupName: logGroupName,
                encryptionKey: props.config.app.useKmsCmkEncryption.enabled
                    ? props.storageResources.encryption.kmsKey
                    : undefined,
                retention: logs.RetentionDays.ONE_YEAR,
                removalPolicy: cdk.RemovalPolicy.DESTROY,
            });
            const logGroupArn = stack.formatArn({
                service: "logs",
                resource: "log-group",
                arnFormat: cdk.ArnFormat.COLON_RESOURCE_NAME,
                resourceName: logGroupName,
            });
            (group.node.defaultChild as logs.CfnLogGroup).resourcePolicyDocument =
                new iam.PolicyDocument({
                    statements: [
                        new iam.PolicyStatement({
                            sid: sid,
                            effect: iam.Effect.ALLOW,
                            principals: [Service("ES").Principal],
                            actions: ["logs:CreateLogStream", "logs:PutLogEvents"],
                            resources: [`${logGroupArn}:*`],
                            conditions: {
                                StringEquals: { "aws:SourceAccount": stack.account },
                                ArnLike: {
                                    "aws:SourceArn": stack.formatArn({
                                        service: "es",
                                        resource: "domain",
                                        resourceName: "*",
                                    }),
                                },
                            },
                        }),
                    ],
                });
            return group;
        };
        return {
            slowSearch: make("SlowSearchLogs", "search-logs", "OpenSearchSlowSearchLogWrite"),
            slowIndex: make("SlowIndexLogs", "index-logs", "OpenSearchSlowIndexLogWrite"),
            application: make("AppLogs", "application-logs", "OpenSearchApplicationLogWrite"),
        };
    }

    public grantOSDomainAccess(lambdaFunction: lambda.Function & { role?: cdk.aws_iam.IRole }) {
        //Restrict to role ARNS of the lambda functions accessing opensearch (main access policy for opensearch provisioned + VPC security group)
        const opensearchDomainPolicy = new cdk.aws_iam.PolicyStatement({
            effect: cdk.aws_iam.Effect.ALLOW,
            principals: [lambdaFunction.role!],
            resources: [this.domain.domainArn + "/*"],
            actions: ["es:ESHttp*"],
        });

        this.domain.addAccessPolicies(opensearchDomainPolicy);
        this.domain.connections.allowFrom(lambdaFunction, Port.tcp(443));

        return opensearchDomainPolicy;
    }
}
