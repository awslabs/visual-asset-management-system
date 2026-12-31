/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as lambda from "aws-cdk-lib/aws-lambda";
import * as path from "path";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import { Duration, Names } from "aws-cdk-lib";
import {
    addIamNagSuppressions,
    suppressCdkNagErrorsByGrantReadWrite,
    grantPagingTokenSecretRead,
    suppressCdkNagUnscopableResourceWildcard,
} from "../helper/security";
import {
    storageResources,
    ASSET_LOCATION_INDEX,
    METADATA_SCHEMA_DATABASE_ENTITY_TYPE_INDEX,
    WORKFLOW_EXECUTION_LOCKS_HOLDER_INDEX,
} from "../nestedStacks/storage/storageBuilder-nestedStack";
import { Service, IAMArn, Partition } from "../helper/service-helper";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import { LAMBDA_PYTHON_RUNTIME } from "../../config/config";
import * as Config from "../../config/config";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as kms from "aws-cdk-lib/aws-kms";
import * as events from "aws-cdk-lib/aws-events";
import * as eventsTargets from "aws-cdk-lib/aws-events-targets";
import * as eventsources from "aws-cdk-lib/aws-lambda-event-sources";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as s3AssetBuckets from "../helper/s3AssetBuckets";
import { recordPassedRole } from "../helper/iamRoleBundle";
import { RuleScopedSqsTarget } from "../helper/eventRuleSqsTarget";
import {
    grantTableActions,
    UPLOAD_SESSION_COMPLETED_DETAIL_TYPE,
    UPLOAD_SESSION_EVENT_SOURCE_PREFIX_SEGMENT,
} from "./uploadSessionFunctions";
import {
    kmsKeyLambdaPermissionAddToResourcePolicy,
    globalLambdaEnvironmentsAndPermissions,
    suppressCdkNagLambda,
    setupSecurityAndLoggingEnvironmentAndPermissions,
    kmsKeyPolicyStatementGenerator,
} from "../helper/security";
import {
    grantReadWritePermissionsToAllAssetBuckets,
    grantReadPermissionsToAllAssetBuckets,
    grantExternalAssetBucketKmsKeys,
    tagRuntimeBucketAccess,
} from "../helper/security";
import * as logs from "aws-cdk-lib/aws-logs";
import { NagSuppressions } from "cdk-nag";

// Workflow state machines and auto-provisioned pipeline Lambdas are named at runtime by the
// backend with a fixed lowercase 'vams-' prefix that does not embed config.name, so both the
// config-name pattern and this prefix are granted.
const BACKEND_GENERATED_NAME_PATTERN = "vams-*";

// Use-case pipeline sub-state-machines are named by CDK from their construct ids
// pragma: allowlist nextline secret
// (e.g. 'CosmosReasonPipelineCosmosReasonreason2BStateMachineB865922C-YV2FQMz87VHM',
// pragma: allowlist nextline secret
// 'PcPotreeViewerProcessingStateMachine92DD7A15-90NUO0WAz4Ct'), so they carry neither the config
// name nor the 'vams-' prefix. Aborting a workflow execution has to stop the registered sub-execution
// as well, or the parent is marked ABORTED while the pipeline state machine — and the AWS Batch job
// it is waiting on — keeps running. IAM offers no name pattern that covers these, so the abort and
// log-read scope for sub-executions is account/region-wide on Step Functions executions.
const PIPELINE_SUB_STATE_MACHINE_PATTERN = "*";

/** Every AWS Batch job of this account and Region (job ids carry no deployment prefix). */
function batchJobArnPattern(config: Config.Config): string {
    return `arn:${Partition()}:batch:${config.env.region}:${config.env.account}:job/*`;
}

// One sentence, shared by the abort and failure paths: cdk-nag stamps a reason onto every resource it
// applies to, so its length is a template-body cost (see infra/CLAUDE.md, API stack ceilings).
const SAGEMAKER_SUB_PROCESS_NAG_REASON =
    "Intentionally broad: SageMaker job and pipeline-execution names are recorded on execution " +
    "registration rows at run time, so the Stop and Describe actions are granted on all training jobs " +
    "and pipeline executions (training-job/*, pipeline/*/execution/*) of this account and Region. The " +
    "breadth is intentional so the policy also applies to pipelines outside VAMS's own workflows; " +
    "tighter per-workflow scoping is planned for a later revision. The handler only ever passes an ARN " +
    "read from a registration row on the execution being aborted or read.";

/**
 * The WorkflowExecutionLocksStorageTable actions the lock code issues, and nothing more: a launch takes
 * its locks with a conditional PutItem and rolls them back with a conditional DeleteItem; every release
 * site deletes the rows the execution holds with a conditional DeleteItem, after listing them with a
 * Query on the holder index. Each is granted on the table ARN (or the one index ARN) alone, not on
 * `index/*` as Table.grant() would add. The customer managed key permissions these calls need come
 * from kmsKeyLambdaPermissionAddToResourcePolicy, which each of the four callers already applies.
 */

/** The trigger dispatcher's embedded-metric namespace and the files-not-launched count (backend common/workflows/dispatchMetrics.py). */
export const UPLOAD_SESSION_DISPATCH_METRIC_NAMESPACE = "VAMS/WorkflowTriggerDispatch";
export const UPLOAD_SESSION_FILES_NOT_LAUNCHED_METRIC = "UploadSessionFilesNotLaunched";
export const EXECUTION_LOCK_ACQUIRE_ACTIONS = ["dynamodb:PutItem", "dynamodb:DeleteItem"];
export const EXECUTION_LOCK_RELEASE_ACTIONS = ["dynamodb:DeleteItem"];
/** Construct id of the policy that carries a handler's lock statements. */
export const EXECUTION_LOCK_POLICY_ID = "ExecutionLockPolicy";

function onExecutionLocksTable(storageResources: storageResources, actions: string[]) {
    return new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions,
        resources: [storageResources.dynamo.workflowExecutionLocksStorageTable.tableArn],
    });
}

/** DeleteItem on the lock table and Query on its holder index: what every release site calls. */
function executionLockDeleteStatements(storageResources: storageResources) {
    const locks = storageResources.dynamo.workflowExecutionLocksStorageTable;
    return [
        onExecutionLocksTable(storageResources, EXECUTION_LOCK_RELEASE_ACTIONS),
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:Query"],
            resources: [`${locks.tableArn}/index/${WORKFLOW_EXECUTION_LOCKS_HOLDER_INDEX}`],
        }),
    ];
}

/**
 * A terminal handler that releases an execution's locks finds them two ways: it rebuilds the keys from
 * the workflow's stored concurrencyRestriction (one GetItem on the workflow row) and the execution's
 * input rows (a primary-key Query), and it lists the rows the execution holds through the lock table's
 * holder index. It then deletes those rows from the lock table.
 */
function executionLockReleaseStatements(storageResources: storageResources) {
    return [
        ...executionLockDeleteStatements(storageResources),
        // On the two tables' own ARNs: the release reads the workflow row by key and the execution's
        // input rows by partition key, and neither table's indexes.
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:GetItem"],
            resources: [storageResources.dynamo.workflowStorageTableV2.tableArn],
        }),
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:Query"],
            resources: [storageResources.dynamo.workflowExecutionInputsStorageTable.tableArn],
        }),
    ];
}

/**
 * Attaches a handler's lock statements to its role as a policy of their own, so the role's default
 * policy, and the statements CDK splits from it into overflow policies, are the same with or without
 * them. Under VAMS stack role customization the statements are recorded on the pre-created role
 * instead. The function waits for the policy, since its code calls the lock table once deployed.
 */
export function attachExecutionLockPolicy(fun: lambda.Function, statements: iam.PolicyStatement[]) {
    attachHandlerPolicy(fun, EXECUTION_LOCK_POLICY_ID, statements);
}

/**
 * Workflow execution queue (app.workflows.executionQueue). Every function that launches, aborts, ends or
 * reconciles a run reads the same switch and caps from its environment, and calls the queue table only for
 * what its code path does: the launch takes a slot or queues the run, the abort removes a queued run, every
 * terminal site frees the slot. With the queue off none of this is added: no environment variable, no
 * statement, no table.
 */
export const EXECUTION_QUEUE_POLICY_ID = "ExecutionQueuePolicy";
export const EXECUTION_QUEUE_LAUNCH_ACTIONS = [
    "dynamodb:GetItem",
    "dynamodb:Query",
    "dynamodb:PutItem",
    "dynamodb:UpdateItem",
    "dynamodb:DeleteItem",
];
/** Release and abort: a read of the run's slot or queued row, then the transaction that deletes it and updates
 * the counter. */
export const EXECUTION_QUEUE_RELEASE_ACTIONS = [
    "dynamodb:GetItem",
    "dynamodb:DeleteItem",
    "dynamodb:UpdateItem",
];

export function executionQueueEnabled(config: Config.Config): boolean {
    return config.app.workflows?.executionQueue?.enabled === true;
}

/** The queue settings as the backend reads them (common/workflows/executionQueue.py config_from_env). */
export function executionQueueEnvironment(config: Config.Config): Record<string, string> {
    const queue = config.app.workflows?.executionQueue;
    if (!queue?.enabled) return {};
    return {
        EXECUTION_QUEUE_ENABLED: "true",
        EXECUTION_QUEUE_MAX_IN_FLIGHT: String(queue.maxInFlight),
        EXECUTION_QUEUE_SYSTEM_MAX_IN_FLIGHT: String(queue.systemMaxInFlight),
        EXECUTION_QUEUE_MAX_QUEUED: String(queue.maxQueued),
        EXECUTION_QUEUE_MAX_WAIT_HOURS: String(queue.maxQueueWaitHours),
        EXECUTION_QUEUE_FAIRNESS: String(queue.fairness),
    };
}

/**
 * Gives a function the queue settings and the stated actions on the queue table (the table ARN alone, no
 * index), as a policy of its own. A no-op with the queue off unless `opts.whenOff` is set.
 */
export function attachExecutionQueueAccess(
    fun: lambda.Function,
    storageResources: storageResources,
    config: Config.Config,
    actions: string[],
    opts: { whenOff?: boolean } = {}
) {
    const table = storageResources.dynamo.workflowExecutionQueueStorageTable;
    const enabled = executionQueueEnabled(config);
    // `whenOff`: the grant stays with the queue off (the table is always deployed), so a run that was still
    // QUEUED when the queue was turned off can be aborted and its status read. The queue settings follow the
    // switch either way: with them unset the code takes no queue path.
    if (!table || (!enabled && !opts.whenOff)) return;
    for (const [name, value] of Object.entries(executionQueueEnvironment(config))) {
        fun.addEnvironment(name, value);
    }
    attachHandlerPolicy(fun, EXECUTION_QUEUE_POLICY_ID, [
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: [table.tableArn],
        }),
    ]);
}

/** Construct ids, for the tests and the resource list in documentation. */
export const EXECUTION_QUEUE_PROMOTER_ID = "executionQueuePromoter";
export const EXECUTION_QUEUE_STATUS_RULE_ID = "ExecutionQueueStatusChangeRule";
export const EXECUTION_QUEUE_TICK_RULE_ID = "ExecutionQueueTickRule";

/**
 * The promoter and sweeper (handlers/workflows/executionQueuePromoter.py), deployed only with the queue on.
 *
 * Two rules invoke it: a rule on the default event bus for Step Functions "Execution Status Change" events of
 * this deployment's workflow state machines (frees the slot of a run that ended, whoever stopped it, then
 * promotes), and a one-minute schedule (the sweeper: expire stale queued runs, free leaked slots, start a run
 * claimed but never started, rebuild the counter, then promote). Both rules have fixed names so a change set
 * never replaces them, and a missed event costs at most a minute.
 */
export function buildExecutionQueuePromoterFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function | undefined {
    const table = storageResources.dynamo.workflowExecutionQueueStorageTable;
    if (!executionQueueEnabled(config) || !table) return undefined;
    const fun = new lambda.Function(scope, EXECUTION_QUEUE_PROMOTER_ID, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: "handlers.workflows.executionQueuePromoter.lambda_handler",
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(3),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        // Concurrency is bounded in code, not by reserved concurrency (which a small account may not be able
        // to set aside): each invocation frees its own slot, and only the holder of a lane's promoter lease
        // (a conditional row in the queue table, 120 s) promotes; the other invocations of a burst of
        // status-change events leave after one release. backend executionQueue.acquire_promoter_lease.
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            ...executionQueueEnvironment(config),
            // Test hook, read by the promoter and unset in every deployment: a sandbox sets it on this
            // function alone (aws lambda update-function-configuration) to hold a claimed run before its start.
        },
    });
    attachHandlerPolicy(fun, EXECUTION_QUEUE_POLICY_ID, [
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: EXECUTION_QUEUE_LAUNCH_ACTIONS,
            resources: [table.tableArn],
        }),
    ]);
    // The main execution row: read by key or by partition key, updated with the ARN, the status and the abort flag.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:GetItem", "dynamodb:Query", "dynamodb:UpdateItem"],
            resources: [storageResources.dynamo.workflowExecutionsStorageTableV2.tableArn],
        })
    );
    // The locks of a run that never started, and of one ended while it waited.
    attachExecutionLockPolicy(fun, executionLockReleaseStatements(storageResources));
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                "states:StartExecution",
                "states:StopExecution",
                "states:DescribeExecution",
                "states:DescribeStateMachine",
            ],
            resources: [
                IAMArn("*" + config.name + "*").statemachine,
                IAMArn("*" + config.name + "*").statemachineExecution,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachine,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachineExecution,
            ],
        })
    );
    // The stored Step Functions input is on the queued row itself, so the promoter reads no bucket. A run it
    // ends is finished like an abort finishes one: its pipeline rows (index query, guarded update) and the
    // workflow.execution.completed event on the orchestration bus.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:Query"],
            resources: [
                `${storageResources.dynamo.pipelineExecutionsStorageTable.tableArn}/index/${PIPELINE_EXECUTIONS_BY_WORKFLOW_EXECUTION_INDEX}`,
            ],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:UpdateItem"],
            resources: [storageResources.dynamo.pipelineExecutionsStorageTable.tableArn],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["events:PutEvents"],
            resources: [storageResources.eventBridge.orchestrationBus.eventBusArn],
        })
    );
    fun.addEnvironment(
        "ORCHESTRATION_BUS_ARN",
        storageResources.eventBridge.orchestrationBus.eventBusArn
    );
    fun.addEnvironment(
        "ORCHESTRATION_EVENT_SOURCE_PREFIX",
        storageResources.eventBridge.eventSourcePrefix
    );
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    const statusRule = new events.Rule(scope, EXECUTION_QUEUE_STATUS_RULE_ID, {
        description: "Free the queue slot of a VAMS workflow execution that ended, then promote",
        eventPattern: {
            source: ["aws.states"],
            detailType: ["Step Functions Execution Status Change"],
            detail: {
                status: WORKFLOW_STATUS_EVENT_STATUSES,
                stateMachineArn: events.Match.prefix(
                    IAMArn(WORKFLOW_STATE_MACHINE_NAME_PREFIX).statemachine
                ),
            },
        },
    });
    (statusRule.node.defaultChild as events.CfnRule).name =
        workflowStatusChangeRuleName(statusRule);
    statusRule.addTarget(new eventsTargets.LambdaFunction(fun, { retryAttempts: 2 }));

    const tickRule = new events.Rule(scope, EXECUTION_QUEUE_TICK_RULE_ID, {
        description: "Sweep and promote the VAMS workflow execution queue every minute",
        schedule: events.Schedule.rate(Duration.minutes(1)),
    });
    (tickRule.node.defaultChild as events.CfnRule).name = workflowStatusChangeRuleName(tickRule);
    tickRule.addTarget(new eventsTargets.LambdaFunction(fun, { retryAttempts: 0 }));
    return fun;
}

/** The environment variable naming the promoter (backend executionQueue.ENV_PROMOTER_FUNCTION). */
export const EXECUTION_QUEUE_PROMOTER_FUNCTION_ENV = "EXECUTION_QUEUE_PROMOTER_FUNCTION_NAME";

/**
 * Lets each function that frees a queue slot (end-state step, error handler, abort, read-time reconcile) wake the
 * promoter at once when runs are queued (backend executionQueue.wake_promoter): the promoter's name in its
 * environment and lambda:InvokeFunction on the promoter's ARN alone, added to the function's existing
 * ExecutionQueuePolicy. A no-op without a promoter (queue off).
 */
export function grantExecutionQueueWake(
    promoter: lambda.Function | undefined,
    releasers: lambda.Function[]
) {
    if (!promoter) return;
    for (const fun of releasers) {
        fun.addEnvironment(EXECUTION_QUEUE_PROMOTER_FUNCTION_ENV, promoter.functionName);
        const statement = new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [promoter.functionArn],
        });
        const policy = fun.node.tryFindChild(EXECUTION_QUEUE_POLICY_ID) as iam.Policy | undefined;
        if (policy) policy.addStatements(statement);
        else attachHandlerPolicy(fun, EXECUTION_QUEUE_POLICY_ID, [statement]);
    }
}

/** Attaches statements to a handler's role as a policy of their own (see attachExecutionLockPolicy). */
function attachHandlerPolicy(fun: lambda.Function, id: string, statements: iam.PolicyStatement[]) {
    const policy = new iam.Policy(fun, id, { statements });
    fun.role!.attachInlinePolicy(policy);
    fun.node.defaultChild!.node.addDependency(policy);
}

/**
 * handlers/workflows/executionService.py runs as four functions with four roles. EXECUTION_SERVICE_ROUTES
 * names the routes each serves (the handler answers 404 for any other):
 * - `service` (executionService): the asset-scoped and global lists, abort, abort by group and re-run;
 * - `details` (executionDetails): the details view and its paged metadata, files and results;
 * - `logs` (executionLogs): the logs view;
 * - `permanentDelete` (executionPermanentDelete): permanent delete, the only role that can delete
 *   execution rows.
 * Each role holds only the calls its routes make, which keeps every one of them inside IAM's inline
 * policy quota in every partition without a customer managed policy (infra/CLAUDE.md, IAM inline
 * policy budget).
 */
export const EXECUTION_SERVICE_ROUTES_ENV = "EXECUTION_SERVICE_ROUTES";
export const EXECUTION_SERVICE_ROUTE_SET_SERVICE = "service";
export const EXECUTION_SERVICE_ROUTE_SET_DETAILS = "details";
export const EXECUTION_SERVICE_ROUTE_SET_LOGS = "logs";
export const EXECUTION_SERVICE_ROUTE_SET_PERMANENT_DELETE = "permanentDelete";

/** Index of PipelineExecutionsStorageTable on workflowExecutionId: an execution's pipeline rows. */
export const PIPELINE_EXECUTIONS_BY_WORKFLOW_EXECUTION_INDEX = "PipelineExecByWorkflowExecGSI";
/** Index of PipelineTemplateTagSchemaStorageTable on the owning template. */
export const TAG_SCHEMA_BY_TEMPLATE_INDEX = "TagSchemaByTemplateGSI";

/** The seven per-pipeline-execution tables, keyed by pipelineExecutionId. */
function pipelineExecutionSubTables(storageResources: storageResources): dynamodb.Table[] {
    const dynamo = storageResources.dynamo;
    return [
        dynamo.pipelineExecutionInputFilesStorageTable,
        dynamo.pipelineExecutionInputMetadataStorageTable,
        dynamo.pipelineExecutionInputConfigurationStorageTable,
        dynamo.pipelineExecutionOutputFilesStorageTable,
        dynamo.pipelineExecutionOutputMetadataStorageTable,
        dynamo.pipelineExecutionOutputResultsStorageTable,
        dynamo.pipelineExecutionLogsStorageTable,
    ];
}

/** One statement allowing `actions` on `resources` (table ARNs or index ARNs). */
function dynamoStatement(actions: string[], resources: string[]): iam.PolicyStatement {
    return new iam.PolicyStatement({
        effect: iam.Effect.ALLOW,
        actions: actions.map((action) => `dynamodb:${action}`),
        resources,
    });
}

/** A storage table field, or `<field>/index/<index name>` for one index of it. */
type ExecutionTableTarget = keyof storageResources["dynamo"] | `${string}/index/${string}`;

/** The authorization reads every execution route but permanent delete makes before it answers: the
 * main row, the run's input rows and configuration row, its assets (batched, then one by one) and the
 * workflow definition. */
const EXECUTION_AUTHORIZATION_READS: Partial<Record<ExecutionTableTarget, string[]>> = {
    workflowExecutionsStorageTableV2: ["Query"],
    workflowExecutionInputsStorageTable: ["Query"],
    workflowExecutionConfigurationStorageTable: ["GetItem"],
    assetStorageTable: ["BatchGetItem", "Query"],
    workflowStorageTableV2: ["GetItem"],
};

/**
 * Every DynamoDB call each route set makes, by table and by the one index ARN of each index it
 * queries (never `index/*`), with only the actions it calls. The lock table's calls are in the lock
 * policy (executionLockDeleteStatements). backend/tests/handlers/workflows/
 * test_execution_service_route_split.py records each route set's calls against the same lists.
 */
export const EXECUTION_ROUTE_SET_DYNAMO_CALLS: Record<
    string,
    Partial<Record<ExecutionTableTarget, string[]>>
> = {
    // Lists (with the lazy status reconcile), abort and abort by group, re-run.
    [EXECUTION_SERVICE_ROUTE_SET_SERVICE]: {
        ...EXECUTION_AUTHORIZATION_READS,
        workflowExecutionsStorageTableV2: ["Query", "UpdateItem"],
        "workflowExecutionsStorageTableV2/index/WorkflowExecutionsByWorkflowGSI": ["Query"], // pragma: allowlist secret - constant, a table and index name, not a secret
        "workflowExecutionsStorageTableV2/index/WorkflowExecutionsByGroupGSI": ["Query"], // pragma: allowlist secret - constant, a table and index name, not a secret
        "workflowExecutionsStorageTableV2/index/WorkflowExecutionsByDateGSI": ["Query"], // pragma: allowlist secret - constant, a table and index name, not a secret
        "workflowExecutionInputsStorageTable/index/WorkflowExecInputsByAssetGSI": ["Query"], // pragma: allowlist secret - constant, a table and index name, not a secret
        // pragma: allowlist nextline secret
        "workflowExecutionConfigurationStorageTable/index/WorkflowExecConfigByOutputAssetGSI": [
            "Query",
        ],
        pipelineExecutionsStorageTable: ["UpdateItem"],
        [`pipelineExecutionsStorageTable/index/${PIPELINE_EXECUTIONS_BY_WORKFLOW_EXECUTION_INDEX}`]:
            ["Query"],
        // The abort resolves a Deadline Cloud step's farm and queue from its pipeline definition.
        pipelineStorageTableV2: ["GetItem"],
        // The re-run reads the steps' input configuration.
        pipelineExecutionInputConfigurationStorageTable: ["Query"],
    },
    // The details view (with the lazy status reconcile) and its paged collections.
    [EXECUTION_SERVICE_ROUTE_SET_DETAILS]: {
        ...EXECUTION_AUTHORIZATION_READS,
        workflowExecutionsStorageTableV2: ["Query", "UpdateItem"],
        pipelineExecutionsStorageTable: ["UpdateItem"],
        [`pipelineExecutionsStorageTable/index/${PIPELINE_EXECUTIONS_BY_WORKFLOW_EXECUTION_INDEX}`]:
            ["Query"],
        pipelineStorageTableV2: ["BatchGetItem", "GetItem"],
        pipelineExecutionInputConfigurationStorageTable: ["Query"],
        pipelineExecutionInputMetadataStorageTable: ["Query"],
        pipelineExecutionOutputFilesStorageTable: ["Query"],
        pipelineExecutionOutputMetadataStorageTable: ["BatchGetItem", "Query"],
        pipelineExecutionOutputResultsStorageTable: ["Query"],
        "assetFileVersionHistoryStorageTable/index/WorkflowExecutionIdIndex": ["Query"],
    },
    // The logs view: the pipeline rows and their recorded log sources.
    [EXECUTION_SERVICE_ROUTE_SET_LOGS]: {
        ...EXECUTION_AUTHORIZATION_READS,
        [`pipelineExecutionsStorageTable/index/${PIPELINE_EXECUTIONS_BY_WORKFLOW_EXECUTION_INDEX}`]:
            ["Query"],
        pipelineExecutionLogsStorageTable: ["Query"],
    },
};

/**
 * The statements for one route set's calls: one per distinct action set, naming each table or index
 * once, so a table that is read and updated costs one ARN rather than two.
 */
export function executionRouteSetDynamoStatements(
    storageResources: storageResources,
    routeSet: string
): iam.PolicyStatement[] {
    const calls = EXECUTION_ROUTE_SET_DYNAMO_CALLS[routeSet];
    if (!calls) {
        throw new Error(`No DynamoDB calls are recorded for execution route set ${routeSet}`);
    }
    const dynamo = storageResources.dynamo as unknown as Record<string, dynamodb.Table>;
    const byActions = new Map<string, string[]>();
    for (const [target, actions] of Object.entries(calls) as [string, string[]][]) {
        const [field, index] = target.split("/index/");
        const table = dynamo[field];
        if (!table) {
            throw new Error(`Execution route set ${routeSet} names an unknown table ${field}`);
        }
        const key = [...actions].sort().join(",");
        const resources = byActions.get(key) ?? [];
        resources.push(index ? `${table.tableArn}/index/${index}` : table.tableArn);
        byActions.set(key, resources);
    }
    return [...byActions.entries()].map(([actions, resources]) =>
        dynamoStatement(actions.split(","), resources)
    );
}

