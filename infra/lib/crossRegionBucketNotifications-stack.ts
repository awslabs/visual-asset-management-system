/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as events from "aws-cdk-lib/aws-events";
import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sns from "aws-cdk-lib/aws-sns";
import { Construct } from "constructs";
import { NagSuppressions, NIST80053R5Checks } from "cdk-nag";
import * as Config from "../config/config";
import {
    kmsKeyPolicyStatementPrincipalGenerator,
    suppressCdkNagLambdaFrameworkResources,
} from "./helper/security";
import { Service } from "./helper/service-helper";
import { topicDestinationFor } from "./helper/bucketNotificationTopicDestination";
import {
    CrossRegionBucketTopics,
    crossRegionTopicKey,
    normalizeAssetBucketPrefix,
} from "./helper/s3AssetBuckets";
import {
    RuntimeBucketRuleKind,
    runtimeBucketOtherRegions,
    runtimeBucketRuleArn,
    runtimeBucketRuleNamePatterns,
    runtimeBucketRuleNames,
    runtimeBucketSentinelPattern,
} from "./helper/runtimeBucketRules";

export interface CrossRegionBucketNotificationsStackProps {
    env: cdk.Environment;
    stackName: string;
    description: string;
    synthesizer?: cdk.IStackSynthesizer;
    config: Config.Config;
    /** The Region every bucket entry in this stack lives in (the stack's own Region). */
    bucketRegion: string;
    /** The external bucket entries configured in bucketRegion (none when the stack holds only the
     * run-time ingest rules). */
    bucketEntries: Config.ConfigPublicAssetS3Buckets[];
    /** Whether bucketRegion is one of app.assetBuckets.runtimeRegistration.regions (switch on): the stack
     * then holds that Region's run-time ingest rules (buildRuntimeBucketRules). */
    runtimeBucketRules?: boolean;
}

/** An EventBridge rule target for the deployment Region's default event bus, sent through `role`. */
class DeploymentBusTarget implements events.IRuleTarget {
    constructor(private readonly busArn: string, private readonly role: iam.IRole) {}

    bind(): events.RuleTargetConfig {
        return { arn: this.busArn, role: this.role };
    }
}

/**
 * Amazon S3 event notification resources for the external asset buckets that live in one Region
 * other than the deployment Region. Amazon S3 delivers bucket notifications only to a destination
 * in the bucket's Region, so this stack is deployed into that Region and owns, per registered
 * (bucket, prefix) entry, the object-created and object-removed Amazon SNS topics and the bucket
 * notification configuration that publishes to them. The deployment-Region SQS queues subscribe to
 * these topics cross-Region from the core stack, which receives the topic ARNs through this
 * stack's outputs (crossRegionReferences).
 *
 * With customer managed KMS encryption the topics are encrypted with a key in this Region: AWS KMS
 * keys are regional, so the core stack's key cannot encrypt a topic here. A VAMS-generated key
 * yields one generated key per bucket Region with the same key policy; an imported multi-Region
 * key (key id `mrk-...`) is imported as its replica in this Region, which the operator replicates
 * beforehand; an imported single-Region key cannot be used here, so a regional key is generated
 * for the topics and a synth warning says so.
 */
export class CrossRegionBucketNotificationsStack extends cdk.Stack {
    /** Topic ARNs keyed by crossRegionTopicKey(bucketArn, prefix). */
    public readonly topics: CrossRegionBucketTopics = {};
    /** The key encrypting this Region's topics; undefined when CMK encryption is off. */
    public readonly topicsKmsKey: kms.IKey | undefined;

