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

/** One rule group the rules reconcile rewrites (it rebuilds the groups from RUNTIME_BUCKET_RULES). */
export interface RuntimeBucketRuleGroup {
    region: string;
    bucketRegions: string[];
    created: string[];
    deleted: string[];
}

/**
 * The reconcile's RUNTIME_BUCKET_RULES environment variable: the inputs the rule names are built from
 * (`ruleNameBase`, `pairs`) and the Regions that hold rules, the deployment Region first. The function
 * rebuilds every name with the backend twin of runtimeBucketRuleName
 * (backend/backend/handlers/buckets/runtimeBucketRules.py `rule_name`), so the variable stays the same
 * small size whatever maxBuckets and the number of Regions are (Lambda allows 4 KB for all variables).
 */
export interface RuntimeBucketRulesEnvironment {
    ruleNameBase: string;
    pairs: number;
    regions: string[];
}

/** Rule pairs per Region: enough for app.assetBuckets.runtimeRegistration.maxBuckets in one Region. */
export function runtimeBucketRulePairCount(config: Config.Config): number {
    const maxBuckets =
        config.app.assetBuckets.runtimeRegistration?.maxBuckets ??
        Config.RUNTIME_BUCKETS_DEFAULT_MAX;
    return Math.ceil(maxBuckets / RUNTIME_BUCKET_RULE_BUCKET_LIMIT);
}

/** What every rule name of the deployment starts from: `<name>-<baseStackName>`. */
export function runtimeBucketRuleNameBase(config: Config.Config): string {
    return `${config.name}-${config.app.baseStackName}`;
}

/** The kind word of a rule name. Both are seven characters, so the names of one pair have one length. */
const RULE_KIND_WORD: Record<RuntimeBucketRuleKind, string> = {
    created: "Created",
    deleted: "Deleted",
};

/**
 * The name of rule pair `index` of one kind, from the deployment's rule name base: `<base>-rtBucketsCreated-<i>`.
 * A name past 64 characters keeps a hash of the base in its place. The backend's `rule_name` is the same
 * function; test/storage/runtimeBucketIngest.test.ts pins both against one list of names.
 */
export function runtimeBucketRuleNameFromBase(
    ruleNameBase: string,
    kind: RuntimeBucketRuleKind,
    index: number
): string {
    const suffix = `-rtBuckets${RULE_KIND_WORD[kind]}-${index}`;
    let base = ruleNameBase;
    if (base.length + suffix.length > RULE_NAME_MAX) {
        const hash = crypto.createHash("sha256").update(base).digest("hex").slice(0, 8);
        base = `${base.slice(0, RULE_NAME_MAX - suffix.length - hash.length - 1)}-${hash}`;
    }
    return `${base}${suffix}`;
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
    return runtimeBucketRuleNameFromBase(runtimeBucketRuleNameBase(config), kind, index);
}

/**
 * The rule-name patterns that match exactly the deployment's rule names, for an `ArnLike` condition: each
 * name with its kind word and its pair index replaced by one `?` per character
 * (`<base>-rtBuckets???????-?`). No `*`: a pattern matches only names of its own length that start with the
 * deployment's base, so another deployment's rules (whose base is another string, longer or shorter, such as
 * `vams-prod` beside `vams`, or a base that itself continues with `-rtBuckets...`) never match. One pattern
 * while the pair indexes are one digit (maxBuckets at most 250, so at most 10 pairs).
 */
export function runtimeBucketRuleNamePatterns(config: Config.Config): string[] {
    const patterns = new Set<string>();
    for (const kind of ["created", "deleted"] as RuntimeBucketRuleKind[]) {
        for (const name of runtimeBucketRuleNames(config, kind)) {
            patterns.add(
                name.replace(
                    /-rtBuckets(Created|Deleted)-(\d+)$/,
                    (_match, word: string, index: string) =>
                        `-rtBuckets${"?".repeat(word.length)}-${"?".repeat(index.length)}`
                )
            );
        }
    }
    return [...patterns];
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

/** The value of the reconcile's RUNTIME_BUCKET_RULES variable (see RuntimeBucketRulesEnvironment). The
 * reconcile rebuilds runtimeBucketRuleGroups(config) from it. */
export function runtimeBucketRulesEnvironment(
    config: Config.Config
): RuntimeBucketRulesEnvironment {
    return {
        ruleNameBase: runtimeBucketRuleNameBase(config),
        pairs: runtimeBucketRulePairCount(config),
        regions: [config.env.region, ...runtimeBucketOtherRegions(config)],
    };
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
