/*
 * EDH Workstations add-on Lambda function builders.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import { Construct } from "constructs";
import * as cdk from "aws-cdk-lib";
import { Duration } from "aws-cdk-lib";
import {
    suppressCdkNagErrorsByGrantReadWrite,
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    suppressCdkNagLambda,
} from "../../../../helper/security";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import {
    API_GATEWAY_DEFAULT_TIMEOUT_SECONDS,
    LAMBDA_PYTHON_RUNTIME,
} from "../../../../../config/config";
import * as Config from "../../../../../config/config";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import { storageResources } from "../../../storage/storageBuilder-nestedStack";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import { NagSuppressions } from "cdk-nag";
import { IAMArn, Service } from "../../../../helper/service-helper";

// Timeout of every Lambda attached to an `/addon/edh/*` route. API Gateway answers 504 at its
// integration timeout, whose floor is this constant, so a longer function timeout would only keep a
// request the caller has already lost running against the EDH cluster.
export const EDH_API_LAMBDA_TIMEOUT = Duration.seconds(API_GATEWAY_DEFAULT_TIMEOUT_SECONDS);

// The tags the AMI recipe service and registrar write on an AMI, as `common/edhImageBuilder.py` spells
// them: the recipe, its content hash and the deployment prefix, plus EDH's per-cluster visibility tag.
// The IAM conditions on AMI tagging and on AMI and snapshot deletion name these keys.
const EDH_AMI_DEPLOYMENT_TAG = "vams:deployment";
const EDH_AMI_VAMS_TAG_KEYS = [
    "vams:edhAmiRecipe",
    "vams:edhAmiRecipeHash",
    EDH_AMI_DEPLOYMENT_TAG,
];
const EDH_VISIBILITY_TAG_PREFIX = "edh:visibility:";
// The tags EDH puts on every desktop instance it launches: its cluster id, and the node type
// `dcv_node` (EDH's controller, login node, broker and gateway carry the cluster tag with other
// node types). The launch worker's one EC2 write is conditioned on both.
const EDH_CLUSTER_TAG_KEY = "edh:ClusterId";
const EDH_NODE_TYPE_TAG_KEY = "edh:NodeType";
const EDH_DESKTOP_NODE_TYPE = "dcv_node";

/**
 * VPC placement shared by every add-on Lambda: the subnets of the tier `lambdaSubnets` names (isolated by
 * default, private for an internet-facing EDH load balancer) behind the add-on security group.
 */
export interface EdhLambdaNetwork {
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    securityGroup: ec2.ISecurityGroup;
}

/** Operator-managed secrets the handlers read: the EDH root key and an optional CA bundle (PEM). */
export interface EdhLambdaSecrets {
    rootKeySecret: secretsmanager.ISecret;
    caBundleSecret?: secretsmanager.ISecret;
}

/** The add-on's DynamoDB tables, created by the EDH Workstations nested stack. */
export interface EdhTables {
    sessionTable: dynamodb.ITable;
    amiRecipeTable: dynamodb.ITable;
}

export interface BuildEdhLambdaProps {
    scope: Construct;
    name: string;
    timeout: Duration;
    lambdaCommonBaseLayer: LayerVersion;
    storageResources: storageResources;
    tables: EdhTables;
    config: Config.Config;
    network: EdhLambdaNetwork;
    secrets: EdhLambdaSecrets;
    /** Session-table access; a handler that never opens the table opts out. */
    sessionTable?: "readWrite" | "none";
    /** AMI recipe-table access; the build Lambdas write it, the launch catalog and the workstation and admin views only read it. */
    amiRecipeTable?: "readWrite" | "read" | "none";
}

interface NewEdhFunctionProps {
    scope: Construct;
    /** The construct id and the handler module, `handlers.addon.edh.<name>`. */
    name: string;
    timeout: Duration;
    lambdaCommonBaseLayer: LayerVersion;
    config: Config.Config;
    network: EdhLambdaNetwork;
    environment: Record<string, string>;
    reservedConcurrentExecutions?: number;
    /**
     * Layers the function carries before the base layer. Lambda extracts layers in order and a later one
     * overwrites an earlier one's files at the same path, so the base layer, last, keeps every file of its own.
     */
    layersBeforeBase?: LayerVersion[];
    /**
     * Whether the function runs in the VPC. Unset, it follows the add-on's rule: in the VPC whenever the
     * add-on is on, since the handlers reach the EDH ALB over it.
     */
    inVpc?: boolean;
}

/** One add-on Lambda: the backend asset, its handler module, and the add-on's VPC placement. */
function newEdhFunction(props: NewEdhFunctionProps): lambda.Function {
    const { scope, name, timeout, lambdaCommonBaseLayer, config, network, environment } = props;
    const edh = config.app.addons.useEdhWorkstations;

    // The handlers reach the EDH ALB over the VPC, so the add-on itself places them in it; the
    // deployment-wide flag is honoured as well. A function that calls no EDH route says so with inVpc.
    const inVpc =
        props.inVpc ??
        (edh.enabled ||
            (config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas));

    return new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../../../../backend/backend`)),
        handler: `handlers.addon.edh.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [...(props.layersBeforeBase ?? []), lambdaCommonBaseLayer],
        timeout: timeout,
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc: inVpc ? network.vpc : undefined,
        vpcSubnets: inVpc ? { subnets: network.subnets } : undefined,
        securityGroups: inVpc ? [network.securityGroup] : undefined,
        reservedConcurrentExecutions: props.reservedConcurrentExecutions,
        environment,
    });
}