/**
 * Every DynamoDB call the permanent-delete route makes, each table named once with only the actions it
 * receives, on table ARNs and the one index the route queries:
 * - the main row: read by key and deleted; the configuration row: read and deleted;
 * - the workflow input rows and the seven per-pipeline tables: queried by partition key and deleted
 *   through a batch writer (IAM's BatchWriteItem does not separate puts from deletes);
 * - the pipeline rows: listed through their by-execution index and deleted one by one;
 * - the authorization reads: the workflow definition by key and the run's assets by key.
 * backend/tests/handlers/workflows/test_execution_service_route_split.py records the route's calls
 * against this same list.
 */
export function executionPermanentDeleteDynamoStatements(
    storageResources: storageResources
): iam.PolicyStatement[] {
    const dynamo = storageResources.dynamo;
    return [
        dynamoStatement(
            ["Query", "DeleteItem"],
            [dynamo.workflowExecutionsStorageTableV2.tableArn]
        ),
        dynamoStatement(
            ["GetItem", "DeleteItem"],
            [dynamo.workflowExecutionConfigurationStorageTable.tableArn]
        ),
        dynamoStatement(
            ["Query", "BatchWriteItem"],
            [
                dynamo.workflowExecutionInputsStorageTable.tableArn,
                ...pipelineExecutionSubTables(storageResources).map((t) => t.tableArn),
            ]
        ),
        dynamoStatement(["DeleteItem"], [dynamo.pipelineExecutionsStorageTable.tableArn]),
        dynamoStatement(
            ["Query"],
            [
                `${dynamo.pipelineExecutionsStorageTable.tableArn}/index/${PIPELINE_EXECUTIONS_BY_WORKFLOW_EXECUTION_INDEX}`,
                dynamo.assetStorageTable.tableArn,
            ]
        ),
        dynamoStatement(["GetItem"], [dynamo.workflowStorageTableV2.tableArn]),
    ];
}

/**
 * Every DynamoDB call the execute handler makes, each table named once with only the actions it
 * receives, on table ARNs and the one index the handler queries:
 * - the launch inputs: the workflow and pipeline definitions by key, the assets and their bucket rows
 *   by key, the locations of assets nested in an input's asset by the asset table's location index (a
 *   nested asset's files are not the input asset's), the default bucket by a filtered scan, the template
 *   rows by key and by pipeline, and the tag schema by its template index;
 * - the execution records: the main row (and its UpdateItem, which the skip record of a launch refused
 *   by a concurrency restriction is written with), the workflow input and configuration rows, the
 *   pipeline rows and their configuration snapshots, and the input-metadata rows through a batch writer.
 * The lock table's calls are in the role's lock policy, and the metadata schema reads in a policy of
 * their own. backend/tests/handlers/workflows/test_execute_workflow_dynamodb_calls.py records the
 * handler's calls against this same list.
 */
export function executeWorkflowDynamoStatements(
    storageResources: storageResources
): iam.PolicyStatement[] {
    const dynamo = storageResources.dynamo;
    return [
        dynamoStatement(
            ["GetItem"],
            [dynamo.workflowStorageTableV2.tableArn, dynamo.pipelineStorageTableV2.tableArn]
        ),
        dynamoStatement(
            ["Query"],
            [
                dynamo.assetStorageTable.tableArn,
                `${dynamo.assetStorageTable.tableArn}/index/${ASSET_LOCATION_INDEX}`,
                `${dynamo.pipelineTemplateTagSchemaStorageTable.tableArn}/index/${TAG_SCHEMA_BY_TEMPLATE_INDEX}`,
            ]
        ),
        dynamoStatement(["Query", "Scan"], [dynamo.s3AssetBucketsStorageTable.tableArn]),
        dynamoStatement(["GetItem", "Query"], [dynamo.pipelineTemplatesStorageTable.tableArn]),
        dynamoStatement(
            ["GetItem", "PutItem", "UpdateItem"],
            [dynamo.workflowExecutionsStorageTableV2.tableArn]
        ),
        dynamoStatement(
            ["PutItem"],
            [
                dynamo.workflowExecutionInputsStorageTable.tableArn,
                dynamo.workflowExecutionConfigurationStorageTable.tableArn,
                dynamo.pipelineExecutionsStorageTable.tableArn,
                dynamo.pipelineExecutionInputConfigurationStorageTable.tableArn,
            ]
        ),
        dynamoStatement(
            ["BatchWriteItem"],
            [dynamo.pipelineExecutionInputMetadataStorageTable.tableArn]
        ),
    ];
}

/** The Step Functions execution ARN patterns a VAMS workflow execution runs under. */
function workflowExecutionArnPatterns(config: Config.Config): string[] {
    return [
        IAMArn("*" + config.name + "*").statemachineExecution,
        IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachineExecution,
    ];
}

/** Construct id of the policy that carries the execute handler's metadata schema reads. */
export const EXECUTE_METADATA_SCHEMA_READ_POLICY_ID = "MetadataSchemaReadPolicy";

/**
 * The reads the execute handler makes for metadataInputs.metadataSchema, and nothing more: a Query on
 * the schema table's database/entity-type index for each involved database and entity type, and a
 * GetItem on the database table for that database's restrictMetadataOutsideSchemas flag. Each is
 * granted on the one index ARN or the table ARN, not on `index/*` as Table.grantReadData() would add.
 * Attached as a policy of its own, like the lock statements, so the role's default policy and its
 * overflow split are the same as before. The customer managed key permissions come from
 * kmsKeyLambdaPermissionAddToResourcePolicy, which the execute handler already applies.
 */
function executeMetadataSchemaReadStatements(storageResources: storageResources) {
    return [
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:Query"],
            resources: [
                `${storageResources.dynamo.metadataSchemaStorageTableV2.tableArn}/index/${METADATA_SCHEMA_DATABASE_ENTITY_TYPE_INDEX}`,
            ],
        }),
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:GetItem"],
            resources: [storageResources.dynamo.databaseStorageTable.tableArn],
        }),
    ];
}

/**
 * One function running the execution service handler for one route set, with the grants every route
 * set shares: the customer managed key, the authorization tables and audit logs, and the resource-name
 * parameters. Table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX).
 */
function newExecutionServiceFunction(
    scope: Construct,
    id: string,
    routeSet: string,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = new lambda.Function(scope, id, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: "handlers.workflows.executionService.lambda_handler",
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: { [EXECUTION_SERVICE_ROUTES_ENV]: routeSet },
    });
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * Adds statements to a handler's role as inline statements of its default policy (#1499). What does
 * not fit the role's inline policy CDK moves into its generated overflow policies (infra/CLAUDE.md,
 * IAM Inline Policy Budget); VAMS creates no managed policy of its own.
 */
function addHandlerStatements(fun: lambda.Function, statements: iam.PolicyStatement[]) {
    for (const statement of statements) {
        fun.addToRolePolicy(statement);
    }
}

/**
 * Lets a function publish the workflow.execution.completed event on the orchestration bus, for a
 * terminal status it writes: the service function's abort, list reconcile and Step Functions status
 * change, and the details function's reconcile (development, #749). The logs and permanent-delete
 * functions write no terminal status and get neither the grant nor the variables.
 */
function addCompletionEventPublish(fun: lambda.Function, storageResources: storageResources) {
    fun.addEnvironment(
        "ORCHESTRATION_BUS_ARN",
        storageResources.eventBridge.orchestrationBus.eventBusArn
    );
    fun.addEnvironment(
        "ORCHESTRATION_EVENT_SOURCE_PREFIX",
        storageResources.eventBridge.eventSourcePrefix
    );
    storageResources.eventBridge.orchestrationBus.grantPutEventsTo(fun);
}

/** Every Step Functions state machine and execution ARN pattern a VAMS run and its registered pipeline
 * sub-executions run under (CDK-generated sub-state-machine names, see the constant above). */
function executionStateMachineArns(config: Config.Config, kind: "statemachine" | "execution") {
    return [
        "*" + config.name + "*",
        BACKEND_GENERATED_NAME_PATTERN,
        PIPELINE_SUB_STATE_MACHINE_PATTERN,
    ]
        .map((pattern) => IAMArn(pattern))
        .map((arn) => (kind === "statemachine" ? arn.statemachine : arn.statemachineExecution));
}

/**
 * The log groups the lazy status reconcile of a list or details read captures a run's log from when it
 * finds the run stopped outside VAMS: the group the execution's own record names, which every launch
 * sets to the shared workflow log group, and the config-name groups an older record may name (the
 * scope the execution service held before the route split). Suffixed with ':*' for stream-level reads.
 */
function addWorkflowLogCaptureGrant(
    fun: lambda.Function,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config
) {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["logs:FilterLogEvents"],
            resources: [
                workflowsLogGroup.logGroupArn,
                workflowsLogGroup.logGroupArn + ":*",
                IAMArn("*" + config.name + "*").loggroup,
                IAMArn("*" + config.name + "*").loggroup + ":*",
            ],
        })
    );
}

/**
 * Describe a registered SageMaker training job or pipeline execution (details and logs views), and on
 * the abort also stop it. Job and pipeline execution names are recorded on registration rows at run
 * time, so the resources are this account and Region's training-job and pipeline-execution
 * namespaces; the handler only ever passes an ARN read from a registration row on the execution being
 * aborted or read.
 */
function addSageMakerSubProcessGrant(fun: lambda.Function, config: Config.Config, stop: boolean) {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                ...(stop ? ["sagemaker:StopTrainingJob", "sagemaker:StopPipelineExecution"] : []),
                "sagemaker:DescribeTrainingJob",
                "sagemaker:DescribePipelineExecution",
            ],
            resources: [
                `arn:${Partition()}:sagemaker:${config.env.region}:${
                    config.env.account
                }:training-job/*`,
                `arn:${Partition()}:sagemaker:${config.env.region}:${
                    config.env.account
                }:pipeline/*/execution/*`,
            ],
        })
    );
    addIamNagSuppressions(fun, [
        {
            id: "AwsSolutions-IAM5",
            reason: SAGEMAKER_SUB_PROCESS_NAG_REASON,
            appliesTo: [{ regex: "/^Resource::arn:.*:sagemaker:.*$/g" }],
        },
    ]);
}

/**
 * Deadline Cloud job calls on this account and Region's farm hierarchy. Farm and queue ids come from
 * the pipeline record, not from configuration, so they are not known at deploy time; the handler only
 * ever passes a farm/queue read from the pipeline definition of the execution being aborted or read,
 * and a job id it either read from that execution's registration rows or matched by the execution's
 * own id in the reserved VamsPipelineExecutionId job parameter.
 */
function addDeadlineJobGrant(fun: lambda.Function, config: Config.Config, actions: string[]) {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions,
            resources: [
                `arn:${Partition()}:deadline:${config.env.region}:${config.env.account}:farm/*`,
            ],
        })
    );
    addIamNagSuppressions(fun, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Deadline Cloud farm, queue and job ids are recorded on VAMS pipeline records rather than " +
                "known at deploy time, so the Deadline Cloud job actions are scoped to this account and " +
                "Region's farm hierarchy. The handler only ever passes a farm/queue read from the pipeline " +
                "definition of the execution being aborted or read, and a job id it either read from that " +
                "execution's registration rows or matched by the execution's own id in a reserved job " +
                "parameter.",
            appliesTo: [{ regex: "/^Resource::arn:.*:deadline:.*$/g" }],
        },
    ]);
}

/**
 * The execution service: the asset-scoped and global lists, abort, abort by group and re-run
 * (EXECUTION_SERVICE_ROUTES `service`). The details view, the logs view and permanent delete run the
 * same handler on functions of their own (buildExecutionDetailsFunction, buildExecutionLogsFunction,
 * buildExecutionPermanentDeleteFunction).
 */
export function buildExecutionServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = newExecutionServiceFunction(
        scope,
        "executionService",
        EXECUTION_SERVICE_ROUTE_SET_SERVICE,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets
    );
    // The asset-scoped and global execution lists return NextToken.
    grantPagingTokenSecretRead(fun, storageResources);
    for (const statement of executionRouteSetDynamoStatements(
        storageResources,
        EXECUTION_SERVICE_ROUTE_SET_SERVICE
    )) {
        fun.addToRolePolicy(statement);
    }
    addCompletionEventPublish(fun, storageResources);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // The list reconcile and the abort describe a run's execution; the abort stops it and its
            // registered pipeline sub-executions.
            actions: ["states:DescribeExecution", "states:StopExecution"],
            resources: executionStateMachineArns(config, "execution"),
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // Terminate a Batch job a pipeline registered as an abortable sub-process. Needed only
            // for jobs a pipeline submits ITSELF: a job submitted through the Step Functions `.sync`
            // Batch integration is stopped by StopExecution on its state machine (granted above).
            // AWS Batch generates job ids with no deployment-specific prefix to scope on, so the
            // resource is every job of this account and Region; the abort path only ever passes an id
            // read from a registration row on the execution being aborted.
            actions: ["batch:TerminateJob"],
            resources: [batchJobArnPattern(config)],
        })
    );
    // Gated the same way the createJob grant is: with the execution type disabled no pipeline can be
    // registered as DeadlineCloud, so no execution can hold a job to cancel, and the grant would be
    // standing access to every farm in the account for code paths that cannot run.
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
        // Cancel a Deadline Cloud farm job on abort. The task is `createJob.waitForTaskToken`, so Step
        // Functions holds the token and NOT the job: StopExecution on the state machine leaves the job
        // running (and billing) on the farm, which is why an explicit cancel is required here.
        // ListJobs + GetJob are what make a QUEUED job cancellable. The job is otherwise identified
        // from a registration written by the job-status callback, and that callback only runs on a
        // status CHANGE; a job sitting queued with no worker never produces one. Discovery walks the
        // pipeline's queue and matches the reserved VamsPipelineExecutionId job parameter instead.
        addDeadlineJobGrant(fun, config, [
            "deadline:UpdateJob",
            "deadline:ListJobs",
            "deadline:GetJob",
        ]);
    }
    addSageMakerSubProcessGrant(fun, config, true);
    addWorkflowLogCaptureGrant(fun, workflowsLogGroup, config);
    // Concurrency lock rows are released when an execution is aborted and when a list read observes a
    // run stopped outside VAMS. The workflow and input rows the release reads are granted above
    // already, so only the lock-table calls are attached, in the lock policy of their own like every
    // other lock holder's (owner decision 2026-11-14): CDK splits only a role's default policy, so its
    // overflow policies can never hold them.
    attachExecutionLockPolicy(fun, executionLockDeleteStatements(storageResources));
    // Abort of a queued run and the slot release of an aborted one; the queue status route reads the
    // counter row and the oldest queued row of each lane.
    attachExecutionQueueAccess(
        fun,
        storageResources,
        config,
        [...EXECUTION_QUEUE_RELEASE_ACTIONS, "dynamodb:Query"],
        { whenOff: true }
    );
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

