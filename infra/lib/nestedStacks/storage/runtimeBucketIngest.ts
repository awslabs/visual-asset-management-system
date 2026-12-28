/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import { Duration } from "aws-cdk-lib";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as events from "aws-cdk-lib/aws-events";
import * as eventsTargets from "aws-cdk-lib/aws-events-targets";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as lambda from "aws-cdk-lib/aws-lambda";
import { LayerVersion } from "aws-cdk-lib/aws-lambda";
import * as sqs from "aws-cdk-lib/aws-sqs";
import * as ssm from "aws-cdk-lib/aws-ssm";
import { Construct } from "constructs";
import * as Config from "../../../config/config";
import { RESOURCE_PARAM_KEYS } from "../../../common/resourceParamKeys";
import { Service } from "../../helper/service-helper";
import { tagRuntimeBucketAccess } from "../../helper/security";
import {
    RuntimeBucketRuleKind,
    runtimeBucketRuleArn,
    runtimeBucketRuleNames,
    runtimeBucketRuleGroups,
    runtimeBucketRuleNamePatterns,
    runtimeBucketRulesEnvironment,
    runtimeBucketSentinelPattern,
} from "../../helper/runtimeBucketRules";
import { buildSqsBucketSyncFunction } from "../../lambdaBuilder/indexingFunctions";
import { buildRuntimeBucketRulesFunction } from "../../lambdaBuilder/bucketFunctions";
import type { storageResources } from "./storageBuilder-nestedStack";

/** Attributes the probe write of the shared bucket sync functions may name (backend
 * common/runtimeBucketEvents.probe_update): the table key and the validation attribute. */
export const RUNTIME_BUCKET_PROBE_ATTRIBUTES = [
    "bucketId",
    "bucketName:baseAssetsPrefix",
    "validation",
];

export interface RuntimeBucketIngestProps {
    config: Config.Config;
    lambdaCommonBaseLayer: LayerVersion;
    storageResources: storageResources;
    kmsKey?: kms.IKey;
    vpc: ec2.IVpc;
    subnets: ec2.ISubnet[];
    rejectedQueue: sqs.IQueue;
    /** Receives before a record is dead-lettered (the static bucket sync queues' value). */
    maxReceiveCount: number;
}

export interface RuntimeBucketIngest {
    createdQueue: sqs.Queue;
    /** Fixed name of the created queue: createAsset builds its send grant from it. */
    createdQueueName: string;
    deletedQueue: sqs.Queue;
    dlqs: sqs.Queue[];
    createdFunction: lambda.Function;
    deletedFunction: lambda.Function;
    rulesFunction: lambda.Function;
    /** The deployment Region's rules, in pair order (created and deleted). */
    rules: events.Rule[];
}

/** The health counts that report files which never reach VAMS, with the values their alarm sums: the
 * indexer messages a consumer could not read (backend common/indexerEvents.py, one `Consumer` per reader of
 * the bucket sync messages) and the rules reconcile's problem outcomes (handlers/buckets/runtimeBucketRules.py,
 * every `Reason` but `ruleUpdated`). Bucket sync's `RecordsDropped` has no alarm: each of its reasons is a
 * designed outcome (a registration that is pending, disabled or deleted, the other ingest path's records, a
 * validation probe, an object outside every registered prefix of a listed bucket). The values are pinned to
 * the backend by test/storage/runtimeBucketHealthAlarms.test.ts. */
