/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as crypto from "crypto";
import * as cdk from "aws-cdk-lib";
import * as Config from "../../config/config";

/**
 * The fixed Amazon EventBridge rules of the ingest of buckets registered at run time (#1735, spec 8).
 *
 * In the deployment Region and in each Region of app.assetBuckets.runtimeRegistration.regions the
 * deployment owns RULE PAIRS on the default event bus: one rule for the `Object Created` events and one
 * for the `Object Deleted` events of Amazon S3, each pattern listing at most
 * RUNTIME_BUCKET_RULE_BUCKET_LIMIT bucket names. A deploy creates them with the sentinel pattern; the rules
 * reconcile function (backend/backend/handlers/buckets/runtimeBucketRules.py) rewrites each pattern from
 * the bucket table. The rule names are the same in every Region and are fixed by the configuration, so
 * every stack builds the rule ARNs it grants on or conditions on from the names, never from a reference.
 *
 * Topology (inventory B8 option a): a rule in another Region sends its events to the deployment Region's
 * default event bus, where the deployment Region's rules (which list the buckets of every Region) send
 * them to the run-time queues. The deployment Region's rule group therefore lists every Region; each other
 * Region's group lists its own.
 */

/** Bucket names in one rule pattern: 25 of the longest legal name fit the 2,048-character pattern limit
 * (backend RULE_BUCKET_LIMIT; pinned against the backend by test/storage/runtimeBucketIngest.test.ts). */
export const RUNTIME_BUCKET_RULE_BUCKET_LIMIT = 25;
/** The bucket name an empty pattern lists (backend SENTINEL_BUCKET_NAME): upper case, so no bucket has it. */
export const RUNTIME_BUCKET_RULE_SENTINEL = "VAMS-NO-RUNTIME-BUCKET";
/** Amazon EventBridge rule names are at most 64 characters. */
const RULE_NAME_MAX = 64;

export type RuntimeBucketRuleKind = "created" | "deleted";

export const RUNTIME_BUCKET_RULE_DETAIL_TYPES: Record<RuntimeBucketRuleKind, string> = {
    created: "Object Created",
    deleted: "Object Deleted",
};

/** One rule group of the reconcile's RUNTIME_BUCKET_RULES environment variable. */
export interface RuntimeBucketRuleGroup {
    region: string;
    bucketRegions: string[];
    created: string[];
    deleted: string[];
}

/** Rule pairs per Region: enough for app.assetBuckets.runtimeRegistration.maxBuckets in one Region. */
export function runtimeBucketRulePairCount(config: Config.Config): number {
    const maxBuckets =
        config.app.assetBuckets.runtimeRegistration?.maxBuckets ??
        Config.RUNTIME_BUCKETS_DEFAULT_MAX;
    return Math.ceil(maxBuckets / RUNTIME_BUCKET_RULE_BUCKET_LIMIT);
}

/**
 * The name of rule pair `index` of one kind: `<name>-<baseStackName>-rtBucketsCreated-<i>` (the base stack
 * name carries the deployment Region, so two deployments never share a name in any Region). A name past 64
 * characters keeps a hash of the deployment's name in its place.
 */
export function runtimeBucketRuleName(
    config: Config.Config,
    kind: RuntimeBucketRuleKind,
    index: number
): string {
    const suffix = `-rtBuckets${kind === "created" ? "Created" : "Deleted"}-${index}`;
    let base = `${config.name}-${config.app.baseStackName}`;
    if (base.length + suffix.length > RULE_NAME_MAX) {
        const hash = crypto.createHash("sha256").update(base).digest("hex").slice(0, 8);
        base = `${base.slice(0, RULE_NAME_MAX - suffix.length - hash.length - 1)}-${hash}`;
    }
    return `${base}${suffix}`;
}

/** Every rule name of one kind, in pair order (the same in every Region). */
export function runtimeBucketRuleNames(
    config: Config.Config,
    kind: RuntimeBucketRuleKind
): string[] {
    return Array.from({ length: runtimeBucketRulePairCount(config) }, (_, i) =>
        runtimeBucketRuleName(config, kind, i)
    );
}

/** The Regions other than the deployment Region that hold rules: runtimeRegistration.regions when the
 * switch is on, otherwise none. */
export function runtimeBucketOtherRegions(config: Config.Config): string[] {
    if (!Config.isRuntimeBucketsEnabled(config)) {
        return [];
    }
    return (config.app.assetBuckets.runtimeRegistration?.regions ?? []).filter(
        (region) => region !== config.env.region
    );
}

/** The rule groups the reconcile rewrites: the deployment Region's (listing every Region's buckets) first,
 * then one per other Region (listing its own). */
export function runtimeBucketRuleGroups(config: Config.Config): RuntimeBucketRuleGroup[] {
    const others = runtimeBucketOtherRegions(config);
    const created = runtimeBucketRuleNames(config, "created");
    const deleted = runtimeBucketRuleNames(config, "deleted");
    return [
        {
            region: config.env.region,
            bucketRegions: [config.env.region, ...others],
            created,
            deleted,
        },
        ...others.map((region) => ({ region, bucketRegions: [region], created, deleted })),
    ];
}

/** The ARN of a rule on the default bus of `region`, built from its fixed name in `scope`'s partition and
 * account (no reference to the rule, so no stack depends on the one that holds it). */
export function runtimeBucketRuleArn(scope: cdk.Stack, region: string, ruleName: string): string {
    return scope.formatArn({
        service: "events",
        region,
        resource: "rule",
        resourceName: ruleName,
        arnFormat: cdk.ArnFormat.SLASH_RESOURCE_NAME,
    });
}

/** The sentinel pattern a deploy gives a rule (the reconcile writes the bucket names). Matches the
 * backend's event_pattern for an empty list. */
export function runtimeBucketSentinelPattern(kind: RuntimeBucketRuleKind): {
    source: string[];
    detailType: string[];
    detail: { bucket: { name: string[] } };
} {
    return {
        source: ["aws.s3"],
        detailType: [RUNTIME_BUCKET_RULE_DETAIL_TYPES[kind]],
        detail: { bucket: { name: [RUNTIME_BUCKET_RULE_SENTINEL] } },
    };
}