export function buildCommonEdhLambda(props: BuildEdhLambdaProps): lambda.Function {
    const {
        scope,
        name,
        timeout,
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        sessionTable = "readWrite",
        amiRecipeTable = "none",
    } = props;
    const edh = config.app.addons.useEdhWorkstations;

    const fun = newEdhFunction({
        scope,
        name,
        timeout,
        lambdaCommonBaseLayer,
        config,
        network,
        environment: {
            // EDH cluster configuration
            EDH_API_ENDPOINT: edh.edhApiEndpoint,
            EDH_ADMIN_KEY_SECRET_ARN: secrets.rootKeySecret.secretArn,
            EDH_CA_BUNDLE_SECRET_ARN: secrets.caBundleSecret
                ? secrets.caBundleSecret.secretArn
                : "",
            EDH_API_TLS_SERVER_NAME: edh.edhApiTlsServerName ?? "",
            EDH_CLUSTER_ID: edh.edhClusterId,
            EDH_AUTO_PROVISION_USERS: edh.autoProvisionUsers ? "true" : "false",
            EDH_ALLOWED_INSTANCE_TYPES: JSON.stringify(edh.edhAllowedInstanceTypes),
            EDH_VDI_DEFAULT_PROJECT: edh.vdi.defaultProject,
            EDH_VDI_PROFILE_ID: String(edh.vdi.virtualDesktopProfileId),
            EDH_AMI_BUILDS_ENABLED: edh.amiBuilds.enabled ? "true" : "false",
        },
    });

    // Session rows: idempotent create, ownership check and lifecycle state.
    if (sessionTable === "readWrite") {
        tables.sessionTable.grantReadWriteData(fun);
    }

    // AMI recipe rows: the recipe definition, its build history and the AMI ids of each build.
    if (amiRecipeTable === "readWrite") {
        tables.amiRecipeTable.grantReadWriteData(fun);
    } else if (amiRecipeTable === "read") {
        tables.amiRecipeTable.grantReadData(fun);
    }

    // Secrets Manager read on the operator-managed secrets.
    secrets.rootKeySecret.grantRead(fun);
    secrets.caBundleSecret?.grantRead(fun);

    // Required security calls
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagErrorsByGrantReadWrite(scope);

    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * Lets a function read EC2 capacity reservations live: the launch checks and the catalog of the
 * workstation service, the launch worker's re-read before its one retry and its read before the
 * start of a desktop launched into one, and the admin registry. EC2 offers no resource-level scope
 * for a Describe call, so the grant names `*`; no add-on role may create, modify or cancel a
 * reservation.
 */
export function grantDescribeCapacityReservations(fun: lambda.Function): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ec2:DescribeCapacityReservations"],
            resources: ["*"],
        })
    );
    NagSuppressions.addResourceSuppressions(
        fun,
        [
            {
                id: "AwsSolutions-IAM5",
                reason: "ec2:DescribeCapacityReservations accepts no resource ARN or resource-level condition, so the read of the capacity reservations an administrator registers names every resource; it is read-only, and the role holds no write to a capacity reservation.",
                appliesTo: [{ regex: "/^Resource::\\*$/g" }],
            },
        ],
        true
    );
}

/**
 * Lets a function read which Availability Zones EDH has a private subnet in: EDH launches into a
 * capacity reservation only from one of its private subnets in the reservation's zone, so the
 * registry refuses a reservation in a zone without one and the launch checks refuse a launch into
 * it. EDH keeps its private subnets in the String parameter
 * `/edh/<edhClusterId>/configuration/PrivateSubnets`, read on exactly that name (no KMS key is
 * involved), and the subnets' zones come from `ec2:DescribeSubnets`, which accepts no resource ARN
 * or resource-level condition, so it names `*`; both are reads.
 */
export function grantReadEdhPrivateSubnets(fun: lambda.Function, edhClusterId: string): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ssm:GetParameter"],
            resources: [
                cdk.Stack.of(fun).formatArn({
                    service: "ssm",
                    resource: "parameter",
                    resourceName: `edh/${edhClusterId}/configuration/PrivateSubnets`,
                    arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
                }),
            ],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ec2:DescribeSubnets"],
            resources: ["*"],
        })
    );
    NagSuppressions.addResourceSuppressions(
        fun,
        [
            {
                id: "AwsSolutions-IAM5",
                reason: "ec2:DescribeSubnets accepts no resource ARN or resource-level condition, so the read of the Availability Zones of EDH's private subnets names every resource; it is read-only.",
                appliesTo: [{ regex: "/^Resource::\\*$/g" }],
            },
        ],
        true
    );
}