/**
 * The read grants the details and logs views share: describing a run's execution, its history (the
 * per-step view and the whole-execution log view render it) and a registered sub-SFN's state machine
 * (which names its CloudWatch log group), a registered Batch job's status and container log stream,
 * and a registered SageMaker job.
 */
function addExecutionReadGrants(fun: lambda.Function, config: Config.Config) {
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                "states:DescribeExecution",
                "states:GetExecutionHistory",
                "states:DescribeStateMachine",
            ],
            resources: [
                ...executionStateMachineArns(config, "statemachine"),
                ...executionStateMachineArns(config, "execution"),
            ],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // DescribeJobs supports no resource-level scoping (its only resource type is `*`); the
            // handler only ever passes job ids read from registration rows of the execution being read.
            actions: ["batch:DescribeJobs"],
            resources: ["*"],
        })
    );
    suppressCdkNagUnscopableResourceWildcard(
        fun,
        "batch:DescribeJobs is read-only and supports no resource-level permissions, so Resource " +
            "must be '*'. Batch resolves job ids in the caller's own account and Region, and the " +
            "handler only passes job ids read from registration rows of the execution being read."
    );
    addSageMakerSubProcessGrant(fun, config, false);
}

/**
 * The details view and its paged metadata, files and results (EXECUTION_SERVICE_ROUTES `details`). A
 * details read reconciles a run it finds stopped outside VAMS the way a list read does: it updates the
 * main and pipeline rows, captures the run's log and releases its locks.
 */
export function buildExecutionDetailsFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = newExecutionServiceFunction(
        scope,
        "executionDetails",
        EXECUTION_SERVICE_ROUTE_SET_DETAILS,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets
    );
    for (const statement of executionRouteSetDynamoStatements(
        storageResources,
        EXECUTION_SERVICE_ROUTE_SET_DETAILS
    )) {
        fun.addToRolePolicy(statement);
    }
    addCompletionEventPublish(fun, storageResources);
    addExecutionReadGrants(fun, config);
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
        // A registered Deadline Cloud job's name and status for the per-step view.
        addDeadlineJobGrant(fun, config, ["deadline:GetJob"]);
    }
    addWorkflowLogCaptureGrant(fun, workflowsLogGroup, config);
    attachExecutionLockPolicy(fun, executionLockDeleteStatements(storageResources));
    attachExecutionQueueAccess(fun, storageResources, config, EXECUTION_QUEUE_RELEASE_ACTIONS);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

/** The logs view (EXECUTION_SERVICE_ROUTES `logs`): whole-execution and per-step log sources. */
export function buildExecutionLogsFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = newExecutionServiceFunction(
        scope,
        "executionLogs",
        EXECUTION_SERVICE_ROUTE_SET_LOGS,
        lambdaCommonBaseLayer,
        storageResources,
        config,
        vpc,
        subnets
    );
    for (const statement of executionRouteSetDynamoStatements(
        storageResources,
        EXECUTION_SERVICE_ROUTE_SET_LOGS
    )) {
        fun.addToRolePolicy(statement);
    }
    addExecutionReadGrants(fun, config);
    // Gated the same way the createJob grant is (see buildExecutionServiceFunction).
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
        // GetJob resolves a registered job's name and status; ListSessions lists the job's sessions.
        // Each session is one CloudWatch log stream in the queue's shared
        // '/aws/deadline/{farmId}/{queueId}' group, and the lines carry no VAMS id, so the streams are
        // read by exact session id (log-group grant below).
        addDeadlineJobGrant(fun, config, ["deadline:GetJob", "deadline:ListSessions"]);
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeLogStreams"],
                // Deadline Cloud writes session logs to the queue's own group
                // '/aws/deadline/{farmId}/{queueId}', one stream per session, shared by every job of
                // the queue. Farm and queue ids come from the pipeline record, so the group is not
                // known at deploy time; the handler only ever reads the streams named by the session
                // ids ListSessions returned for a job registered on the execution being read. Suffixed
                // with ':*' for stream-level reads, as the log-group statement below.
                resources: [
                    IAMArn("/aws/deadline/*").loggroup,
                    IAMArn("/aws/deadline/*").loggroup + ":*",
                ],
            })
        );
        addIamNagSuppressions(fun, [
            {
                id: "AwsSolutions-IAM5",
                reason:
                    "Deadline Cloud session logs land in the queue's own '/aws/deadline/<farmId>/<queueId>' " +
                    "log group, and farm and queue ids are recorded on VAMS pipeline records rather than " +
                    "known at deploy time, so the logs read is scoped to this account and Region's Deadline " +
                    "log-group namespace. The handler only ever reads the streams named by the session ids " +
                    "Deadline Cloud returned for a job registered on the execution being read.",
                appliesTo: [
                    {
                        regex: "/^Resource::arn:.*:logs:.*:log-group:/aws/deadline/\\*(:\\*)?$/g",
                    },
                ],
            },
        ]);
    }
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeLogStreams"],
            // Read scope covers the whole-execution and per-pipeline-step log sources the logs API
            // reads. Two groups are VAMS's own and always granted:
            //   (1) the shared workflow SFN log group — granted by its actual ARN (name is
            //       '/aws/vendedlogs/vamsPipelineWorkflows<hash>', lowercase 'vams');
            //   (2) config-name-based groups (the audit/log groups that embed the config name).
            // Every other group a pipeline may register as a per-stage log source comes from
            // app.pipelines.executionLogReadPrefixes, used verbatim as log-group resource names (a
            // trailing '*' is a prefix). IAM resource matching is CASE-SENSITIVE, which is why the
            // defaults list BOTH '/aws/vendedlogs/VAMSStateMachine-*' and
            // '/aws/vendedlogs/VAMSstateMachine-*' (pipeline state machines), the pipeline container
            // group '/aws/vendedlogs/Pipelines/*' (the ECS pipelines and the eight Fargate Batch
            // pipelines: coordinate transform, Blender renderer, 3D thumbnail, PDAL, Potree, video
            // SOP/BOM extraction, the GenAI CAD STEP agent on its `fargate` runtime, and Miris
            // upload), AWS Batch's default container group '/aws/batch/job' and SageMaker's
            // '/aws/sagemaker/TrainingJobs'. getConfig() rejects
            // '*', '/' and anything outside '/aws/', so the grant can never widen to the whole
            // vended-log namespace. Each entry is suffixed with ':*' for stream-level reads.
            resources: [
                workflowsLogGroup.logGroupArn,
                workflowsLogGroup.logGroupArn + ":*",
                IAMArn("*" + config.name + "*").loggroup,
                IAMArn("*" + config.name + "*").loggroup + ":*",
                ...(
                    config.app.pipelines.executionLogReadPrefixes ??
                    Config.DEFAULT_EXECUTION_LOG_READ_PREFIXES
                ).flatMap((prefix) => [IAMArn(prefix).loggroup, IAMArn(prefix).loggroup + ":*"]),
            ],
        })
    );
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

/**
 * Permanent delete of an execution's DynamoDB rows (DELETE /workflows/executions/{executionId}/permanent),
 * on its own role. The same handler module as the execution service, serving only this route, so the
 * role that can delete every execution row is reachable through one admin-gated route alone and the
 * execution service's role holds no delete.
 */
export function buildExecutionPermanentDeleteFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const fun = new lambda.Function(scope, "executionPermanentDelete", {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: "handlers.workflows.executionService.lambda_handler",
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        // Table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX).
        environment: {
            [EXECUTION_SERVICE_ROUTES_ENV]: EXECUTION_SERVICE_ROUTE_SET_PERMANENT_DELETE,
        },
    });
    for (const statement of executionPermanentDeleteDynamoStatements(storageResources)) {
        fun.addToRolePolicy(statement);
    }
    // The in-progress guard: a row not yet terminal is deleted only once its Step Functions execution
    // is confirmed stopped.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["states:DescribeExecution"],
            resources: workflowExecutionArnPatterns(config),
        })
    );
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);

    return fun;
}

/**
 * The launch handler's timeout. It is also passed to the handler, which takes over a lock row older
 * than this (plus a margin) whose holder wrote no execution record: that launch died mid-way.
 */
export const EXECUTE_WORKFLOW_TIMEOUT = Duration.minutes(15);

/**
 * Asset-less multi-file execute handler. Reads the V2 workflow/pipeline/template/tag-schema tables +
 * the buckets table (default run bucket + per-input asset buckets), writes the V2 execution records,
 * and starts the workflow state machine. Run I/O lives in the default asset bucket; input files are
 * read from their own asset buckets and output write-back targets the output asset bucket, so it
 * needs read/write across all asset buckets.
 */
export function buildExecuteWorkflowV2Function(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    metadataServiceFunction: lambda.IFunction,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "executeWorkflow";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.workflows.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: EXECUTE_WORKFLOW_TIMEOUT,
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            METADATA_SERVICE_LAMBDA_FUNCTION_NAME: metadataServiceFunction.functionName,
            WORKFLOW_EXECUTION_LOG_GROUP_ARN: workflowsLogGroup.logGroupArn,
            ORCHESTRATION_BUS_ARN: storageResources.eventBridge.orchestrationBus.eventBusArn,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
            // Block launching an execution whose referenced pipeline is DeadlineCloud when the type
            // is disabled (covers a pipeline created while enabled, then the deployment disabling it).
            DEADLINE_CLOUD_EXECUTION_TYPE_ENABLED: config.app.pipelines
                .deadlineCloudExecutionTypeEnabled
                ? "true"
                : "false",
            EXECUTE_WORKFLOW_TIMEOUT_SECONDS: EXECUTE_WORKFLOW_TIMEOUT.toSeconds().toString(),
            // A caller's run is refused when an input file's asset is quarantined, as a download is
            // (common/compliance/quarantineGuard.py); the asset-state table name resolves from SSM.
            ...(config.app.compliance.quarantineBlocksDownload && {
                COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD: "true",
            }),
        },
    });

    for (const statement of executeWorkflowDynamoStatements(storageResources)) {
        fun.addToRolePolicy(statement);
    }
    if (config.app.compliance.quarantineBlocksDownload) {
        // check_quarantine_block reads one asset-state row by key per input asset.
        fun.addToRolePolicy(
            dynamoStatement(
                ["GetItem"],
                [storageResources.dynamo.complianceAssetStateStorageTable.tableArn]
            )
        );
    }
    // Concurrency locks: taken before the state machine starts (a conflicting row whose holder has no
    // main execution row, read above, may be taken over), released when a launch fails after acquiring.
    attachExecutionLockPolicy(fun, [
        onExecutionLocksTable(storageResources, EXECUTION_LOCK_ACQUIRE_ACTIONS),
    ]);
    // Run cap and fair queue (only with the queue on): the launch takes a slot or queues the run.
    attachExecutionQueueAccess(fun, storageResources, config, EXECUTION_QUEUE_LAUNCH_ACTIONS);
    // metadataInputs.metadataSchema: the schema records and each schema database's restrict flag.
    attachHandlerPolicy(
        fun,
        EXECUTE_METADATA_SCHEMA_READ_POLICY_ID,
        executeMetadataSchemaReadStatements(storageResources)
    );
    storageResources.s3.assetAuxiliaryBucket.grantReadWrite(fun);
    metadataServiceFunction.grantInvoke(fun);

    grantReadWritePermissionsToAllAssetBuckets(fun, "read");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // StopExecution compensates a launch whose execution records could not be written: the
            // state machine is already running, so it is stopped rather than left with no VAMS
            // records (invisible to the executions list and unreachable by the abort API).
            actions: [
                "states:StartExecution",
                "states:StopExecution",
                "states:DescribeStateMachine",
                "states:DescribeExecution",
            ],
            resources: [
                IAMArn("*" + config.name + "*").statemachine,
                IAMArn("*" + config.name + "*").statemachineExecution,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachine,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachineExecution,
            ],
        })
    );
    return fun;
}

export function buildProcessWorkflowExecutionOutputFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    fileUploadLambdaFunction: lambda.Function,
    metadataServiceFunction: lambda.IFunction,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "processWorkflowExecutionOutput";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        // SFN-invoked execution handlers live under handlers/workflows/sfn/.
        handler: `handlers.workflows.sfn.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined, //Use VPC when flagged to use for all lambdas
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            // Table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX).
            FILE_UPLOAD_LAMBDA_FUNCTION_NAME: fileUploadLambdaFunction.functionName,
            METADATA_SERVICE_LAMBDA_FUNCTION_NAME: metadataServiceFunction.functionName,
            WORKFLOW_EXECUTION_LOG_GROUP_ARN: workflowsLogGroup.logGroupArn,
            // The workflow.execution.completed event is published to the orchestration bus.
            ORCHESTRATION_BUS_ARN: storageResources.eventBridge.orchestrationBus.eventBusArn,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
        },
    });

    fileUploadLambdaFunction.grantInvoke(fun);
    metadataServiceFunction.grantInvoke(fun);
    // The completion event's PutEvents on the orchestration bus, inline like every VAMS grant (#1499).
    addHandlerStatements(fun, [
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["events:PutEvents"],
            resources: [storageResources.eventBridge.orchestrationBus.eventBusArn],
        }),
    ]);

    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    storageResources.dynamo.assetUploadsStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.workflowExecutionsStorageTableV2.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionsStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionOutputFilesStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionOutputMetadataStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionOutputResultsStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionLogsStorageTable.grantReadWriteData(fun);
    // Records the run's outputTypes on the configuration row created at launch: a single UpdateItem.
    storageResources.dynamo.workflowExecutionConfigurationStorageTable.grant(
        fun,
        "dynamodb:UpdateItem"
    );
    // The end-state step releases the run's concurrency locks.
    attachExecutionLockPolicy(fun, executionLockReleaseStatements(storageResources));
    attachExecutionQueueAccess(fun, storageResources, config, EXECUTION_QUEUE_RELEASE_ACTIONS);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeLogStreams"],
            // Reads the shared workflow SFN log group to capture a run's logs on completion. Granted
            // by that group's actual ARN (its name embeds lowercase 'vams'); the config-name pattern
            // is kept as a superset for any other VAMS-named group this handler may read.
            resources: [
                workflowsLogGroup.logGroupArn,
                workflowsLogGroup.logGroupArn + ":*",
                IAMArn("*" + config.name + "*").loggroup,
                IAMArn("*" + config.name + "*").loggroup + ":*",
            ],
        })
    );

    grantReadWritePermissionsToAllAssetBuckets(fun, "readWrite");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

export function buildInterimPipelineTrackingFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "interimPipelineTracking";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        // SFN-invoked execution handlers live under handlers/workflows/sfn/.
        handler: `handlers.workflows.sfn.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            // DynamoDB table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX). Only non-SSM
            // values are set here: the orchestration bus ARN + event source prefix written into
            // each next pipeline's manifest.
            ORCHESTRATION_BUS_ARN: storageResources.eventBridge.orchestrationBus.eventBusArn,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
            // Each next manifest's inputAssets carries the input assets' quarantine state, as step 1's
            // does (common/compliance/quarantineGuard.py); the asset-state table name resolves from SSM.
            ...(config.app.compliance.quarantineBlocksDownload && {
                COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD: "true",
            }),
        },
    });
    // The main execution row belongs to the launch, interim-status and end-state handlers; this
    // lambda advances only the per-pipeline rows, so the main table is read only.
    storageResources.dynamo.workflowExecutionsStorageTableV2.grantReadData(fun);
    storageResources.dynamo.pipelineExecutionsStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionOutputFilesStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.workflowExecutionInputsStorageTable.grantReadData(fun);
    storageResources.dynamo.pipelineExecutionInputConfigurationStorageTable.grantReadData(fun);
    // A folder input of the next step leaves out the files of assets nested in it, whose locations are
    // read from the asset table's location index, that index only (#1207 D9).
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:Query"],
            resources: [
                `${storageResources.dynamo.assetStorageTable.tableArn}/index/${ASSET_LOCATION_INDEX}`,
            ],
        })
    );
    // The next manifest's inputAssets: one asset record by key per distinct input asset, and while the
    // quarantine block is on, its asset-state row (check_quarantine_block reads one row by key).
    fun.addToRolePolicy(
        dynamoStatement(["GetItem"], [storageResources.dynamo.assetStorageTable.tableArn])
    );
    if (config.app.compliance.quarantineBlocksDownload) {
        fun.addToRolePolicy(
            dynamoStatement(
                ["GetItem"],
                [storageResources.dynamo.complianceAssetStateStorageTable.tableArn]
            )
        );
    }
    // The Region-routing S3 client resolves a bucket name's Region through the buckets table.
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    // Reads original input files + output-files folder, and writes the next pipeline's
    // resolved input manifest into the asset bucket execution input folder.
    grantReadWritePermissionsToAllAssetBuckets(fun, "read");
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

export function buildHandleExecutionErrorFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    workflowsLogGroup: logs.LogGroup,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "handleExecutionError";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        // SFN-invoked execution handlers live under handlers/workflows/sfn/.
        handler: `handlers.workflows.sfn.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            // DynamoDB table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX). Only the
            // non-SSM shared workflow SFN log group ARN is set here (used to pull failed-run logs).
            WORKFLOW_EXECUTION_LOG_GROUP_ARN: workflowsLogGroup.logGroupArn,
            // The workflow.execution.completed event is published to the orchestration bus.
            ORCHESTRATION_BUS_ARN: storageResources.eventBridge.orchestrationBus.eventBusArn,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
        },
    });
    storageResources.dynamo.workflowExecutionsStorageTableV2.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionsStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineExecutionLogsStorageTable.grantReadWriteData(fun);
    storageResources.eventBridge.orchestrationBus.grantPutEventsTo(fun);
    // A failed run's outputTypes are derived from whatever output rows exist at failure (one
    // existence query per output table) and recorded on the launch-time configuration row.
    storageResources.dynamo.pipelineExecutionOutputFilesStorageTable.grantReadData(fun);
    storageResources.dynamo.pipelineExecutionOutputMetadataStorageTable.grantReadData(fun);
    storageResources.dynamo.pipelineExecutionOutputResultsStorageTable.grantReadData(fun);
    // One UpdateItem on the configuration row, by its key: the table ARN alone (Table.grant would add
    // the table's index ARNs, which an UpdateItem never names), keeping the role under its budget.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:UpdateItem"],
            resources: [
                storageResources.dynamo.workflowExecutionConfigurationStorageTable.tableArn,
            ],
        })
    );
    // The error handler releases the failed run's concurrency locks.
    attachExecutionLockPolicy(fun, executionLockReleaseStatements(storageResources));
    attachExecutionQueueAccess(fun, storageResources, config, EXECUTION_QUEUE_RELEASE_ACTIONS);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["logs:FilterLogEvents", "logs:GetLogEvents", "logs:DescribeLogStreams"],
            // Pulls the failed run's logs from the shared workflow SFN log group; granted by that
            // group's actual ARN, plus the config-name pattern as a superset for other VAMS groups.
            resources: [
                workflowsLogGroup.logGroupArn,
                workflowsLogGroup.logGroupArn + ":*",
                IAMArn("*" + config.name + "*").loggroup,
                IAMArn("*" + config.name + "*").loggroup + ":*",
            ],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // Stop the Step Functions sub-execution an in-flight pipeline registered, before its row
            // is stamped terminal — a terminal row is no longer a candidate for the abort API, so a
            // sub-execution left running here has no in-product remedy. Scoped exactly as the abort
            // path's grant is: the two act on the same registered sub-executions.
            actions: ["states:StopExecution"],
            resources: [
                IAMArn("*" + config.name + "*").statemachine,
                IAMArn("*" + config.name + "*").statemachineExecution,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachine,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachineExecution,
                // Registered pipeline sub-executions (CDK-generated names — see the constant above).
                IAMArn(PIPELINE_SUB_STATE_MACHINE_PATTERN).statemachine,
                IAMArn(PIPELINE_SUB_STATE_MACHINE_PATTERN).statemachineExecution,
            ],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // Terminate a Batch job a pipeline submitted ITSELF and registered: a job submitted
            // through the Step Functions `.sync` Batch integration is stopped by StopExecution on
            // its state machine (granted above). AWS Batch generates job ids with no
            // deployment-specific prefix to scope on, so the resource is every job of this account and
            // Region; the handler only ever passes an id read from a registration row on the failing
            // execution.
            actions: ["batch:TerminateJob"],
            resources: [batchJobArnPattern(config)],
        })
    );
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            // Stop a SageMaker training job or pipeline execution a pipeline this failure is about to
            // stamp terminal registered as its sub-process, and describe it when the stop is refused so
            // the refusal is classified by its live status. Scoped exactly as the abort path's grant is:
            // the two share the stop implementation and act on the same registration rows.
            actions: [
                "sagemaker:StopTrainingJob",
                "sagemaker:StopPipelineExecution",
                "sagemaker:DescribeTrainingJob",
                "sagemaker:DescribePipelineExecution",
            ],
            resources: [
                `arn:${Partition()}:sagemaker:${config.env.region}:${
                    config.env.account
                }:training-job/*`,
                `arn:${Partition()}:sagemaker:${config.env.region}:${
                    config.env.account
                }:pipeline/*/execution/*`,
            ],
        })
    );
    addIamNagSuppressions(fun, [
        {
            id: "AwsSolutions-IAM5",
            reason: SAGEMAKER_SUB_PROCESS_NAG_REASON,
            appliesTo: [{ regex: "/^Resource::arn:.*:sagemaker:.*$/g" }],
        },
    ]);
    // Gated the same way the abort path's grant is: with the execution type disabled no pipeline can
    // be registered as DeadlineCloud, so no failing execution can hold a job to cancel.
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
        // Resolves a DeadlineCloud pipeline's farmId/queueId, which live on the pipeline DEFINITION
        // rather than on any execution row, so a job that was never registered can still be found.
        storageResources.dynamo.pipelineStorageTableV2.grantReadData(fun);
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                // Cancel a Deadline Cloud farm job held by a pipeline this failure is about to stamp
                // terminal. The task is `createJob.waitForTaskToken`, so Step Functions holds the
                // token and NOT the job, and a terminal row is no longer a candidate for the abort
                // API — so a job left running here has no in-product remedy.
                //
                // ListJobs + GetJob are what make a QUEUED job cancellable. The job is otherwise
                // identified from a registration written by the job-status callback, and that
                // callback only runs on a status CHANGE — a job sitting queued with no worker never
                // produces one. Discovery walks the pipeline's queue and matches the reserved
                // VamsPipelineExecutionId job parameter instead, so it needs no event to have
                // occurred. Same three actions as the abort path, which shares the implementation.
                actions: ["deadline:UpdateJob", "deadline:ListJobs", "deadline:GetJob"],
                // Farm and queue ids come from the pipeline record, not from configuration, so they
                // are not known at deploy time. Scoped to the account/Region's Deadline resources.
                resources: [
                    `arn:${Partition()}:deadline:${config.env.region}:${config.env.account}:farm/*`,
                ],
            })
        );
        addIamNagSuppressions(fun, [
            {
                id: "AwsSolutions-IAM5",
                reason:
                    "Deadline Cloud farm, queue and job ids are recorded on VAMS pipeline records rather than " +
                    "known at deploy time, so deadline:UpdateJob/ListJobs/GetJob are scoped to this account " +
                    "and Region's farm hierarchy. The handler only ever passes a farm/queue read from the " +
                    "failing execution's own pipeline definition, and a job id either read from a registration " +
                    "row on that execution or matched to it by the reserved VamsPipelineExecutionId parameter.",
                appliesTo: [{ regex: "/^Resource::arn:.*:deadline:.*$/g" }],
            },
        ]);
    }
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    // Scoped IAM5 suppression for this function's wildcard log-group read resource
    // (IAMArn("*"+config.name+"*").loggroup), so it does not depend on a stack-wide blanket.
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

export function buildRegisterPipelineExecutionFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "registerPipelineExecution";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        // SFN-adjacent execution handler (EventBridge-invoked) under handlers/workflows/sfn/.
        handler: `handlers.workflows.sfn.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        // DynamoDB table names resolve from SSM (VAMS_RESOURCE_PARAM_PREFIX), set by
        // globalLambdaEnvironmentsAndPermissions below; no per-table env vars are needed.
        environment: {},
    });
    storageResources.dynamo.pipelineExecutionsStorageTable.grantReadWriteData(fun);

    // Standing EventBridge rule: route this deployment's pipeline.execution.register events to
    // the registration lambda. One rule matches every execution/pipeline by the source prefix;
    // the lambda routes to the exact pipeline row by detail.pipelineExecutionId.
    const registerRule = new events.Rule(scope, "PipelineExecutionRegisterRule", {
        eventBus: storageResources.eventBridge.orchestrationBus,
        eventPattern: {
            source: events.Match.prefix(storageResources.eventBridge.eventSourcePrefix),
            detailType: ["pipeline.execution.register"],
        },
    });

    // The registration event is what makes an execution abortable: `execution abort` can only stop the
    // sub-state-machines and Batch jobs that were registered against the pipeline execution row. With
    // no dead-letter queue, EventBridge discards a persistently failing delivery after its own retries
    // and nothing records that it happened — leaving orphaned pipeline state machines and GPU Batch
    // jobs that keep incurring cost after the user aborted the workflow. Same reasoning, and the same
    // treatment, as the Deadline Cloud job-status rules.
    const registerDlq = new sqs.Queue(scope, "PipelineExecutionRegisterDLQ", {
        encryption: storageResources.encryption.kmsKey
            ? sqs.QueueEncryption.KMS
            : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: storageResources.encryption.kmsKey,
        enforceSSL: true,
    });
    NagSuppressions.addResourceSuppressions(registerDlq, [
        {
            id: "AwsSolutions-SQS3",
            reason:
                "This queue is itself the dead-letter target for the pipeline-execution registration " +
                "EventBridge rule, so it does not take a further dead-letter queue. Its messages are the " +
                "undeliverable registration events an operator redrives; until they are, the affected " +
                "executions cannot be aborted.",
        },
    ]);

    registerRule.addTarget(
        new eventsTargets.LambdaFunction(fun, {
            deadLetterQueue: registerDlq,
            retryAttempts: 3,
        })
    );

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    return fun;
}

/**
 * File-upload workflow trigger dispatcher. An asset file upload publishes an `asset.file.uploaded`
 * event to the orchestration bus; a standing rule (deployment event-source prefix + that detail-type)
 * targets a durable SQS buffer this lambda consumes. Per uploaded file it enumerates the fileUpload
 * trigger rows (WorkflowTriggersTable TriggersByBaseTypeGSI), matches inputFileFilters + database
 * scope, and invokes executeWorkflowV2 (as SYSTEM_USER) per firing trigger. Its own SQS buffer + DLQ
 * isolate the fan-out from the invoking upload request.
 */
export function buildWorkflowTriggerDispatchFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    executeWorkflowV2Function: lambda.Function,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const kmsEncryptionKey = storageResources.encryption.kmsKey;
    // Durable buffer: a single upload action can fan out to many files; SQS gives batching + retry.
    const dispatchDlq = new sqs.Queue(scope, "WorkflowTriggerDispatchDLQ", {
        encryption: kmsEncryptionKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsEncryptionKey,
        enforceSSL: true,
    });
    const dispatchQueue = new sqs.Queue(scope, "WorkflowTriggerDispatchQueue", {
        visibilityTimeout: Duration.seconds(960), // > the 900s function timeout
        encryption: kmsEncryptionKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsEncryptionKey,
        enforceSSL: true,
        deadLetterQueue: { queue: dispatchDlq, maxReceiveCount: 3 },
    });

    // Backlog alarms. They send no notification themselves (no SNS topic is created); they show in the
    // CloudWatch console and compose into the operator's own alarm actions. A quiet queue reports no data,
    // which counts as healthy.
    // Oldest message: a launch waits in this queue for at most a few seconds when the dispatcher keeps up.
    // The lambda's own timeout is 15 minutes, so an oldest message past 15 minutes for two checks in a row
    // means launches are behind, not slow.
    new cloudwatch.Alarm(scope, "WorkflowTriggerDispatchQueueAgeAlarm", {
        alarmName: `${config.env.coreStackName}-workflowTriggerDispatchQueueAge`,
        alarmDescription:
            "File-upload workflow launches are falling behind: the oldest message in the trigger dispatch " +
            "queue is older than 15 minutes. See the file-upload trigger capacity page in the VAMS documentation.",
        metric: dispatchQueue.metricApproximateAgeOfOldestMessage({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 900,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 2,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });
    // Dead-letter queue: a batch the dispatcher could not process after three receives.
    new cloudwatch.Alarm(scope, "WorkflowTriggerDispatchDlqAlarm", {
        alarmName: `${config.env.coreStackName}-workflowTriggerDispatchDlq`,
        alarmDescription:
            "File-upload workflow triggers were dropped: messages are in the trigger dispatch dead-letter " +
            "queue. Read the dispatcher's logs, fix the cause, then redrive the messages.",
        metric: dispatchDlq.metricApproximateNumberOfMessagesVisible({
            period: Duration.minutes(5),
            statistic: cloudwatch.Stats.MAXIMUM,
        }),
        threshold: 0,
        comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
        evaluationPeriods: 1,
        treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
    });

    const name = "workflowTriggerDispatch";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        // EventBridge/SQS-invoked execution handler under handlers/workflows/sfn/.
        handler: `handlers.workflows.sfn.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            EXECUTE_WORKFLOW_V2_LAMBDA_FUNCTION_NAME: executeWorkflowV2Function.functionName,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
            // A launch over its workflow's `systemConfig.launchRate` is sent back to the queue with a
            // delay, and to the dead-letter queue after its last deferral.
            WORKFLOW_TRIGGER_DISPATCH_QUEUE_URL: dispatchQueue.queueUrl,
            WORKFLOW_TRIGGER_DISPATCH_DLQ_URL: dispatchDlq.queueUrl,
        },
    });
    storageResources.dynamo.workflowTriggersStorageTable.grantReadData(fun);
    storageResources.dynamo.assetStorageTable.grantReadData(fun);
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    // Read the candidate workflow's systemConfig.allowWorkflowTriggerChaining, which decides whether
    // a file written by ANOTHER workflow may fire this workflow's trigger. Read from the workflow
    // record rather than mirrored onto the trigger row, so it cannot go stale; only consulted for a
    // workflow-written file, so an ordinary upload performs no extra reads.
    storageResources.dynamo.workflowStorageTableV2.grantReadData(fun);
    executeWorkflowV2Function.grantInvoke(fun);
    // Reads uploaded-object metadata to resolve the asset (head_object across asset buckets).
    grantReadPermissionsToAllAssetBuckets(fun);

    // Standing rule: route this deployment's asset.file.uploaded events to the dispatch buffer.
    const uploadRule = new events.Rule(scope, "WorkflowFileUploadTriggerRule", {
        eventBus: storageResources.eventBridge.orchestrationBus,
        eventPattern: {
            source: events.Match.prefix(storageResources.eventBridge.eventSourcePrefix),
            detailType: ["asset.file.uploaded"],
        },
    });
    uploadRule.addTarget(new RuleScopedSqsTarget(dispatchQueue));

    // Upload session trigger (#2933). With upload sessions on, a second standing rule routes the session's
    // completion event (the detail type the session finaliser publishes, under this deployment's source
    // prefix) to the same buffer, so the uploadSession trigger launches through the path the fileUpload trigger
    // takes: the launch rate, the execute handler and its run cap and fair queue. With upload sessions off the
    // event cannot exist, so no rule, no grant and no table read are added.
    const uploadSessions = storageResources.uploadSessions;
    if (uploadSessions) {
        const sessionRule = new events.Rule(scope, "WorkflowUploadSessionTriggerRule", {
            eventBus: storageResources.eventBridge.orchestrationBus,
            eventPattern: {
                source: events.Match.prefix(
                    `${storageResources.eventBridge.eventSourcePrefix}${UPLOAD_SESSION_EVENT_SOURCE_PREFIX_SEGMENT}`
                ),
                detailType: [UPLOAD_SESSION_COMPLETED_DETAIL_TYPE],
            },
        });
        sessionRule.addTarget(new RuleScopedSqsTarget(dispatchQueue));
        // The dispatcher claims a launch on the session head (UpdateItem on the asset uploads table, the
        // table that holds the head) and reads the session's files (Query on the files table). Exact table
        // ARNs and exact actions: it reads no head and writes no file item. The tables are encrypted with the
        // deployment key when one is configured; the key access of the role comes from
        // kmsKeyLambdaPermissionAddToResourcePolicy below.
        grantTableActions(
            fun,
            storageResources.dynamo.assetUploadsStorageTable,
            ["UpdateItem"],
            false
        );
        grantTableActions(fun, uploadSessions.filesStorageTable, ["Query"], false);
        // A launch whose execute call timed out is looked up by its execution group before a later delivery
        // launches again: Query on the executions table's group index (the index ARN, since a query on an
        // index is denied without it).
        grantTableActions(
            fun,
            storageResources.dynamo.workflowExecutionsStorageTableV2,
            ["Query"],
            true
        );
        // Files a trigger did not launch: one trigger starts at most 100 runs for one session, and the files beyond
        // that are counted in UploadSessionFilesNotLaunched (the dispatcher's embedded metric, dimension Deployment
        // = `<name>-<baseStackName>`, as the backend's metric_deployment derives it), recorded on the session and
        // shown on its view. Any such file in 5 minutes is worth a look: the workflow likely needs `multi` input.
        new cloudwatch.Alarm(scope, "WorkflowUploadSessionFilesNotLaunchedAlarm", {
            alarmName: `${config.env.coreStackName}-workflowUploadSessionFilesNotLaunched`,
            alarmDescription:
                "An upload session trigger did not launch some files: one trigger starts at most 100 runs for one " +
                "session. The session view lists the workflow. Give the workflow multi-file input or narrow the trigger.",
            metric: new cloudwatch.Metric({
                namespace: UPLOAD_SESSION_DISPATCH_METRIC_NAMESPACE,
                metricName: UPLOAD_SESSION_FILES_NOT_LAUNCHED_METRIC,
                dimensionsMap: {
                    Deployment: config.resourceNamesSSMParamPrefix
                        .replace(/^\/+/, "")
                        .split("/")[0],
                },
                period: Duration.minutes(5),
                statistic: cloudwatch.Stats.SUM,
            }),
            threshold: 0,
            comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluationPeriods: 1,
            treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });
    }

    // Launch rate limits: the per-minute counters are rows of the concurrency lock table (a TTL'd key-value
    // table with conditional writes), raised with UpdateItem on the table itself. Nothing else is granted
    // on it: the dispatcher takes no lock and reads no holder index. The statement sits in the function's
    // own ExecutionLockPolicy like every lock handler's. A deferred launch is sent back to the queue it
    // came from and, past its last deferral, to the dead-letter queue.
    attachExecutionLockPolicy(fun, [
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["dynamodb:UpdateItem"],
            resources: [storageResources.dynamo.workflowExecutionLocksStorageTable.tableArn],
        }),
    ]);
    dispatchQueue.grantSendMessages(fun);
    dispatchDlq.grantSendMessages(fun);

    // Setup event source mapping for the dispatch buffer with GovCloud support
    dispatchQueue.grantConsumeMessages(fun);
    if (config.app.govCloud.enabled) {
        const esmDispatch = new lambda.EventSourceMapping(
            scope,
            "WorkflowTriggerDispatchSqsEventSource",
            {
                eventSourceArn: dispatchQueue.queueArn,
                target: fun,
                batchSize: 10,
                maxBatchingWindow: Duration.seconds(3),
                // A message whose bucket registration could not be read is reported for redrive.
                reportBatchItemFailures: true,
            }
        );
        const cfnEsmDispatch = esmDispatch.node.defaultChild as lambda.CfnEventSourceMapping;
        cfnEsmDispatch.addPropertyDeletionOverride("Tags");
    } else {
        fun.addEventSource(
            new eventsources.SqsEventSource(dispatchQueue, {
                batchSize: 10,
                maxBatchingWindow: Duration.seconds(3),
                // A message whose bucket registration could not be read is reported for redrive.
                reportBatchItemFailures: true,
            })
        );
    }

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

export function buildDeadlineCloudJobCallbackFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "deadlineCloudJobCallback";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        // SFN-adjacent execution handler (EventBridge-invoked) under handlers/workflows/sfn/.
        handler: `handlers.workflows.sfn.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            // Orchestration bus + event source prefix for registering the Deadline job as
            // the pipeline execution's sub-process (same registration contract pipelines use).
            ORCHESTRATION_BUS_ARN: storageResources.eventBridge.orchestrationBus.eventBusArn,
            ORCHESTRATION_EVENT_SOURCE_PREFIX: storageResources.eventBridge.eventSourcePrefix,
        },
    });

    // Deadline Cloud publishes job status events to the account DEFAULT bus only. Two rules
    // route job status to the callback: every combined task-run status change, and lifecycle
    // failure states (a job that fails at CREATE/UPLOAD never reaches a task-run status, so
    // its task token would otherwise only resolve by timing out). The lambda additionally
    // ignores jobs without the reserved VamsTaskToken job parameter.
    //
    // The status rule deliberately does NOT filter to terminal statuses. The callback does two
    // jobs, and they need the events at different times: it resolves the task token only on a
    // TERMINAL status, but it REGISTERS the Deadline job as the pipeline execution's sub-process on
    // EVERY status it is handed. Registration is what makes the job abortable — `execution abort`
    // cancels registered Deadline jobs via UpdateJob, and it can only cancel what has been
    // registered. Filtering the rule to terminal statuses meant a job was registered exactly when
    // there was nothing left to cancel: aborting an in-flight execution stopped the state machine
    // and left the farm job running with a task token nobody would ever resolve. The lambda side of
    // this was already correct (backend test
    // `test_non_terminal_status_registers_the_job_and_leaves_the_token_open`, S2-BACKEND-045); the
    // filter here is what kept it unreachable in practice.
    // The handler re-raises GetJob/SendTask* failures so EventBridge retries delivery. Without a
    // dead-letter queue a persistently failing terminal event is discarded after those retries and
    // the workflow's task token is left to time out with no operator-visible signal.
    const kmsEncryptionKey = storageResources.encryption.kmsKey;
    const deadlineCallbackDlq = new sqs.Queue(scope, "DeadlineCloudJobCallbackDLQ", {
        encryption: kmsEncryptionKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: kmsEncryptionKey,
        enforceSSL: true,
    });
    NagSuppressions.addResourceSuppressions(deadlineCallbackDlq, [
        {
            id: "AwsSolutions-SQS3",
            reason:
                "This queue is itself the dead-letter target for the Deadline Cloud job-status EventBridge rules, " +
                "so it does not take a further dead-letter queue. Its messages are the undeliverable terminal " +
                "job events an operator redrives after fixing the underlying Deadline Cloud access failure.",
        },
    ]);

    const deadlineJobStatusRule = new events.Rule(scope, "DeadlineCloudJobStatusRule", {
        eventPattern: {
            source: ["aws.deadline"],
            detailType: ["Job Run Status Change"],
        },
    });
    deadlineJobStatusRule.addTarget(
        new eventsTargets.LambdaFunction(fun, {
            deadLetterQueue: deadlineCallbackDlq,
            retryAttempts: 3,
        })
    );

    const deadlineJobLifecycleRule = new events.Rule(scope, "DeadlineCloudJobLifecycleRule", {
        eventPattern: {
            source: ["aws.deadline"],
            detailType: ["Job Lifecycle Status Change"],
            detail: {
                lifecycleStatus: ["CREATE_FAILED", "UPLOAD_FAILED"],
            },
        },
    });
    deadlineJobLifecycleRule.addTarget(
        new eventsTargets.LambdaFunction(fun, {
            deadLetterQueue: deadlineCallbackDlq,
            retryAttempts: 3,
        })
    );

    const deadlineArnBase = `arn:${Partition()}:deadline:${config.env.region}:${
        config.env.account
    }`;
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["deadline:GetJob"],
            resources: [
                `${deadlineArnBase}:farm/*/queue/*`,
                `${deadlineArnBase}:farm/*/queue/*/job/*`,
            ],
        })
    );
    // Task tokens are opaque (not resource-scoped), so SendTask* uses the same
    // account/region-wide states resource the pipeline callback lambdas use.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["states:SendTaskSuccess", "states:SendTaskFailure"],
            resources: [`arn:${Partition()}:states:${config.env.region}:${config.env.account}:*`],
        })
    );
    storageResources.eventBridge.orchestrationBus.grantPutEventsTo(fun);

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    addIamNagSuppressions(fun, [
        {
            id: "AwsSolutions-IAM5",
            reason:
                "Deadline Cloud job submission targets operator-owned farms/queues whose IDs are stored in " +
                "pipeline records rather than known at deploy time, so deadline:GetJob is scoped to this " +
                "account/region's farms, queues and jobs by wildcard. Step Functions task tokens are opaque " +
                "values that carry no resource ARN, so states:SendTaskSuccess/SendTaskFailure cannot be " +
                "scoped below the account/region — the same scope the pipeline callback lambdas use.",
            appliesTo: [
                {
                    regex: "/^Resource::arn:.*:deadline:.*$/g",
                },
                {
                    regex: "/^Resource::arn:.*:states:.*$/g",
                },
            ],
        },
    ]);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