export const RUNTIME_BUCKET_HEALTH_ALARMS = [
    {
        id: "UnreadableIndexerMessagesAlarm",
        name: "unreadableIndexerMessages",
        namespace: "VAMS/Indexing",
        metricName: "UnreadableIndexerMessages",
        dimension: "Consumer",
        values: [
            "osFileIndexer",
            "vectorIndexer",
            "complianceTrigger",
            "workflowTriggerDispatch",
            "garnetDataIndexFile",
            "physnaFileSync",
        ],
        description:
            "A VAMS consumer of the bucket sync messages (search indexers, compliance, workflow triggers, " +
            "add-on indexers) received a message it could not read and skipped it, so a file change did not " +
            "reach it. The function's log names the consumer and the message's shape.",
    },
    {
        id: "RuntimeBucketRulesProblemsAlarm",
        name: "runtimeBucketRulesProblems",
        namespace: "VAMS/BucketSync",
        metricName: "RuntimeBucketRules",
        dimension: "Reason",
        values: [
            "ruleMissing",
            "ruleWriteFailed",
            "overCapacity",
            "regionNotServed",
            "eventBridgeOff",
            "notificationUnreadable",
        ],
        description:
            "The VAMS rules reconcile found buckets registered at run time whose file events do not reach VAMS " +
            "(an ingest rule missing or not written, more buckets than the rules hold, a Region no rule serves, " +
            "EventBridge notifications off on a bucket, or a bucket policy that does not admit the reconcile). " +
            "The function's log names the reason; see the external bucket guide.",
    },
] as const;

/** An EventBridge rule target for a run-time queue; the queue policy is written once for every rule of
 * the queue (writeQueuePolicy), not per rule. */
class RuntimeQueueTarget implements events.IRuleTarget {
    constructor(private readonly queue: sqs.IQueue) {}

    bind(): events.RuleTargetConfig {
        return { arn: this.queue.queueArn, targetResource: this.queue };
    }
}

/**
 * The ingest of the buckets registered at run time, in the deployment Region (#1735, spec 8 and 9). Built
 * only when app.assetBuckets.runtimeRegistration.enabled is true:
 *
 * - the run-time created and deleted queues, each with its dead-letter queue and alarm, encrypted as the
 *   static bucket sync queues are (the deployment's key when useKmsCmkEncryption is on);
 * - one alarm per health count of files that never reach VAMS (RUNTIME_BUCKET_HEALTH_ALARMS);
 * - the two shared bucket sync functions on them (no bucket in their environment: they serve every active
 *   run-time registration), tagged for the run-time buckets' policies (read and write) and allowed the
 *   validation probe write on the bucket table, limited to the attributes it names;
 * - the rules reconcile function (reserved concurrency 1, hourly) that rewrites the rule patterns;
 * - the deployment Region's rule pairs on the default bus, targeting the queues. Each queue policy admits
 *   EventBridge for exactly the rules of its kind (`aws:SourceArn`) in this account. The rules depend on
 *   the queue policies, so on a new deployment no rule exists before its queue accepts it.
 *
 * The rules of the other Regions are in the cross-Region stacks (crossRegionBucketNotifications-stack.ts).
 */