/**
 * Lets the launch worker move a stopped desktop off a capacity reservation that has ended, onto
 * on-demand capacity, before its start (EDH's own resume fallback for the reservations it makes:
 * the instance's reservation preference becomes `open`). The grant is the one action on instances
 * of this account and Region that carry both tags EDH puts on every desktop it launches:
 * `edh:ClusterId` = the configured `edhClusterId` and `edh:NodeType` = `dcv_node`, so EDH's own
 * controller, login node, broker and gateway are out of reach; EC2 authorizes the action on the
 * instance resource with that condition key. The instance id is the desktop's, known only once EDH
 * has launched it, so the ARN ends in `*`.
 */
export function grantMoveStoppedDesktopToOnDemand(
    fun: lambda.Function,
    edhClusterId: string
): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ec2:ModifyInstanceCapacityReservationAttributes"],
            resources: [
                cdk.Stack.of(fun).formatArn({
                    service: "ec2",
                    resource: "instance",
                    resourceName: "*",
                    arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
                }),
            ],
            conditions: {
                StringEquals: {
                    [`aws:ResourceTag/${EDH_CLUSTER_TAG_KEY}`]: edhClusterId,
                    [`aws:ResourceTag/${EDH_NODE_TYPE_TAG_KEY}`]: EDH_DESKTOP_NODE_TYPE,
                },
            },
        })
    );
    // AwsSolutions-IAM5 reads the resource ARN alone and not the condition, so it reports the
    // instance wildcard; the suppression names that one ARN shape, on this role only.
    NagSuppressions.addResourceSuppressions(
        fun,
        [
            {
                id: "AwsSolutions-IAM5",
                reason: `ec2:ModifyInstanceCapacityReservationAttributes on the instances of this account and Region that carry EDH's desktop tags (${EDH_CLUSTER_TAG_KEY} = the configured edhClusterId and ${EDH_NODE_TYPE_TAG_KEY} = ${EDH_DESKTOP_NODE_TYPE}), which EDH puts on every desktop it launches; a desktop's instance id is known only once EDH has launched it. The worker sets only the open reservation preference, before the start of a stopped desktop whose capacity reservation has ended.`,
                appliesTo: [
                    {
                        regex: "/^Resource::arn:<AWS::Partition>:ec2:[^:]+:(?:[^:]+|<AWS::AccountId>):instance\\/\\*$/g",
                    },
                ],
            },
        ],
        true
    );
}

/** Backs every `/addon/edh/workstations*` and `/addon/edh/catalog/*` route. */
export function buildEdhWorkstationServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    const fun = buildCommonEdhLambda({
        scope,
        name: "edhWorkstationService",
        timeout: EDH_API_LAMBDA_TIMEOUT,
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        // The launch catalog reads which images recipe builds registered; only with AMI builds on.
        amiRecipeTable: config.app.addons.useEdhWorkstations.amiBuilds.enabled ? "read" : "none",
    });
    // The capacity reservation catalog and the launch checks read each reservation live, and which
    // Availability Zones EDH has a private subnet in.
    grantDescribeCapacityReservations(fun);
    grantReadEdhPrivateSubnets(fun, config.app.addons.useEdhWorkstations.edhClusterId);
    // The instance-type catalog shows each type's vCPUs, memory and GPUs.
    grantDescribeInstanceTypes(fun);
    // A start EDH accepted that EC2 returned to stopped records why, from the instance's EC2 state reason.
    grantDescribeInstances(fun);
    return fun;
}

/**
 * Lets the workstation service read the vCPUs, memory and GPUs of the instance types its launch
 * catalog lists, from EC2 in the function's own Region. `ec2:DescribeInstanceTypes` accepts no
 * resource ARN or resource-level condition, so the grant names `*`; it is the one read-only action,
 * on this one function, and it reads EC2's public instance-type specifications, no account data.
 */
export function grantDescribeInstanceTypes(fun: lambda.Function): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ec2:DescribeInstanceTypes"],
            resources: ["*"],
        })
    );
    NagSuppressions.addResourceSuppressions(
        fun,
        [
            {
                id: "AwsSolutions-IAM5",
                reason: "ec2:DescribeInstanceTypes accepts no resource ARN or resource-level condition, so the read of the vCPUs, memory and GPUs of the instance types the launch catalog lists names every resource; it is read-only and returns EC2's instance-type specifications, no account data.",
                appliesTo: [{ regex: "/^Resource::\\*$/g" }],
            },
        ],
        true
    );
}

// The launch worker runs the EDH calls of one launch (the directory user, the desktop create, the
// read-back of the session id) after the API request has been answered, under the client's batch
// profile, and the start of a stopped desktop under its start profile: EDH answers a start only once its
// own capacity work is done, so the start reads for up to 240 s, and a start whose answer is lost is
// followed by reads of the desktop's state every 15 s for what is left of the start's window. Its
// timeout covers the start budget, those reads and the row and credential work around them.
export const EDH_LAUNCH_WORKER_TIMEOUT = Duration.minutes(6);