export function buildWorkflowRole(
    scope: Construct,
    processWorkflowExecutionOutputFunction: lambda.Function,
    config: Config.Config,
    kmsKey?: kms.IKey
): iam.Role {
    const createWorkflowPolicy = new iam.PolicyDocument({
        statements: [
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: [
                    "logs:CreateLogDelivery",
                    "logs:GetLogDelivery",
                    "logs:UpdateLogDelivery",
                    "logs:DeleteLogDelivery",
                    "logs:ListLogDeliveries",
                    "logs:PutResourcePolicy",
                    "logs:DescribeResourcePolicies",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:CreateLogGroup",
                    "logs:DescribeLogStreams",
                    "logs:DescribeLogGroups",
                ],
                //"*"" Resource policy required as per AWS documentation as CloudWatch API doesn't support resource types
                //https://docs.aws.amazon.com/step-functions/latest/dg/cw-logs.html
                resources: ["*"],
            }),
        ],
    });

    //https://docs.aws.amazon.com/step-functions/latest/dg/stepfunctions-iam.html
    const runWorkflowPolicy = new iam.PolicyDocument({
        statements: [
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: [
                    "cloudwatch:PutMetricData",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:CreateLogGroup",
                    "logs:DescribeLogStreams",
                    "logs:DescribeLogGroups",
                ],
                //"*"" Resource policy required as per AWS documentation as CloudWatch API doesn't support resource types
                //https://docs.aws.amazon.com/step-functions/latest/dg/cw-logs.html
                resources: ["*"],
            }),
            // Add permissions for all asset buckets from the global array
            ...s3AssetBuckets.getS3AssetBucketRecords().map((record) => {
                const prefix = record.prefix || "/";
                // Build the object-level resource as {bucketArn}/{prefix}*. Strip any
                // leading slash from the prefix so the '/' separator after the bucket
                // ARN is always present (root prefix yields {bucketArn}/*).
                const normalizedPrefix = prefix.endsWith("/") ? prefix : prefix + "/";
                const objectPrefix = normalizedPrefix.replace(/^\/+/, "");

                return new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: ["s3:ListBucket", "s3:PutObject", "s3:GetObject"],
                    resources: [
                        record.bucket.bucketArn,
                        `${record.bucket.bucketArn}/${objectPrefix}*`,
                    ],
                });
            }),
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["lambda:InvokeFunction"],
                resources: [processWorkflowExecutionOutputFunction.functionArn],
            }),
            // For lambda pipelines created through lambda functions
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["lambda:InvokeFunction"],
                resources: [
                    IAMArn("*" + config.name + "*").lambda,
                    IAMArn(BACKEND_GENERATED_NAME_PATTERN).lambda,
                ],
            }),
            // SQS SendMessage permission for SQS pipeline types
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["sqs:SendMessage"],
                resources: [IAMArn("*" + config.name + "*").sqs],
            }),
            // EventBridge PutEvents permission for EventBridge pipeline types
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["events:PutEvents"],
                resources: [IAMArn("*" + config.name + "*").eventBus, IAMArn("default").eventBus],
            }),

            // AWS X-Ray publishes no resource-level permissions for these actions, so the resource is
            // "*" of necessity.
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: [
                    "xray:PutTraceSegments",
                    "xray:PutTelemetryRecords",
                    "xray:GetSamplingRules",
                    "xray:GetSamplingTargets",
                ],
                resources: ["*"],
            }),
        ],
    });

    // Deadline Cloud CreateJob permission for DeadlineCloud pipeline types. Job submission
    // targets operator-owned farms/queues whose IDs live in pipeline records, so the resource
    // covers any farm/queue (and job under it) in this account/region rather than named ARNs.
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
        const deadlineArnBase = `arn:${Partition()}:deadline:${config.env.region}:${
            config.env.account
        }`;
        runWorkflowPolicy.addStatements(
            new iam.PolicyStatement({
                effect: iam.Effect.ALLOW,
                actions: ["deadline:CreateJob"],
                resources: [
                    `${deadlineArnBase}:farm/*/queue/*`,
                    `${deadlineArnBase}:farm/*/queue/*/job/*`,
                ],
            })
        );
    }

    // Exact cross-account targets declared on app.pipelines.externalPipelineBridges[].invokeTargets:
    // one statement per service, each listing the operator's ARNs verbatim. getConfig() has already
    // rejected any wildcard, so nothing here widens the same-account name patterns above.
    const bridgeInvokeTargets = (config.app.pipelines.externalPipelineBridges ?? []).flatMap(
        (bridge) => bridge.invokeTargets ?? []
    );
    const bridgeTargetsFor = (service: string): string[] =>
        bridgeInvokeTargets.filter((arn) => arn.split(":")[2] === service);
    const bridgeTargetGrants: [string, string[]][] = [
        ["lambda:InvokeFunction", bridgeTargetsFor("lambda")],
        ["sqs:SendMessage", bridgeTargetsFor("sqs")],
        ["events:PutEvents", bridgeTargetsFor("events")],
    ];
    for (const [action, resources] of bridgeTargetGrants) {
        if (resources.length > 0) {
            runWorkflowPolicy.addStatements(
                new iam.PolicyStatement({
                    effect: iam.Effect.ALLOW,
                    actions: [action],
                    resources,
                })
            );
        }
    }

    //Add KMS key use if provided
    if (kmsKey) {
        runWorkflowPolicy.addStatements(kmsKeyPolicyStatementGenerator(kmsKey));
    }

    const role = new iam.Role(scope, "VAMSWorkflowIAMRole", {
        assumedBy: Service("STATES").Principal,
        description: "VAMS Workflow IAM Role.",
        inlinePolicies: {
            createWorkflowPolicy: createWorkflowPolicy,
            runWorkflowPolicy: runWorkflowPolicy,
        },
    });

    // Grant access to any external asset bucket customer managed KMS keys so the
    // workflow role can read/write objects in cross-account encrypted buckets
    // (no-op when no external keys are configured)
    grantExternalAssetBucketKmsKeys(role);

    // The state machines read the asset's files and write the run area in the default bucket: read only on
    // a bucket registered at run time.
    tagRuntimeBucketAccess(role, "read", config);

    return role;
}

/**
 * Global pipeline + workflow import custom-resource lambda. Registers a built-in (or externally
 * self-registered) pipeline + workflow into the pipeline/workflow tables from a vamsSchema bundle. It
 * upserts via SYSTEM_USER cross-calls to the four service functions, so it needs their names as env +
 * invoke permission on them, plus read on the artefacts bucket where the schema files are uploaded.
 * Also invocable directly (external self-registration) — no API route.
 */
export function buildImportGlobalPipelineWorkflowFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    pipelineServiceV2Function: lambda.Function,
    pipelineTemplateServiceFunction: lambda.Function,
    workflowServiceV2Function: lambda.Function,
    workflowTriggerServiceFunction: lambda.Function,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "importGlobalPipelineWorkflow";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.workflows.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            PIPELINE_SERVICE_V2_FUNCTION_NAME: pipelineServiceV2Function.functionName,
            PIPELINE_TEMPLATE_SERVICE_FUNCTION_NAME: pipelineTemplateServiceFunction.functionName,
            WORKFLOW_SERVICE_V2_FUNCTION_NAME: workflowServiceV2Function.functionName,
            WORKFLOW_TRIGGER_SERVICE_FUNCTION_NAME: workflowTriggerServiceFunction.functionName,
        },
    });

    pipelineServiceV2Function.grantInvoke(fun);
    pipelineTemplateServiceFunction.grantInvoke(fun);
    workflowServiceV2Function.grantInvoke(fun);
    workflowTriggerServiceFunction.grantInvoke(fun);
    storageResources.s3.artefactsBucket.grantRead(fun);

    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);

    return fun;
}

/**
 * Let `caller` invoke the workflow service's internal redeploy actions: the pipeline service schedules
 * a refresh of every workflow referencing a pipeline whose definition-relevant settings changed, and the
 * execute handler redeploys a stale workflow before launching it. The grant is `lambda:InvokeFunction`
 * on the workflow service's function ARN only; the caller gets no Step Functions or iam:PassRole
 * permission, since the workflow service performs the deploy with its own role.
 */
export function grantWorkflowServiceInternalInvoke(
    caller: lambda.Function,
    workflowServiceFunction: lambda.Function
): void {
    caller.addEnvironment(
        "WORKFLOW_SERVICE_V2_FUNCTION_NAME",
        workflowServiceFunction.functionName
    );
    caller.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [workflowServiceFunction.functionArn],
        })
    );
}

/**
 * Workflow V2 service (CRUD + enable/disable/archive + save-validation). Reads/writes the V2
 * workflow + triggers tables (triggers listed on the details view) and reads the V2 pipeline table
 * (referenced-pipeline authorization + save-consistency checks + GLOBAL/scope string checks).
 *
 * Create/update generate the workflow ASL from the referenced pipelines and (re)deploy the Step
 * Functions state machine (common.workflows.workflowAsl.deploy_state_machine), so it receives the
 * dedicated SFN execution role (buildWorkflowRole, built by the caller so its ARN can also be published
 * to SSM) and the execution-overhaul lambda names + log group + partition as env, plus
 * states:Create/Describe/UpdateStateMachine + iam:PassRole. Every deploy publishes a state machine
 * version (and deletes versions past the retained count), which a launch starts on.
 */