    constructor(scope: Construct, id: string, props: CrossRegionBucketNotificationsStackProps) {
        super(scope, id, {
            env: props.env,
            stackName: props.stackName,
            description: props.description,
            synthesizer: props.synthesizer,
            crossRegionReferences: true,
        });

        const config = props.config;
        const bucketRegion = props.bucketRegion;

        /**
         * Regional topic encryption key: only for a Region with external bucket topics. A stack that holds
         * only the run-time ingest rules has no topic, so it gets no key (a retained key would be left
         * behind for nothing).
         */
        const hasTopics = props.bucketEntries.length > 0;
        this.topicsKmsKey = hasTopics ? this.resolveTopicsKmsKey(config, bucketRegion) : undefined;

        /**
         * Buckets, topics and notifications
         */
        // Each unique bucket ARN is imported once so every prefix registered against it
        // accumulates into one Amazon S3 notification configuration (several prefix-filtered
        // topic entries), matching the storage builder's handling of same-Region buckets.
        const importedBucketsByArn = new Map<string, s3.IBucket>();
        const externalAccountIds = new Set<string>();
        let index = 0;

        for (const bucketConfig of props.bucketEntries) {
            const bucketAccountId = normalizeOptional(bucketConfig.bucketAccountId);
            const prefix = normalizeAssetBucketPrefix(bucketConfig.baseAssetsPrefix);

            let bucket = importedBucketsByArn.get(bucketConfig.bucketArn);
            if (!bucket) {
                bucket = s3.Bucket.fromBucketAttributes(
                    this,
                    `ImportedAssetBucket-${bucketConfig.bucketArn}`,
                    {
                        bucketArn: bucketConfig.bucketArn,
                        account: bucketAccountId,
                        region: bucketRegion,
                    }
                );
                importedBucketsByArn.set(bucketConfig.bucketArn, bucket);
            }
            if (bucketAccountId) {
                externalAccountIds.add(bucketAccountId);
            }

            const createdTopic = new sns.Topic(this, `S3ObjectCreatedTopic-${index}`, {
                masterKey: this.topicsKmsKey,
                enforceSSL: true,
            });
            index = index + 1;
            const removedTopic = new sns.Topic(this, `S3ObjectRemovedTopic-${index}`, {
                masterKey: this.topicsKmsKey,
                enforceSSL: true,
            });
            index = index + 1;

            // Amazon S3 ignores a "/" prefix filter, so the bucket root registers no filter.
            const filters = prefix == "/" ? [] : [{ prefix }];
            bucket.addEventNotification(
                s3.EventType.OBJECT_CREATED,
                topicDestinationFor(createdTopic, bucketAccountId),
                ...filters
            );
            bucket.addEventNotification(
                s3.EventType.OBJECT_REMOVED,
                topicDestinationFor(removedTopic, bucketAccountId),
                ...filters
            );

            // For a cross-account bucket, allow the Amazon S3 service to publish on behalf of
            // that bucket: the condition CDK derives uses this stack's account as SourceAccount,
            // which does not match the bucket owner's and would drop notifications silently.
            if (bucketAccountId) {
                for (const topic of [createdTopic, removedTopic]) {
                    topic.addToResourcePolicy(
                        new iam.PolicyStatement({
                            effect: iam.Effect.ALLOW,
                            principals: [Service("S3").Principal],
                            actions: ["SNS:Publish"],
                            resources: [topic.topicArn],
                            conditions: {
                                ArnLike: { "aws:SourceArn": bucket.bucketArn },
                                StringEquals: { "aws:SourceAccount": bucketAccountId },
                            },
                        })
                    );
                }
            }

            this.topics[
                crossRegionTopicKey(bucketConfig.bucketArn, bucketConfig.baseAssetsPrefix)
            ] = {
                createdTopicArn: createdTopic.topicArn,
                removedTopicArn: removedTopic.topicArn,
            };
        }

        // The Amazon S3 service in a cross-account bucket's account must be able to generate data
        // keys with this Region's key to publish to the encrypted topics (no-op on an imported
        // replica, whose policy is managed where the primary key lives).
        if (this.topicsKmsKey instanceof kms.Key && externalAccountIds.size > 0) {
            this.topicsKmsKey.addToResourcePolicy(
                new iam.PolicyStatement({
                    sid: "AllowExternalBucketS3Notifications",
                    effect: iam.Effect.ALLOW,
                    principals: [Service("S3").Principal],
                    actions: ["kms:GenerateDataKey*", "kms:Decrypt"],
                    resources: ["*"],
                    conditions: {
                        StringEquals: { "aws:SourceAccount": Array.from(externalAccountIds) },
                    },
                })
            );
        }

        /**
         * Outputs
         */
        if (this.topicsKmsKey) {
            new cdk.CfnOutput(this, "CrossRegionTopicsKmsKeyArnOutput", {
                value: this.topicsKmsKey.keyArn,
                description: `KMS key encrypting the VAMS asset bucket notification topics in ${bucketRegion}`,
            });
        }

        /**
         * Nag suppressions
         */
        if (hasTopics && !this.topicsKmsKey) {
            NagSuppressions.addResourceSuppressions(
                this,
                [
                    {
                        id: "AwsSolutions-SNS2",
                        reason: "Encryption not provided due to customer configuration of not wanting to use a KMS encryption key in VAMS",
                    },
                    {
                        id: "NIST.800.53.R5-SNSEncryptedKMS",
                        reason: "Encryption not provided due to customer configuration of not wanting to use a KMS encryption key in VAMS",
                    },
                ],
                true
            );
        }
        this.node.findAll().forEach((item) => {
            if (item instanceof cdk.aws_lambda.Function) {
                // The bucket-notification handler CDK generates is pinned to its own Python runtime.
                NagSuppressions.addResourceSuppressions(item, [
                    {
                        id: "AwsSolutions-L1",
                        reason: "The only function in this stack is the handler the CDK S3 bucket-notification construct generates, and CDK pins its runtime (a Python runtime that can trail the one VAMS builds on); VAMS cannot set it, and the stack holds no other function.",
                    },
                ]);
            }
            if (item instanceof iam.Policy) {
                // The CDK bucket-notification construct grants its handler s3:PutBucketNotification
                // (and GetBucketNotification for an imported bucket) through an inline policy it
                // attaches itself (BucketNotifications.addHandlerPermissions); the statements are
                // scoped to the one bucket and the construct offers no managed-policy form.
                NagSuppressions.addResourceSuppressions(item, [
                    {
                        id: "NIST.800.53.R5-IAMNoInlinePolicy",
                        reason: "Inline policy generated by the CDK bucket-notification construct for its handler, scoped to the one imported bucket's notification configuration",
                    },
                ]);
            }
        });
        suppressCdkNagLambdaFrameworkResources(this);

        // Built after the suppressions above, which describe the bucket-notification resources only and
        // must not land on the run-time ingest rules or their forwarding role.
        if (props.runtimeBucketRules) {
            this.buildRuntimeBucketRules(config);
        }

        cdk.Tags.of(this).add("vams:stackname", props.stackName);
    }

