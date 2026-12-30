/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { ConfigPublic } from "../config/config";
import { CATALOG_RUNTIME_BUCKET_CONTRIBUTION } from "../lib/nestedStacks/addon/assetDataCatalog/catalogRuntimeBucketAccess";

/**
 * The add-on lane of the access a bucket registered at run time gets (#3315).
 *
 * Core grants the roles of a deployment read and write on a run-time bucket through two principal tags
 * (`RUNTIME_BUCKET_READ_TAG_KEY`, `RUNTIME_BUCKET_WRITE_TAG_KEY` in helper/security.ts). An add-on that needs a
 * narrower grant of its own, for example write access to one folder of each registered prefix, lists a
 * contribution in `RUNTIME_BUCKET_ADDON_CONTRIBUTIONS` instead of widening those tags. Core names no add-on:
 * the entries live here, in add-on files beside the core lists, and a contribution reaches a deployment only
 * while its `enabled` function says its add-on is built.
 *
 * `runtimeBucketAccessPolicyContext` (lambdaBuilder/bucketFunctions.ts) passes the enabled contributions to
 * the bucket service and the validation function as the `addonContributions` member of
 * `RUNTIME_BUCKET_ACCESS_POLICY_CONTEXT`. Backend `common/addonBucketAccess.py` turns each into bucket policy
 * and key policy statements with core's principal conditions, an allow list of actions, and the registration's
 * own prefix in every resource, and refuses a value it may not hold. The role side is
 * `tagRuntimeBucketAddonAccess` (helper/security.ts), which tags a role with the contribution's key and one of
 * its values.
 *
 * An add-on's entry lives in its own folder; this list only names it.
 */

/** A statement on the registration's objects: the resources are `<bucket>/<prefix><suffix>`. */
export interface RuntimeBucketObjectStatement {
    /** Sid part (`Vams<id><name><hash>`). */
    name: string;
    /** The values of the contribution's tag key that the statement admits. */
    tagValues: string[];
    actions: string[];
    /** Must hold a literal folder, for example a star, the folder name and a star; never only wildcards. */
    resourceSuffixes: string[];
    /**
     * Adds `s3:x-amz-acl = bucket-owner-full-control`. Only for statements of `s3:PutObject` and
     * `s3:PutObjectAcl`: the key does not exist for the other actions, so they go in statements of their own.
     */
    requireBucketOwnerFullControl?: boolean;
}

/** A statement on the bucket itself (for example reading its versioning). */
export interface RuntimeBucketBucketStatement {
    name: string;
    tagValues: string[];
    actions: string[];
}

/** A statement on the bucket's customer-managed key (shared by the registrations on the key). */
export interface RuntimeBucketKeyStatement {
    name: string;
    tagValues: string[];
    actions: string[];
}

export interface RuntimeBucketAddonContribution {
    /** Capitalised id used in every Sid of the contribution. */
    id: string;
    /** The principal tag key the contribution's statements test (`vams:` prefix, not a core key). */
    tagKey: string;
    /** Whether the contributing add-on is built by this configuration. */
    enabled: (config: ConfigPublic) => boolean;
    /**
     * The tag value a role gets from a grant helper that takes a mode (`grantCatalogAccessToAllAssetBuckets`
     * in helper/security.ts), by mode name. A mode with no entry gets none of this contribution's tag, so a
     * read-only mode never carries it.
     */
    grantModeTagValues?: Record<string, string>;
    objectStatements?: RuntimeBucketObjectStatement[];
    bucketStatements?: RuntimeBucketBucketStatement[];
    keyStatements?: RuntimeBucketKeyStatement[];
}

/** The contributions of the add-ons this repository ships (the Asset Data Catalog's). */
export const RUNTIME_BUCKET_ADDON_CONTRIBUTIONS: RuntimeBucketAddonContribution[] = [
    CATALOG_RUNTIME_BUCKET_CONTRIBUTION,
];

/** The contributions of the enabled add-ons as the context member (JSON-serializable, no function). */
export function enabledRuntimeBucketContributions(
    config: ConfigPublic,
    registry: RuntimeBucketAddonContribution[] = RUNTIME_BUCKET_ADDON_CONTRIBUTIONS
): Record<string, unknown>[] {
    return registry
        .filter((contribution) => contribution.enabled(config))
        .map(({ enabled: _enabled, ...contribution }) => ({ ...contribution }));
}

/** The tag keys the contributions use. */
export function runtimeBucketContributionTagKeys(
    registry: RuntimeBucketAddonContribution[] = RUNTIME_BUCKET_ADDON_CONTRIBUTIONS
): string[] {
    return registry.map((contribution) => contribution.tagKey);
}

/** The contributions' tags a grant helper's mode adds to the role: tag key and value, one per contribution. */
export function addonTagsOfGrantMode(
    mode: string,
    registry: RuntimeBucketAddonContribution[] = RUNTIME_BUCKET_ADDON_CONTRIBUTIONS
): Array<{ tagKey: string; tagValue: string }> {
    const out: Array<{ tagKey: string; tagValue: string }> = [];
    for (const contribution of registry) {
        const values = contribution.grantModeTagValues;
        if (values && Object.prototype.hasOwnProperty.call(values, mode)) {
            out.push({ tagKey: contribution.tagKey, tagValue: values[mode] });
        }
    }
    return out;
}