export function buildWorkflowServiceV2Function(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    workflowRole: iam.Role,
    processWorkflowExecutionOutputFunction: lambda.Function,
    interimPipelineTrackingFunction: lambda.Function,
    handleExecutionErrorFunction: lambda.Function,
    workflowsLogGroup: logs.LogGroup,
    stackName: string,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "workflowService";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.workflows.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {
            PROCESS_WORKFLOW_OUTPUT_LAMBDA_FUNCTION_NAME:
                processWorkflowExecutionOutputFunction.functionName,
            INTERIM_PIPELINE_TRACKING_LAMBDA_FUNCTION_NAME:
                interimPipelineTrackingFunction.functionName,
            HANDLE_EXECUTION_ERROR_LAMBDA_FUNCTION_NAME: handleExecutionErrorFunction.functionName,
            VAMS_STACK_NAME: stackName,
            LAMBDA_ROLE_ARN: workflowRole.roleArn,
            LOG_GROUP_ARN: workflowsLogGroup.logGroupArn,
            AWS_PARTITION: config.env.partition,
        },
    });
    storageResources.dynamo.workflowStorageTableV2.grantReadWriteData(fun);
    storageResources.dynamo.workflowTriggersStorageTable.grantReadData(fun);
    // Archiving a workflow deletes its trigger rows (workflowService._delete_workflow_triggers): a
    // DeleteItem per row and nothing else. Trigger rows are written by the trigger service only.
    storageResources.dynamo.workflowTriggersStorageTable.grant(fun, "dynamodb:DeleteItem");
    storageResources.dynamo.pipelineStorageTableV2.grantReadData(fun);
    // A save checks each step's defaultTemplateId against the pipeline's templates (one GetItem each).
    storageResources.dynamo.pipelineTemplatesStorageTable.grantReadData(fun);
    storageResources.dynamo.workflowExecutionsStorageTableV2.grantReadData(fun);
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: [
                "states:CreateStateMachine",
                // A new state machine is tagged VAMS:createdBy and VAMS:stack, best effort, so it can
                // be found after the stack is deleted
                "states:TagResource",
                "states:DescribeStateMachine",
                "states:UpdateStateMachine",
                "states:PublishStateMachineVersion",
                "states:ListStateMachineVersions",
                "states:DeleteStateMachineVersion",
            ],
            resources: [
                IAMArn("*" + config.name + "*").statemachine,
                IAMArn(BACKEND_GENERATED_NAME_PATTERN).statemachine,
            ],
        })
    );
    // Create/UpdateStateMachine pass LAMBDA_ROLE_ARN (the workflow role) and nothing else, so the grant
    // names that one role and only for Step Functions.
    fun.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["iam:PassRole"],
            resources: [workflowRole.roleArn],
            conditions: {
                StringEquals: { "iam:PassedToService": Service("STATES").PrincipalString },
            },
        })
    );
    recordPassedRole(fun.role, workflowRole);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    grantPagingTokenSecretRead(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

/**
 * Workflow trigger service (fileUpload trigger CRUD). Reads the workflow table (parent-object
 * Casbin) and reads/writes the triggers table.
 */
export function buildWorkflowTriggerServiceFunction(
    scope: Construct,
    lambdaCommonBaseLayer: LayerVersion,
    storageResources: storageResources,
    config: Config.Config,
    vpc: ec2.IVpc,
    subnets: ec2.ISubnet[]
): lambda.Function {
    const name = "workflowTriggerService";
    const fun = new lambda.Function(scope, name, {
        code: lambda.Code.fromAsset(path.join(__dirname, `../../../backend/backend`)),
        handler: `handlers.workflows.${name}.lambda_handler`,
        runtime: LAMBDA_PYTHON_RUNTIME,
        layers: [lambdaCommonBaseLayer],
        timeout: Duration.minutes(15),
        memorySize: Config.LAMBDA_MEMORY_SIZE,
        vpc:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? vpc
                : undefined,
        vpcSubnets:
            config.app.useGlobalVpc.enabled && config.app.useGlobalVpc.useForAllLambdas
                ? { subnets: subnets }
                : undefined,
        environment: {},
    });
    // The uploadSession trigger can be saved only on a deployment with upload sessions: the save is refused
    // otherwise, because the completion event it fires on cannot exist.
    if (storageResources.uploadSessions) {
        fun.addEnvironment("UPLOAD_SESSIONS_ENABLED", "true");
    }
    storageResources.dynamo.workflowStorageTableV2.grantReadData(fun);
    storageResources.dynamo.workflowTriggersStorageTable.grantReadWriteData(fun);
    storageResources.dynamo.pipelineTemplateTagSchemaStorageTable.grantReadData(fun);
    storageResources.dynamo.s3AssetBucketsStorageTable.grantReadData(fun);
    storageResources.dynamo.pipelineStorageTableV2.grantReadData(fun);
    storageResources.dynamo.pipelineTemplatesStorageTable.grantReadData(fun);
    // A large tag schema is offloaded to the default asset bucket; the headless-template check
    // rehydrates it, so grant read on the asset buckets (best-effort — skipped if unreadable).
    grantReadPermissionsToAllAssetBuckets(fun);
    kmsKeyLambdaPermissionAddToResourcePolicy(fun, storageResources.encryption.kmsKey);
    setupSecurityAndLoggingEnvironmentAndPermissions(fun, storageResources);
    // The trigger list returns NextToken.
    grantPagingTokenSecretRead(fun, storageResources);
    globalLambdaEnvironmentsAndPermissions(fun, config);
    suppressCdkNagLambda(fun);
    suppressCdkNagErrorsByGrantReadWrite(fun);
    return fun;
}

// ============================================================================================
// Workflow execution lifecycle wiring (no Lambda functions of its own)
//
// buildWorkflowStatusChangeRule attaches to the execution service function built above rather than
// creating a new one: the EventBridge rule that pushes workflow execution ends to it.
// ============================================================================================

// ---------------------------------------------------------------------------------------------
// Workflow execution status change rule
// ---------------------------------------------------------------------------------------------

/**
 * Prefix of the workflow state machine names the backend generates
 * (backend/backend/common/workflows/workflowAsl.py `_generate_state_machine_name`). It does not embed
 * the deployment name, so the rule below matches every VAMS deployment's workflow state machines in
 * this account and Region; the handler acts only on an execution with a main row in its own table
 * whose recorded execution ARN is the event's.
 */
export const WORKFLOW_STATE_MACHINE_NAME_PREFIX = "vams-";

/** The terminal statuses Step Functions reports for a Standard workflow execution. */
export const WORKFLOW_STATUS_EVENT_STATUSES = ["SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED"];

/** Construct ids, for the tests and the resource list in documentation. */
export const WORKFLOW_STATUS_CHANGE_RULE_ID = "WorkflowExecutionStatusChangeRule";
export const WORKFLOW_STATUS_CHANGE_DLQ_ID = "WorkflowExecutionStatusChangeDLQ";
export const WORKFLOW_STATUS_CHANGE_PERMISSION_ID = "WorkflowExecutionStatusChangeInvokePermission";

/**
 * Pushes the end of every workflow execution to the execution service, so a run that reached a
 * terminal state outside VAMS (stopped from the console or the Step Functions API, timed out or
 * failed at the state machine level) is reconciled without anyone opening the run: its execution
 * row's status, its pipeline rows and its concurrency locks. A feature that launched the run reads
 * that row by the workflowExecutionId it stored; this rule names no pipeline and calls no feature.
 *
 * A rule on the default event bus matches Step Functions "Execution Status Change" events for the
 * terminal statuses, on state machines whose ARN starts with this account and Region's workflow
 * state machine prefix (no account-wide match), and invokes the execution service function, which
 * already holds every permission the read-path reconcile uses. The rule adds no role and no IAM
 * statement: a resource policy on the function scoped to this rule's ARN lets it invoke, and the
 * rule is created only after that policy and the dead-letter queue's policy exist.
 *
 * Two retry layers apply. The target's retry policy (3 attempts within 2 hours) covers delivery to
 * Lambda, and events it cannot deliver go to a dead-letter queue (encrypted with the deployment key
 * when one is configured), the same treatment as the pipeline-execution registration rule. Once
 * Lambda accepts an event, the function's asynchronous invocation defaults (2 retries with backoff,
 * 6 hours) apply: the handler raises when it cannot reach Step Functions or DynamoDB, so a throttled
 * DescribeExecution is retried rather than dropped. A retried or duplicate event finds the row
 * terminal and does nothing more.
 *
 * An event that is never processed falls back to the read paths: the list and details views
 * reconcile the run's status when it is next read.
 */
export function buildWorkflowStatusChangeRule(
    scope: Construct,
    executionServiceFunction: lambda.Function,
    storageResources: storageResources
): events.Rule {
    // The rule must not go live before it can deliver. It matches every VAMS deployment's workflow
    // state machines in the account and Region, so while it exists without the function's resource
    // policy (or the dead-letter queue's policy) it collects other deployments' events as failed
    // deliveries, some dropped and the rest in this deployment's dead-letter queue. Both policies
    // therefore name the rule by an ARN built from its fixed name rather than by a reference to the
    // rule (a reference would make the dependency below a cycle), and the rule depends on both:
    // CloudFormation creates the policies first and the rule last.
    const rule = new events.Rule(scope, WORKFLOW_STATUS_CHANGE_RULE_ID, {
        description: "Reconcile VAMS workflow executions that end outside VAMS",
        eventPattern: {
            source: ["aws.states"],
            detailType: ["Step Functions Execution Status Change"],
            detail: {
                status: WORKFLOW_STATUS_EVENT_STATUSES,
                stateMachineArn: events.Match.prefix(
                    IAMArn(WORKFLOW_STATE_MACHINE_NAME_PREFIX).statemachine
                ),
            },
        },
    });
    const cfnRule = rule.node.defaultChild as events.CfnRule;
    cfnRule.name = workflowStatusChangeRuleName(rule);
    const ruleArn = IAMArn(cfnRule.name).eventRule;

    const dlq = new sqs.Queue(scope, WORKFLOW_STATUS_CHANGE_DLQ_ID, {
        encryption: storageResources.encryption.kmsKey
            ? sqs.QueueEncryption.KMS
            : sqs.QueueEncryption.SQS_MANAGED,
        encryptionMasterKey: storageResources.encryption.kmsKey,
        enforceSSL: true,
        retentionPeriod: Duration.days(14),
    });
    NagSuppressions.addResourceSuppressions(dlq, [
        {
            id: "AwsSolutions-SQS3",
            reason:
                "This queue is itself the dead-letter target for the workflow execution status change " +
                "rule, so it takes no further dead-letter queue. Its messages are status events that " +
                "could not be delivered; the read paths still reconcile those executions when read.",
        },
    ]);

    // What the aws-events-targets LambdaFunction target adds (the function's resource policy for
    // this rule, the queue policy statement, the target), with the rule named by its built ARN.
    const permission = new lambda.CfnPermission(scope, WORKFLOW_STATUS_CHANGE_PERMISSION_ID, {
        action: "lambda:InvokeFunction",
        functionName: executionServiceFunction.functionArn,
        principal: Service("EVENTS").PrincipalString,
        sourceArn: ruleArn,
    });
    dlq.addToResourcePolicy(
        new iam.PolicyStatement({
            sid: "AllowWorkflowStatusChangeRule",
            principals: [Service("EVENTS").Principal],
            effect: iam.Effect.ALLOW,
            actions: ["sqs:SendMessage"],
            resources: [dlq.queueArn],
            conditions: { ArnEquals: { "aws:SourceArn": ruleArn } },
        })
    );
    // The queue's policy construct (created with the queue for enforceSSL, holding the statement above).
    const queuePolicy = dlq.node.findChild("Policy") as sqs.QueuePolicy;

    rule.addTarget({
        bind: (): events.RuleTargetConfig => ({
            arn: executionServiceFunction.functionArn,
            deadLetterConfig: { arn: dlq.queueArn },
            retryPolicy: {
                maximumRetryAttempts: 3,
                maximumEventAgeInSeconds: Duration.hours(2).toSeconds(),
            },
        }),
    });
    cfnRule.addDependency(permission);
    cfnRule.node.addDependency(queuePolicy);
    return rule;
}

/**
 * The status change rule's name: unique per deployment (the top-level stack name and the construct
 * path, with a hash suffix) and within EventBridge's 64-character limit. Fixed rather than generated
 * by CloudFormation so its ARN is known without a reference to the rule.
 */
export function workflowStatusChangeRuleName(rule: Construct): string {
    return Names.uniqueResourceName(rule, {
        maxLength: 64,
        separator: "-",
        allowedSpecialCharacters: "-",
    });
}