    /**
     * The run-time ingest rules of this Region (#1735; its events are forwarded to the deployment Region):
     * the rule pairs on this Region's default bus, created with the sentinel pattern (the rules reconcile
     * in the deployment Region writes the bucket names), each sending its events to the deployment Region's
     * default event bus. There the deployment Region's rules, which also list this Region's buckets, send
     * them to the run-time queues. The forwarding role trusts only the EventBridge service acting for these
     * rules of this
     * account (aws:SourceAccount, and aws:SourceArn matching exactly the deployment's rule names in this
     * Region) and may only put events on that one bus.
     */
    private buildRuntimeBucketRules(config: Config.Config): void {
        const busArn = this.formatArn({
            service: "events",
            region: config.env.region,
            resource: "event-bus",
            resourceName: "default",
            arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
        });
        const kinds: RuntimeBucketRuleKind[] = ["created", "deleted"];
        const ruleNames = kinds.flatMap((kind) =>
            runtimeBucketRuleNames(config, kind).map((name) => ({ kind, name }))
        );
        const role = new iam.Role(this, "RuntimeBucketEventsForwardRole", {
            description:
                "VAMS: forwards the Amazon S3 events of buckets registered at run time in this Region to the deployment Region's default event bus",
            // One ArnLike value that matches exactly this deployment's rule names in this Region and
            // account (runtimeBucketRuleNamePatterns), not one ARN per rule: at maxBuckets 250 the
            // per-rule list passed IAM's 2,048-character trust policy limit.
            assumedBy: new iam.PrincipalWithConditions(Service("EVENTS").Principal, {
                StringEquals: { "aws:SourceAccount": this.account },
                ArnLike: {
                    "aws:SourceArn": runtimeBucketRuleNamePatterns(config).map((pattern) =>
                        runtimeBucketRuleArn(this, this.region, pattern)
                    ),
                },
            }),
        });
        role.addToPrincipalPolicy(
            new iam.PolicyStatement({
                actions: ["events:PutEvents"],
                resources: [busArn],
            })
        );
        const target = new DeploymentBusTarget(busArn, role);
        const indexes: Record<RuntimeBucketRuleKind, number> = { created: 0, deleted: 0 };
        for (const { kind, name } of ruleNames) {
            const index = indexes[kind]++;
            new events.Rule(
                this,
                `RuntimeBucket${kind === "created" ? "Created" : "Deleted"}Rule${index}`,
                {
                    ruleName: name,
                    description:
                        `VAMS: Amazon S3 object-${kind} events of buckets registered at run time ` +
                        `(pair ${index}), sent to the deployment Region. The bucket list is written by ` +
                        "the VAMS rules reconcile function.",
                    eventPattern: runtimeBucketSentinelPattern(kind),
                    targets: [target],
                }
            );
        }
    }