export function buildRuntimeBucketIngest(
    scope: Construct,
    props: RuntimeBucketIngestProps
): RuntimeBucketIngest {
    const { config, kmsKey } = props;
    const stack = cdk.Stack.of(scope);
    const namePrefix = `${config.name}-${config.app.baseStackName}`;
    const dlqs: sqs.Queue[] = [];

    const queue = (kind: RuntimeBucketRuleKind): sqs.Queue => {
        const title = kind === "created" ? "Created" : "Deleted";
        const dlq = new sqs.Queue(scope, `runtimeBucketSync${title}DLQ`, {
            retentionPeriod: Duration.days(14),
            encryption: kmsKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
            encryptionMasterKey: kmsKey,
            enforceSSL: true,
        });
        dlqs.push(dlq);
        new cloudwatch.Alarm(scope, `runtimeBucketSync${title}DLQAlarm`, {
            alarmName: `${namePrefix}-runtimeBucketSync${title}DLQ`,
            alarmDescription:
                `S3 object-${kind} events of buckets registered at run time that the VAMS bucket-sync ` +
                "function could not process are in this dead-letter queue. Redrive it to the source " +
                "queue after fixing the cause.",
            metric: dlq.metricApproximateNumberOfMessagesVisible({
                period: Duration.minutes(5),
                statistic: cloudwatch.Stats.MAXIMUM,
            }),
            threshold: 0,
            comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluationPeriods: 1,
            treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });
        return new sqs.Queue(scope, `runtimeBucketSync${title}`, {
            queueName: `${namePrefix}-runtimeBucketSync${title}`,
            visibilityTimeout: Duration.seconds(960), // the function's timeout is 900 seconds
            encryption: kmsKey ? sqs.QueueEncryption.KMS : sqs.QueueEncryption.SQS_MANAGED,
            encryptionMasterKey: kmsKey,
            enforceSSL: true,
            deadLetterQueue: { queue: dlq, maxReceiveCount: props.maxReceiveCount },
        });
    };
    const createdQueue = queue("created");
    const deletedQueue = queue("deleted");

    // One alarm per health count, with the dead-letter alarms' settings: the sum of the count's values for
    // this deployment (the `Deployment` dimension is the first segment of the resource-name prefix, backend
    // vamsObjectTags.metric_deployment), 5-minute maximum, above 0, missing data not breaching.
    for (const health of RUNTIME_BUCKET_HEALTH_ALARMS) {
        const usingMetrics: Record<string, cloudwatch.IMetric> = {};
        health.values.forEach((value, index) => {
            usingMetrics[`m${index}`] = new cloudwatch.Metric({
                namespace: health.namespace,
                metricName: health.metricName,
                dimensionsMap: { Deployment: namePrefix, [health.dimension]: value },
                period: Duration.minutes(5),
                statistic: cloudwatch.Stats.MAXIMUM,
            });
        });
        new cloudwatch.Alarm(scope, health.id, {
            alarmName: `${namePrefix}-${health.name}`,
            alarmDescription: health.description,
            metric: new cloudwatch.MathExpression({
                expression: `SUM([${Object.keys(usingMetrics).join(", ")}])`,
                usingMetrics,
                period: Duration.minutes(5),
                label: health.metricName,
            }),
            threshold: 0,
            comparisonOperator: cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            evaluationPeriods: 1,
            treatMissingData: cloudwatch.TreatMissingData.NOT_BREACHING,
        });
    }

    // The shared bucket sync functions: no bucket name, so the handler serves any active run-time
    // registration. Their role reaches the run-time buckets through the bucket policies that admit the
    // access tags, so it carries both and holds no grant on the configured buckets.
    const sharedFunction = (kind: RuntimeBucketRuleKind, target: sqs.Queue): lambda.Function => {
        const fun = buildSqsBucketSyncFunction(
            scope,
            props.lambdaCommonBaseLayer,
            props.storageResources,
            undefined,
            undefined,
            undefined,
            kind,
            "runtime",
            config,
            props.vpc,
            props.subnets,
            kind === "created" ? props.rejectedQueue : undefined
        );
        target.grantConsumeMessages(fun);
        tagRuntimeBucketAccess(fun.role, "readWrite", config);
        // The validation probe's events are recorded on the registration row: one UpdateItem naming the
        // key and the validation attribute only (common/runtimeBucketEvents.probe_update).
        fun.addToRolePolicy(
            new iam.PolicyStatement({
                actions: ["dynamodb:UpdateItem"],
                resources: [props.storageResources.dynamo.s3AssetBucketsStorageTable.tableArn],
                conditions: {
                    "ForAllValues:StringEquals": {
                        "dynamodb:Attributes": RUNTIME_BUCKET_PROBE_ATTRIBUTES,
                    },
                    StringEqualsIfExists: { "dynamodb:ReturnValues": "NONE" },
                },
            })
        );
        const mapping = new lambda.EventSourceMapping(
            scope,
            `SQSEventSourceRuntimeBucketSync${kind === "created" ? "Created" : "Deleted"}`,
            {
                eventSourceArn: target.queueArn,
                target: fun,
                batchSize: 10,
                maxBatchingWindow: Duration.seconds(3),
                reportBatchItemFailures: true,
            }
        );
        if (config.app.govCloud.enabled) {
            (mapping.node.defaultChild as lambda.CfnEventSourceMapping).addPropertyDeletionOverride(
                "Tags"
            );
        }
        return fun;
    };
    const createdFunction = sharedFunction("created", createdQueue);
    // A folder import continues on the created queue (sqsBucketSync.import_folder): its only send grant.
    createdQueue.grantSendMessages(createdFunction);
    createdFunction.addEnvironment("BUCKET_SYNC_CREATED_QUEUE_URL", createdQueue.queueUrl);
    const deletedFunction = sharedFunction("deleted", deletedQueue);

    // The deployment Region's rules, each admitted by its queue's policy before it exists.
    const rules: events.Rule[] = [];
    for (const [kind, target] of [
        ["created", createdQueue],
        ["deleted", deletedQueue],
    ] as Array<[RuntimeBucketRuleKind, sqs.Queue]>) {
        const names = runtimeBucketRuleNames(config, kind);
        target.addToResourcePolicy(
            new iam.PolicyStatement({
                principals: [Service("EVENTS").Principal],
                actions: ["sqs:SendMessage"],
                resources: [target.queueArn],
                conditions: {
                    ArnEquals: {
                        "aws:SourceArn": names.map((name) =>
                            runtimeBucketRuleArn(stack, stack.region, name)
                        ),
                    },
                    StringEquals: { "aws:SourceAccount": stack.account },
                },
            })
        );
        names.forEach((ruleName, index) => {
            const rule = new events.Rule(
                scope,
                `RuntimeBucket${kind === "created" ? "Created" : "Deleted"}Rule${index}`,
                {
                    ruleName,
                    description:
                        `VAMS: Amazon S3 object-${kind} events of buckets registered at run time ` +
                        `(pair ${index}). The bucket list is written by the VAMS rules reconcile function.`,
                    eventPattern: runtimeBucketSentinelPattern(kind),
                    targets: [new RuntimeQueueTarget(target)],
                }
            );
            // The queue's policy (the QueuePolicy CDK keeps as the queue's "Policy" child).
            const queuePolicy = target.node.tryFindChild("Policy");
            if (!queuePolicy) {
                throw new Error(`The run-time ${kind} queue has no queue policy`);
            }
            rule.node.addDependency(queuePolicy);
            rules.push(rule);
        });
    }

    // The rules reconcile: rewrites every rule's pattern from the bucket table. Its rule grant names, per
    // Region, the pattern that matches exactly the deployment's rule names (runtimeBucketRuleNamePatterns),
    // not one ARN per rule: at maxBuckets 250 with a few other Regions the per-rule list passed IAM's
    // policy size limits.
    const ruleArns = runtimeBucketRuleGroups(config).flatMap((group) =>
        runtimeBucketRuleNamePatterns(config).map((pattern) =>
            runtimeBucketRuleArn(stack, group.region, pattern)
        )
    );
    // The function rebuilds the groups (every rule name) from the inputs the names are built from, so its
    // environment stays small whatever maxBuckets and the number of Regions are.
    const rulesFunction = buildRuntimeBucketRulesFunction(
        scope,
        props.lambdaCommonBaseLayer,
        props.storageResources,
        config,
        JSON.stringify(runtimeBucketRulesEnvironment(config)),
        ruleArns
    );
    // No access tag: the hourly run reads each active bucket's notification configuration through the
    // generated bucket policy's VamsRulesInspect statement, which names this function's role by its ARN
    // (backend common/bucketAccessPolicy.py); it reads no object.
    // Its name under the deployment's resource-name prefix, for callers that do not take it as an
    // environment variable. Created here, as the reindexer names are in the search stack, because this
    // stack builds before the resource-name stack materializes the registry.
    new ssm.StringParameter(scope, "ResourceNameParamRuntimeBucketRules", {
        parameterName: `${config.resourceNamesSSMParamPrefix}/${RESOURCE_PARAM_KEYS.lambdaFunctions.runtimeBucketRules}`,
        stringValue: rulesFunction.functionName,
    });
    new events.Rule(scope, "RuntimeBucketRulesHourly", {
        description:
            "VAMS: hourly rebuild of the run-time bucket ingest rules and check of the buckets' EventBridge setting",
        schedule: events.Schedule.rate(Duration.hours(1)),
        targets: [new eventsTargets.LambdaFunction(rulesFunction, { retryAttempts: 2 })],
    });

    return {
        createdQueue,
        createdQueueName: `${namePrefix}-runtimeBucketSyncCreated`,
        deletedQueue,
        dlqs,
        createdFunction,
        deletedFunction,
        rulesFunction,
        rules,
    };
}