// Lambda's asynchronous retries wait one minute, then two, between attempts; the event must outlive
// three attempts that each run to the worker's timeout, plus a margin for the time an event waits
// in Lambda's queue before its first attempt, or the third is discarded before it runs.
const EDH_LAUNCH_WORKER_ATTEMPTS = 3;
const EDH_LAUNCH_WORKER_RETRY_PAUSE = Duration.minutes(3);
const EDH_LAUNCH_WORKER_AGE_MARGIN = Duration.minutes(2);
export const EDH_LAUNCH_WORKER_MAX_EVENT_AGE = Duration.minutes(
    EDH_LAUNCH_WORKER_TIMEOUT.toMinutes() * EDH_LAUNCH_WORKER_ATTEMPTS +
        EDH_LAUNCH_WORKER_RETRY_PAUSE.toMinutes() +
        EDH_LAUNCH_WORKER_AGE_MARGIN.toMinutes()
);

/** Runs one workstation launch asynchronously on behalf of the workstation service. */
export function buildEdhLaunchWorkerFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    const fun = buildCommonEdhLambda({
        scope,
        name: "edhLaunchWorker",
        timeout: EDH_LAUNCH_WORKER_TIMEOUT,
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
    });
    // A transient EDH failure leaves the row CREATING and raises, so the event is retried; an event
    // dropped past the age leaves the row to the session reconciler's stale-launch sweep.
    fun.configureAsyncInvoke({
        retryAttempts: EDH_LAUNCH_WORKER_ATTEMPTS - 1,
        maxEventAge: EDH_LAUNCH_WORKER_MAX_EVENT_AGE,
    });
    // A create EDH refuses for a reservation-bound launch is retried once as an on-demand launch,
    // and only when the reservation, read again, is full and its registry row allows the fallback.
    grantDescribeCapacityReservations(fun);
    // A start EDH refuses names the Availability Zone of the stopped desktop's instance, the one zone it can
    // start in, read from EC2.
    grantDescribeInstances(fun);
    // A stopped desktop whose capacity reservation has ended is moved to on-demand capacity before its start.
    grantMoveStoppedDesktopToOnDemand(fun, config.app.addons.useEdhWorkstations.edhClusterId);
    return fun;
}

/**
 * Lets a function read a workstation's instance: the launch worker for the Availability Zone a refused
 * start names, and the workstation service and the session reconciler for the state reason of a start
 * EC2 accepted and then returned to stopped. `ec2:DescribeInstances` accepts no resource ARN or
 * resource-level condition, so the grant names `*`; it is read-only.
 */
export function grantDescribeInstances(fun: lambda.Function): void {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["ec2:DescribeInstances"],
            resources: ["*"],
        })
    );
    NagSuppressions.addResourceSuppressions(
        fun,
        [
            {
                id: "AwsSolutions-IAM5",
                reason: "ec2:DescribeInstances accepts no resource ARN or resource-level condition, so the read of a workstation's instance, for the Availability Zone a refused start names and the state reason of a start EC2 returned to stopped, names every resource; it is read-only.",
                appliesTo: [{ regex: "/^Resource::\\*$/g" }],
            },
        ],
        true
    );
}

export interface EdhSessionBootstrapResources {
    apiKeyServiceFunction: lambda.IFunction;
    /** The session-secrets CMK; present only when sessionBootstrap is enabled. */
    sessionSecretsKey?: kms.IKey;
}

export interface SessionBootstrapGrantOptions {
    /**
     * Grant the credential-revocation set — the apiKeyService invoke and the Secrets Manager actions
     * that overwrite and remove a session secret — whether or not session bootstrap is enabled, so
     * the function can still take back the keys and secrets a deployment minted before turning the
     * feature off. The minting grants and the environment values follow the feature regardless.
     */
    revokeWithoutBootstrap?: boolean;
}

// The Secrets Manager actions of a revoke: the value is overwritten, then the container removed.
const SESSION_SECRET_REVOKE_ACTIONS = [
    "secretsmanager:PutSecretValue",
    "secretsmanager:DeleteSecret",
];
// The actions a mint adds: the container is created and tagged, and read back on a name collision.
const SESSION_SECRET_MINT_ACTIONS = [
    "secretsmanager:CreateSecret",
    "secretsmanager:DescribeSecret",
    "secretsmanager:TagResource",
];

// The web URL a workstation's CLI is set up against: the deployment's static host when it has one,
// otherwise an `ssm:` pointer to the parameter the web stack writes once the distribution exists,
// which the handler reads at runtime.
function vamsBaseUrl(config: Config.Config): string {
    if (config.app.useAlb.enabled && config.app.useAlb.domainHost) {
        return `https://${config.app.useAlb.domainHost}`;
    }
    const custom = config.app.useCloudFront.customDomain;
    if (
        config.app.useCloudFront.enabled &&
        custom.enabled &&
        custom.domainHost &&
        custom.domainHost !== "UNDEFINED"
    ) {
        return `https://${custom.domainHost}`;
    }
    return `ssm:${config.webUrlDeploymentSSMParam}`;
}