    private resolveTopicsKmsKey(config: Config.Config, bucketRegion: string): kms.IKey | undefined {
        if (!config.app.useKmsCmkEncryption.enabled) {
            return undefined;
        }

        const externalCmkArn = normalizeOptional(
            config.app.useKmsCmkEncryption.optionalExternalCmkArn
        );
        if (externalCmkArn) {
            const keyArn = cdk.Arn.split(externalCmkArn, cdk.ArnFormat.SLASH_RESOURCE_NAME);
            const keyId = keyArn.resourceName || "";
            if (keyId.startsWith("mrk-")) {
                // Multi-Region key: the replica in this Region shares the key id.
                const replicaArn = cdk.Arn.format({
                    partition: keyArn.partition,
                    service: "kms",
                    region: bucketRegion,
                    account: keyArn.account,
                    resource: "key",
                    resourceName: keyId,
                    arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
                });
                return kms.Key.fromKeyArn(this, "CrossRegionTopicsKmsKey", replicaArn);
            }
            cdk.Annotations.of(this).addWarning(
                `app.useKmsCmkEncryption.optionalExternalCmkArn names a single-Region key in ` +
                    `${keyArn.region}, which cannot encrypt Amazon SNS topics in ${bucketRegion}. VAMS ` +
                    `generates a key in ${bucketRegion} for the asset bucket notification topics ` +
                    `there (the topic payload is the Amazon S3 event envelope, not object content). ` +
                    `To use your own key, replicate a multi-Region key (mrk-...) into ${bucketRegion} ` +
                    `and set optionalExternalCmkArn to it.`
            );
        }

        // RETAIN so the key outlives a stack teardown; it carries no alias, so a retained key never
        // collides with the one a redeploy creates.
        const key = new kms.Key(this, "CrossRegionTopicsKmsKey", {
            description: `VAMS Generated KMS Encryption key for asset bucket notification topics in ${bucketRegion}`,
            enableKeyRotation: true,
            removalPolicy: cdk.RemovalPolicy.RETAIN,
        });
        key.addToResourcePolicy(kmsKeyPolicyStatementPrincipalGenerator(config, key));
        return key;
    }
}

/**
 * Wires one CrossRegionBucketNotificationsStack per Region that holds an external asset bucket
 * outside the deployment Region. Returns the stacks (for the core stack's dependencies) and the
 * merged topic map (for the storage builder). Both the CDK app entry point and the synth test
 * harness build the app through this, so they agree on what is emitted.
 */
export function buildCrossRegionBucketNotificationStacks(
    scope: Construct,
    config: Config.Config,
    synthesizer?: cdk.IStackSynthesizer
): { stacks: CrossRegionBucketNotificationsStack[]; topics: CrossRegionBucketTopics } {
    const stacks: CrossRegionBucketNotificationsStack[] = [];
    const topics: CrossRegionBucketTopics = {};
    // The Regions of the cross-Region external buckets, then the run-time registration Regions that hold
    // none (switch on): one stack per Region, so a Region with both keeps its stack and gains the rules.
    const runtimeRegions = runtimeBucketOtherRegions(config);
    const regions = Array.from(
        new Set([
            ...Config.crossRegionExternalBucketRegions(
                config.app.assetBuckets.externalAssetBuckets,
                config.env.region
            ),
            ...runtimeRegions,
        ])
    );
    for (const bucketRegion of regions) {
        const stackName = `${config.name}-xregion-${config.app.baseStackName}-${bucketRegion}`;
        const stack = new CrossRegionBucketNotificationsStack(scope, stackName, {
            stackName,
            env: { account: config.env.account, region: bucketRegion },
            description: Config.STACK_XREGION_DESCRIPTION,
            synthesizer,
            config,
            bucketRegion,
            bucketEntries: Config.crossRegionExternalBuckets(
                config.app.assetBuckets.externalAssetBuckets,
                config.env.region
            ).filter((bucketConfig) => bucketConfig.bucketRegion == bucketRegion),
            runtimeBucketRules: runtimeRegions.includes(bucketRegion),
        });
        if (config.app.govCloud.enabled) {
            // The NIST 800-53 R5 check pack, under the same restricted-partition condition the core
            // stack's Nag block in bin/infra.ts runs under. Applied here, per stack, rather than in the
            // entry point so the T1 synth harness -- which builds these stacks through this function
            // too -- sees the same aspect and can assert every finding is suppressed with a reason.
            cdk.Aspects.of(stack).add(new NIST80053R5Checks({ verbose: true }));
        }
        stacks.push(stack);
        Object.assign(topics, stack.topics);
    }
    return { stacks, topics };
}

function normalizeOptional(value: string | undefined): string | undefined {
    return value && value != "" && value != "UNDEFINED" ? value : undefined;
}