export function applySessionBootstrapEnvironmentAndPermissions(
    fun: lambda.Function,
    config: Config.Config,
    resources: EdhSessionBootstrapResources,
    options: SessionBootstrapGrantOptions = {}
): void {
    const bootstrap = config.app.addons.useEdhWorkstations.sessionBootstrap;
    const mint = bootstrap.enabled;
    const revoke = mint || options.revokeWithoutBootstrap === true;
    fun.addEnvironment("EDH_SESSION_BOOTSTRAP_ENABLED", bootstrap.enabled ? "true" : "false");
    fun.addEnvironment("EDH_SESSION_SECRET_PREFIX", bootstrap.secretNamePrefix);
    fun.addEnvironment("EDH_SESSION_KEY_TTL_MINUTES", String(bootstrap.sessionKeyTtlMinutes));
    fun.addEnvironment(
        "EDH_WORKSTATION_INSTANCE_ROLE_ARNS",
        JSON.stringify(bootstrap.workstationInstanceRoleArns)
    );
    fun.addEnvironment(
        "EDH_SESSION_SECRET_KMS_KEY_ARN",
        resources.sessionSecretsKey ? resources.sessionSecretsKey.keyArn : ""
    );
    fun.addEnvironment(
        "API_KEY_SERVICE_LAMBDA_FUNCTION_NAME",
        resources.apiKeyServiceFunction.functionName
    );
    fun.addEnvironment("VAMS_BASE_URL", vamsBaseUrl(config));

    const suppressions: { id: string; reason: string; appliesTo: { regex: string }[] }[] = [];

    // The variables above are read at import whether or not the feature is on. The minting grants
    // follow the feature; the revocation grants do too unless the caller keeps them, so a deployment
    // without session bootstrap holds no path to the API key service except from the function that
    // cleans up what an earlier configuration left behind.
    if (revoke) {
        resources.apiKeyServiceFunction.grantInvoke(fun);
        suppressions.push({
            id: "AwsSolutions-IAM5",
            reason: "lambda:InvokeFunction is granted on the API key service function and its version-qualified form; the qualifier wildcard names the one function the session bootstrap cross-calls.",
            appliesTo: [{ regex: "/^Resource::<.*>:\\*$/g" }],
        });
    }
    if (mint) {
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["ssm:GetParameter"],
                resources: [IAMArn(config.webUrlDeploymentSSMParam.replace(/^\/+/, "")).ssm],
            })
        );
    }

    if (revoke) {
        // One secret per launch, named <prefix><bootstrapId> at request time, so the resource can
        // only be addressed by the prefix.
        const sessionSecretArns = [
            Service("SECRETSMANAGER").ARN(`secret:${bootstrap.secretNamePrefix}*`),
        ];
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: [
                    ...(mint ? SESSION_SECRET_MINT_ACTIONS : []),
                    ...SESSION_SECRET_REVOKE_ACTIONS,
                ],
                resources: sessionSecretArns,
            })
        );
        if (mint) {
            // PutResourcePolicy is granted only for calls that ask Secrets Manager to reject a public
            // policy, so a session secret can never be opened to principals outside its instance
            // binding.
            fun.addToRolePolicy(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["secretsmanager:PutResourcePolicy"],
                    resources: sessionSecretArns,
                    conditions: { Bool: { "secretsmanager:BlockPublicPolicy": "true" } },
                })
            );
        }
        // Every value written under the prefix, by a mint or a revoke, is encrypted under the
        // session-secrets key, which exists only while the feature is on.
        resources.sessionSecretsKey?.grantEncryptDecrypt(fun);
        suppressions.push({
            id: "AwsSolutions-IAM5",
            reason: "Session secrets are created at request time, one per EDH workstation launch, under the deployment's configured name prefix; the wildcard is bounded to that prefix and to the lifecycle actions of those secrets.",
            appliesTo: [
                {
                    regex: "/^Resource::arn:[a-z-]+:secretsmanager:[a-z0-9-]+:(?:\\d{12})?:secret:.*\\*$/g",
                },
            ],
        });
    }
    if (suppressions.length > 0) {
        NagSuppressions.addResourceSuppressions(fun, suppressions, true);
    }
}

// Scheduled sweep over the session table; a batch-profile worker, so it gets the 15-minute
// timeout rather than the API-facing one.
export function buildEdhSessionReconcilerFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    const fun = buildCommonEdhLambda({
        scope,
        name: "edhSessionReconciler",
        timeout: Duration.minutes(15),
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
    });
    // A start EDH accepted that EC2 returned to stopped records why, from the instance's EC2 state reason.
    grantDescribeInstances(fun);
    return fun;
}

// The sync waits up to 60 s for its Run Command invocation; the rest covers the reads, the decrypt and the
// secret write around it.
export const EDH_ROOT_KEY_SYNC_TIMEOUT = Duration.minutes(2);
// Lambda keeps an event it could not run (the function is at its one concurrent execution) for this long;
// a later credential rejection asks again, so a stale event has nothing to add.
export const EDH_ROOT_KEY_SYNC_MAX_EVENT_AGE = Duration.minutes(15);

/**
 * The root key sync: copies the root key EDH regenerates on each start of its web interface from the EDH
 * controller into the root-key secret. Built only with `edhRootKeyAutoSync` on. It never calls EDH, so it
 * carries none of the EDH client's environment or the shared add-on grants: one execution at a time, no
 * asynchronous retries, and the resource-name read it resolves the session table with. Its document and
 * grants are `EdhRootKeySyncConstruct`'s.
 *
 * It calls no EDH route, only AWS Systems Manager, Amazon EC2, AWS Secrets Manager and Amazon DynamoDB, so it
 * follows VAMS's deployment-wide rule: in the VPC, behind the add-on security group, only with
 * `useGlobalVpc.enabled` and `useForAllLambdas`. There it runs in the isolated subnets whatever
 * `lambdaSubnets` says (the stack passes it an isolated-subnet network), and the core SSM and Secrets Manager
 * interface endpoints, the add-on's EC2 endpoint and the DynamoDB gateway endpoint carry its calls (with
 * `addVpcEndpoints`).
 *
 * It generates an RSA key pair for each run with `cryptography`, which the base layer does not carry, so it
 * alone carries the add-on's own layer of `cryptography`, `cffi` and `pycparser`
 * (`EdhRootKeySyncLayerConstruct`), ahead of the base layer. The two layers share no package, so neither
 * replaces a package file or package metadata of the other.
 */
export function buildEdhRootKeySyncFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    cryptographyLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    const fun = newEdhFunction({
        scope,
        name: "edhRootKeySync",
        timeout: EDH_ROOT_KEY_SYNC_TIMEOUT,
        lambdaCommonBaseLayer,
        layersBeforeBase: [cryptographyLayer],
        inVpc: config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas,
        config,
        network,
        environment: {
            EDH_ADMIN_KEY_SECRET_ARN: secrets.rootKeySecret.secretArn,
            EDH_CLUSTER_ID: config.app.addons.useEdhWorkstations.edhClusterId,
        },
        reservedConcurrentExecutions: 1,
    });
    fun.configureAsyncInvoke({ retryAttempts: 0, maxEventAge: EDH_ROOT_KEY_SYNC_MAX_EVENT_AGE });
    // The rate-limit row lives in the session table, encrypted under the storage key when one is configured.
    // The role uses the key only through DynamoDB, so it gets its own statement in place of the shared
    // storage-key grant, which carries kms:CreateGrant and ReEncrypt and no condition.
    const storageKey = storageResources.encryption.kmsKey;
    if (storageKey) {
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"],
                resources: [storageKey.keyArn],
                conditions: {
                    StringEquals: { "kms:ViaService": Service("DYNAMODB", false).Endpoint },
                },
            })
        );
    }
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}

/** Backs every `/addon/edh/admin/*` route. */
export function buildEdhAdminServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    const fun = buildCommonEdhLambda({
        scope,
        name: "edhAdminService",
        timeout: EDH_API_LAMBDA_TIMEOUT,
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        // The instance views name each session's image from the recipe builds; only with AMI builds on.
        amiRecipeTable: config.app.addons.useEdhWorkstations.amiBuilds.enabled ? "read" : "none",
    });
    // The capacity reservation registry checks a reservation exists on register and lists each live, and
    // refuses one in an Availability Zone EDH has no private subnet in.
    grantDescribeCapacityReservations(fun);
    grantReadEdhPrivateSubnets(fun, config.app.addons.useEdhWorkstations.edhClusterId);
    return fun;
}

// Deploy-time catalog registration. Walks the predefined lists with the batch client profile, so it
// gets the Lambda maximum rather than the API-facing timeout.
export function buildEdhCatalogRegistrationFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    return buildCommonEdhLambda({
        scope,
        name: "edhCatalogRegistration",
        timeout: Duration.minutes(15),
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        // The registrar writes the session table solely to insert the reserved
        // lease-settings row once at deploy, through a conditional put, and never
        // touches session rows.
        sessionTable: "readWrite",
    });
}

/**
 * Backs every `/addon/edh/containers/*` route; the one add-on Lambda that reads the EKS switch. It
 * proxies EDH and opens no session row.
 */
export function buildEdhContainerServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    const fun = buildCommonEdhLambda({
        scope,
        name: "edhContainerService",
        timeout: EDH_API_LAMBDA_TIMEOUT,
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        sessionTable: "none",
    });
    fun.addEnvironment(
        "EDH_CONTAINERS_EKS_ENABLED",
        config.app.addons.useEdhWorkstations.containers.eksEnabled ? "true" : "false"
    );
    return fun;
}

export interface EdhAmiBuildResources {
    /** `<config.name>-<baseStackName>-edh`, lower-cased: the name prefix and IAM scope of every Image Builder object. */
    prefix: string;
    subnetId: string;
    securityGroup: ec2.ISecurityGroup;
    instanceProfileName: string;
    instanceRole: iam.IRole;
    /** Artefacts bucket the recipe bundles and asset trees are uploaded to. */
    artefactsBucketName: string;
}

/** Backs every `/addon/edh/admin/ami-recipes*` route; opens no session row. */
export function buildEdhAmiRecipeServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    return buildCommonEdhLambda({
        scope,
        name: "edhAmiRecipeService",
        timeout: EDH_API_LAMBDA_TIMEOUT,
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        sessionTable: "none",
        amiRecipeTable: "readWrite",
    });
}

/** Completes AMI builds from the Image Builder state event and the 30-minute sweep. */
export function buildEdhAmiBuildRegistrarFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    tables: EdhTables,
    config: Config.Config,
    network: EdhLambdaNetwork,
    secrets: EdhLambdaSecrets
): lambda.Function {
    return buildCommonEdhLambda({
        scope,
        name: "edhAmiBuildRegistrar",
        timeout: Duration.minutes(15),
        lambdaCommonBaseLayer,
        storageResources,
        tables,
        config,
        network,
        secrets,
        sessionTable: "none",
        amiRecipeTable: "readWrite",
    });
}

/**
 * The build environment and the Image Builder, EC2, SSM and IAM grants a Lambda that materializes,
 * starts, completes or deletes AMI builds needs. Every Image Builder grant is scoped to objects named
 * with the deployment prefix; AMI and snapshot deletion to resources tagged by a recipe. `cancelsBuilds`
 * adds the cancel the sweep issues for a build still running past the timeout.
 */
export function applyEdhAmiBuildEnvironmentAndPermissions(
    fn: lambda.Function,
    config: Config.Config,
    resources: EdhAmiBuildResources,
    options: { cancelsBuilds?: boolean; deletes?: boolean } = {}
): void {
    const stack = cdk.Stack.of(fn);
    const edh = config.app.addons.useEdhWorkstations;
    fn.addEnvironment("EDH_AMI_BUILD_PREFIX", resources.prefix);
    fn.addEnvironment("EDH_AMI_BUILD_SUBNET_ID", resources.subnetId);
    fn.addEnvironment("EDH_AMI_BUILD_SECURITY_GROUP_ID", resources.securityGroup.securityGroupId);
    fn.addEnvironment("EDH_AMI_BUILD_INSTANCE_PROFILE_NAME", resources.instanceProfileName);
    fn.addEnvironment("EDH_AMI_BUILD_ACCOUNT_ID", stack.account);
    fn.addEnvironment("EDH_AMI_BUILD_PARTITION", stack.partition);
    fn.addEnvironment("EDH_AMI_BUILD_TIMEOUT_MINUTES", String(edh.amiBuilds.buildTimeoutMinutes));
    fn.addEnvironment("EDH_AMI_KEEP_VERSIONS_DEFAULT", String(edh.amiBuilds.keepVersionsDefault));
    fn.addEnvironment("EDH_AMI_BUILD_ARTEFACTS_BUCKET", resources.artefactsBucketName);
    // `${DEPLOY_sessionSecretPrefix}` in a component document. getConfig() defaults the prefix whether
    // or not session bootstrap is on.
    fn.addEnvironment("EDH_SESSION_SECRET_PREFIX", edh.sessionBootstrap.secretNamePrefix);

    const imageBuilderArn = (resource: string, account: string = stack.account) =>
        stack.formatArn({
            service: "imagebuilder",
            account,
            resource,
            resourceName: `${resources.prefix}-*`,
            arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
        });
    const ec2Arn = (resource: string) =>
        stack.formatArn({
            service: "ec2",
            account: "",
            resource,
            resourceName: "*",
            arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
        });

    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: [
                "imagebuilder:CreateComponent",
                "imagebuilder:GetComponent",
                "imagebuilder:CreateImageRecipe",
                "imagebuilder:GetImageRecipe",
                "imagebuilder:CreateInfrastructureConfiguration",
                "imagebuilder:GetInfrastructureConfiguration",
                "imagebuilder:UpdateInfrastructureConfiguration",
                "imagebuilder:CreateDistributionConfiguration",
                "imagebuilder:GetDistributionConfiguration",
                "imagebuilder:UpdateDistributionConfiguration",
                "imagebuilder:CreateImagePipeline",
                "imagebuilder:GetImagePipeline",
                "imagebuilder:UpdateImagePipeline",
                "imagebuilder:StartImagePipelineExecution",
                "imagebuilder:GetImage",
                "imagebuilder:ListComponentBuildVersions",
                "imagebuilder:ListImagePipelineImages",
                "imagebuilder:TagResource",
            ],
            resources: [
                "component",
                "image-recipe",
                "infrastructure-configuration",
                "distribution-configuration",
                "image-pipeline",
                "image",
            ].map((r) => imageBuilderArn(r)),
        })
    );
    // The deletes belong to the Lambdas that retire, prune and remove recipes; the deploy-time catalog
    // registration seeds recipes and starts builds only, so it is built without them.
    const deletes = options.deletes !== false;
    if (deletes) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                actions: [
                    "imagebuilder:DeleteComponent",
                    "imagebuilder:DeleteImageRecipe",
                    "imagebuilder:DeleteInfrastructureConfiguration",
                    "imagebuilder:DeleteDistributionConfiguration",
                    "imagebuilder:DeleteImagePipeline",
                    "imagebuilder:DeleteImage",
                ],
                resources: [
                    "component",
                    "image-recipe",
                    "infrastructure-configuration",
                    "distribution-configuration",
                    "image-pipeline",
                    "image",
                ].map((r) => imageBuilderArn(r)),
            })
        );
    }
    if (options.cancelsBuilds) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["imagebuilder:CancelImageCreation"],
                resources: [imageBuilderArn("image")],
            })
        );
    }
    // Managed (AWS-owned) components a recipe references.
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["imagebuilder:GetComponent"],
            resources: [
                stack.formatArn({
                    service: "imagebuilder",
                    account: "aws",
                    resource: "component",
                    resourceName: "*",
                    arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
                }),
            ],
        })
    );
    // List and describe calls take no resource.
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: [
                "imagebuilder:ListComponents",
                "imagebuilder:ListImageRecipes",
                "imagebuilder:ListInfrastructureConfigurations",
                "imagebuilder:ListDistributionConfigurations",
                "imagebuilder:ListImagePipelines",
                "imagebuilder:ListImages",
                "ec2:DescribeImages",
                "ec2:DescribeInstances",
                "ec2:DescribeInstanceTypes",
                "ec2:DescribeSnapshots",
            ],
            resources: ["*"],
        })
    );
    // AMI tagging and AMI and snapshot deletion are bound to this deployment's `vams:deployment` tag
    // value, so the grants never reach another deployment's images. Image Builder writes the
    // distribution configuration's tags on the AMI and on its snapshots, so both carry the deployment
    // tag before VAMS touches them; the tag write is limited to the AMI and to the keys VAMS writes.
    const amiTagRequest = {
        StringEquals: { [`aws:RequestTag/${EDH_AMI_DEPLOYMENT_TAG}`]: resources.prefix },
        "ForAllValues:StringEquals": {
            "aws:TagKeys": [
                ...EDH_AMI_VAMS_TAG_KEYS,
                `${EDH_VISIBILITY_TAG_PREFIX}${edh.edhClusterId}`,
            ],
        },
    };
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["ec2:CreateTags"],
            resources: [ec2Arn("image")],
            conditions: {
                ...amiTagRequest,
                StringEquals: {
                    ...amiTagRequest.StringEquals,
                    [`aws:ResourceTag/${EDH_AMI_DEPLOYMENT_TAG}`]: resources.prefix,
                },
            },
        })
    );
    // An AMI is deregistered with its snapshots in one call; EC2 checks `ec2:DeleteSnapshot` on each
    // snapshot it deletes. A snapshot the call leaves, or one of an AMI already gone, is deleted on its own.
    if (deletes) {
        fn.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["ec2:DeregisterImage", "ec2:DeleteSnapshot"],
                resources: [ec2Arn("image"), ec2Arn("snapshot")],
                conditions: {
                    StringEquals: {
                        [`aws:ResourceTag/${EDH_AMI_DEPLOYMENT_TAG}`]: resources.prefix,
                    },
                },
            })
        );
    }
    // Public AMI parameters (`ssm:/aws/service/...`), which carry no account in their ARN.
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["ssm:GetParameter"],
            resources: [
                stack.formatArn({
                    service: "ssm",
                    account: "",
                    resource: "parameter",
                    resourceName: "aws/service/*",
                    arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
                }),
            ],
        })
    );
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["iam:PassRole"],
            resources: [resources.instanceRole.roleArn],
            conditions: { StringEquals: { "iam:PassedToService": Service("EC2").PrincipalString } },
        })
    );
    // Image Builder creates its service-linked role on first use.
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            actions: ["iam:CreateServiceLinkedRole"],
            resources: [
                stack.formatArn({
                    service: "iam",
                    region: "",
                    resource: "role",
                    resourceName: "aws-service-role/imagebuilder.amazonaws.com/*",
                    arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
                }),
            ],
            conditions: { StringEquals: { "iam:AWSServiceName": "imagebuilder.amazonaws.com" } },
        })
    );

    NagSuppressions.addResourceSuppressions(
        fn,
        [
            {
                id: "AwsSolutions-IAM5",
                reason: "Image Builder objects are created at runtime from recipe content and named with the deployment prefix, so the grant is scoped to that prefix; list and describe calls take no resource ARN; AMI tagging and AMI and snapshot deletion are conditioned on this deployment's vams:deployment tag value, which Image Builder writes on the AMI and its snapshots; public AMI parameters live under /aws/service; the service-linked role name is fixed by Image Builder.",
                appliesTo: [
                    {
                        regex: "/^Resource::arn:.*:imagebuilder:.*:.*:(component|image-recipe|image-pipeline|image|infrastructure-configuration|distribution-configuration)\\/.*\\*$/g",
                    },
                    {
                        regex: "/^Resource::arn:.*:ec2:.*::(image|snapshot)\\/\\*$/g",
                    },
                    {
                        regex: "/^Resource::arn:.*:ssm:.*::parameter\\/aws\\/service\\/\\*$/g",
                    },
                    {
                        regex: "/^Resource::arn:.*:iam::.*:role\\/aws-service-role\\/imagebuilder\\.amazonaws\\.com\\/\\*$/g",
                    },
                    { regex: "/^Resource::\\*$/g" },
                ],
            },
        ],
        true
    );
}
