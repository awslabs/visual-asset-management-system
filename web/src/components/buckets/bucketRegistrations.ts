/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Bucket Management page's rules, as pure functions the page and its tests share. Nothing here
 * decides a permission: an action is offered from the deployment's feature switches, the API's
 * route listing, the per-row `permissions` the API answers and the row's state as the API answered
 * it. The API still authorizes every call, and its refusal (403, 409) is shown as it answers.
 */

import { featuresEnabled } from "../../common/constants/featuresEnabled";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";

export const BUCKET_MANAGEMENT_TITLE = "Bucket Management";

/** Rows per page of `GET /buckets?showInactive=true`; the server pages the list. */
export const BUCKET_LISTING_PAGE_SIZE = 100;

export const SOURCE_STATIC = "static";
export const SOURCE_RUNTIME = "runtime";

export const LAYOUT_DATABASE_ASSET = "{databaseId}/{assetId}";
export const LAYOUT_ASSET = "{assetId}";

/** The text of a row from the deployment configuration, which the page never changes. */
export const CONFIGURATION_ROW_TEXT = "Defined in the deployment configuration";

/** The one line the page shows when the deployment has no run-time bucket registration. */
export const READ_ONLY_TEXT =
    "Run-time bucket registration is not turned on for this deployment, so buckets are listed read-only.";

/** Shown when a registration request brought back an earlier registration of the location. */
export const REVIVE_MESSAGE =
    "This location was registered before; it keeps its ID, layout and assets";

export interface BucketTransition {
    at?: string | null;
    from?: string | null;
    to?: string | null;
    by?: string | null;
}

export interface BucketValidationCheck {
    check: string;
    result: string;
    reason?: string | null;
}

export interface BucketValidation {
    runId: string;
    state: string;
    startedAt?: string | null;
    finishedAt?: string | null;
    /** False once the registration's settings changed after the run. */
    current?: boolean;
    checks?: BucketValidationCheck[];
}

/** The caller's allowed actions on one row (`update`, `validate`, `accessPolicy`, `delete`), as the API computes them. */
export interface BucketRowPermissions {
    [permission: string]: boolean | undefined;
}

/** A row of `GET /buckets`, and the registration `GET /buckets/{bucketId}` answers. */
export interface BucketRegistration {
    bucketId: string;
    bucketName: string;
    baseAssetsPrefix: string;
    isDefault?: boolean;
    bucketRegion?: string | null;
    bucketAccountId?: string | null;
    isAccelerated?: boolean;
    source?: string;
    status?: string;
    duplicateOfBucketId?: string | null;
    assetLayout?: string;
    autoCreateAssets?: boolean;
    autoCreateDatabases?: boolean;
    defaultSyncDatabaseId?: string | null;
    tagSyncedObjects?: boolean;
    bucketKmsKeyArn?: string | null;
    description?: string | null;
    registeredAt?: string | null;
    activatedAt?: string | null;
    adoptedAt?: string | null;
    retiredAt?: string | null;
    transitions?: BucketTransition[];
    /** What a delete does, as the API answers it: `remove` (never enabled) or `disconnect`. */
    deleteAction?: string | null;
    permissions?: BucketRowPermissions;
    validation?: BucketValidation | null;
}

/** Whether the row comes from the deployment configuration (also a row written before `source`). */
export const isConfigurationRow = (row: Pick<BucketRegistration, "source">): boolean =>
    (row.source ?? SOURCE_STATIC) !== SOURCE_RUNTIME;

export const sourceLabel = (row: Pick<BucketRegistration, "source">): string =>
    isConfigurationRow(row) ? "Deployment configuration" : "Added at run time";

export type StatusType = "success" | "pending" | "stopped" | "warning" | "error" | "info";

const STATUS_DISPLAY: Record<string, { label: string; type: StatusType }> = {
    active: { label: "Active", type: "success" },
    pending: { label: "Pending", type: "pending" },
    disabled: { label: "Disabled", type: "stopped" },
    disconnected: { label: "Disconnected", type: "warning" },
};

/** The status as the table shows it: the API's status, with its label and indicator. */
export const statusDisplay = (
    status: string | undefined | null
): { label: string; type: StatusType } =>
    STATUS_DISPLAY[status ?? "active"] ?? { label: String(status), type: "info" };

export const STATUS_FILTER_VALUES = ["active", "pending", "disabled", "disconnected"];

/** The date part (UTC) of an ISO timestamp, or null when it is not a date. */
export const dateOnly = (value: string | null | undefined): string | null => {
    if (!value) return null;
    const ms = Date.parse(value);
    if (Number.isNaN(ms)) return null;
    return new Date(ms).toISOString().slice(0, 10);
};

/**
 * The row's history in one line, oldest first, from the timestamps the API answers:
 * "Added at run time on 2027-01-05, adopted by the deployment on 2027-02-01". Null when the row
 * records none (a configuration row that never moved).
 */
export const historyLine = (row: BucketRegistration): string | null => {
    const events: { at: number; text: string }[] = [];
    const add = (value: string | null | undefined, text: string) => {
        const day = dateOnly(value);
        if (day) events.push({ at: Date.parse(value as string), text: `${text} on ${day}` });
    };
    add(row.registeredAt, "added at run time");
    add(row.activatedAt, "enabled");
    add(row.adoptedAt, "adopted by the deployment");
    add(
        row.retiredAt,
        isConfigurationRow(row) ? "removed from the deployment configuration" : "deleted"
    );
    if (events.length === 0) return null;
    events.sort((a, b) => a.at - b.at);
    const line = events.map((event) => event.text).join(", ");
    return line.charAt(0).toUpperCase() + line.slice(1);
};

/**
 * What `DELETE` does to the row, as the API answers it in `deleteAction`: `disconnected` (it keeps
 * its ID) or `removed`; undefined when the API sent no answer, and the dialog then names both.
 */
export const deleteOutcome = (
    row: Pick<BucketRegistration, "deleteAction">
): "removed" | "disconnected" | undefined => {
    if (row.deleteAction === "disconnect") return "disconnected";
    if (row.deleteAction === "remove") return "removed";
    return undefined;
};

/** The KMS key id (the ARN's last segment), for a narrow column; the full ARN is its title. */
export const kmsKeyId = (arn: string | null | undefined): string | null => {
    if (!arn) return null;
    const slash = arn.lastIndexOf("/");
    return slash >= 0 ? arn.slice(slash + 1) : arn;
};

/**
 * The strict per-row reader. `permissions` is the API's per-row decision: only an explicit `true`
 * allows the action. A row without `permissions`, a value that is not a plain object and a missing
 * key allow nothing, so an action shows only where the API said it would accept it. The page never
 * derives a permission itself.
 */
export const bucketRowAllows = (
    row: Pick<BucketRegistration, "permissions"> | null | undefined,
    permission: string
): boolean => {
    if (!row) return false;
    const permissions = (row as { permissions?: unknown }).permissions;
    if (typeof permissions !== "object" || permissions === null || Array.isArray(permissions)) {
        return false;
    }
    return (permissions as BucketRowPermissions)[permission] === true;
};

export type BucketActionId = "edit" | "validate" | "policy" | "enable" | "disable" | "delete";

/** `GET /buckets/{bucketId}/accessPolicy`, and `accessPolicy` of the register answer. */
export interface BucketAccessPolicy {
    bucketId: string;
    bucketName: string;
    baseAssetsPrefix: string;
    bucketRegion: string;
    statementIdPrefix: string;
    bucketPolicy: Record<string, unknown>;
    bucketPolicyStatementIds?: string[];
    bucketPolicySizeBytes: number;
    bucketPolicySizeLimitBytes: number;
    bucketPolicyFits: boolean;
    bucketPolicySteps?: string[];
    keyPolicyStatements?: Record<string, unknown>[];
    keyPolicySteps?: string[];
    eventBridge?: { notificationConfigurationEntry?: Record<string, unknown>; steps?: string[] };
    cors?: { corsRule?: Record<string, unknown> | null; steps?: string[] };
    notes?: string[];
}

export const BUCKET_ACCESS_POLICY_ROUTE = "/buckets/{bucketId}/accessPolicy";

export interface BucketActionDefinition<Id extends string = BucketActionId> {
    id: Id;
    label: string;
    /** Feature switches that must all be on, as a navigation entry carries them. */
    featuresEnabledRestriction: string[];
    /** The route the action calls; the API's route listing must allow it. */
    requiresApiRoute: { method: string; path: string };
    /** The key of the row's `permissions` that decides it. */
    permission: string;
    deniedReason: string;
}

const RUNTIME_ONLY = [featuresEnabled.RUNTIMEBUCKETS];
export const BUCKET_ITEM_ROUTE = "/buckets/{bucketId}";

export const REGISTER_ACTION: BucketActionDefinition<"register"> = {
    id: "register",
    label: "Register bucket",
    featuresEnabledRestriction: RUNTIME_ONLY,
    requiresApiRoute: { method: "POST", path: "/buckets/register" },
    permission: "register",
    deniedReason: "Your role does not allow registering buckets.",
};

export const BUCKET_ROW_ACTIONS: BucketActionDefinition[] = [
    {
        id: "edit",
        label: "Edit settings",
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "PUT", path: BUCKET_ITEM_ROUTE },
        permission: "update",
        deniedReason: "Your role does not allow changing buckets.",
    },
    {
        id: "validate",
        label: "Validate",
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "POST", path: "/buckets/{bucketId}/validate" },
        permission: "validate",
        deniedReason: "Your role does not allow validating buckets.",
    },
    {
        id: "policy",
        label: "Access policy",
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "GET", path: BUCKET_ACCESS_POLICY_ROUTE },
        permission: "accessPolicy",
        deniedReason: "Your role does not allow reading a bucket's access policy.",
    },
    {
        id: "enable",
        label: "Enable",
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "PUT", path: BUCKET_ITEM_ROUTE },
        permission: "update",
        deniedReason: "Your role does not allow changing buckets.",
    },
    {
        id: "disable",
        label: "Disable",
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "PUT", path: BUCKET_ITEM_ROUTE },
        permission: "update",
        deniedReason: "Your role does not allow changing buckets.",
    },
    {
        id: "delete",
        label: "Delete",
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "DELETE", path: BUCKET_ITEM_ROUTE },
        permission: "delete",
        deniedReason: "Your role does not allow deleting buckets.",
    },
];

/** The API's route decisions, as `useAllowedRoutes` answers them. */
export interface RouteGate {
    loading: boolean;
    failed: boolean;
    can: (method: string, path: string) => boolean;
}

/** Whether every feature switch the action names is on. */
export const featuresAllow = (
    action: Pick<BucketActionDefinition<string>, "featuresEnabledRestriction">,
    enabledFeatures: readonly string[]
): boolean =>
    action.featuresEnabledRestriction.every((feature) => enabledFeatures.includes(feature));

/** The route-level reason an action is greyed, or undefined when the route listing allows it. */
export const routeReason = (
    action: BucketActionDefinition<string>,
    routes: RouteGate
): string | undefined =>
    routeDisabledReason(
        routes.loading,
        routes.failed,
        routes.can(action.requiresApiRoute.method, action.requiresApiRoute.path),
        action.deniedReason
    );

/**
 * The reason the row's state does not take the action, as the API would refuse it, or undefined.
 * State, not permission: the API answers the same refusal (409) when the request is sent anyway.
 */
export const stateReason = (
    action: BucketActionId,
    row: BucketRegistration
): string | undefined => {
    if (isConfigurationRow(row)) return CONFIGURATION_ROW_TEXT;
    const status = row.status ?? "active";
    if (status === "disconnected") {
        return "This registration was deleted. Register the same bucket and prefix again to bring it back.";
    }
    switch (action) {
        case "enable":
            return status === "active" ? "The bucket is already enabled." : undefined;
        case "disable":
            return status === "active" ? undefined : "Only an enabled bucket can be disabled.";
        case "delete":
            return status === "active" ? "Disable the bucket before you delete it." : undefined;
        default:
            return undefined;
    }
};

export interface RowActionState {
    action: BucketActionDefinition;
    /** Undefined when the action can be chosen. */
    disabledReason?: string;
}

/**
 * The actions a row's menu lists: those whose feature switches are on and that the row's per-row
 * decision allows, each greyed with the route listing's or the state's reason.
 */
export const rowActionStates = (
    row: BucketRegistration,
    enabledFeatures: readonly string[],
    routes: RouteGate
): RowActionState[] =>
    BUCKET_ROW_ACTIONS.filter(
        (action) =>
            featuresAllow(action, enabledFeatures) && bucketRowAllows(row, action.permission)
    ).map((action) => ({
        action,
        disabledReason: routeReason(action, routes) ?? stateReason(action.id, row),
    }));

/**
 * The reason the register wizard greys its Validate or Enable action on the registration it just made, or
 * undefined: the route listing first, then the registration's own `permissions` as the register answer
 * carries them (the same strict reader as the table), so a role that may register a location but not change
 * it learns so before it sets the bucket up. The API still decides each call.
 */
export const wizardActionReason = (
    actionId: "validate" | "enable",
    row: BucketRegistration | null | undefined,
    routes: RouteGate
): string | undefined => {
    const action = BUCKET_ROW_ACTIONS.find((candidate) => candidate.id === actionId)!;
    return (
        routeReason(action, routes) ??
        (bucketRowAllows(row, action.permission) ? undefined : action.deniedReason)
    );
};

export interface BucketFilters {
    text: string;
    source: string | null;
    status: string | null;
}

/** The rows of the page shown that match the search text and the source and status filters. */
export const filterBucketRows = (
    rows: readonly BucketRegistration[],
    { text, source, status }: BucketFilters
): BucketRegistration[] => {
    const needle = text.trim().toLowerCase();
    return rows.filter((row) => {
        if (source && (isConfigurationRow(row) ? SOURCE_STATIC : SOURCE_RUNTIME) !== source) {
            return false;
        }
        if (status && (row.status ?? "active") !== status) return false;
        if (!needle) return true;
        return [
            row.bucketName,
            row.baseAssetsPrefix,
            row.bucketId,
            row.bucketRegion,
            row.defaultSyncDatabaseId,
            row.description,
        ].some((value) => typeof value === "string" && value.toLowerCase().includes(needle));
    });
};

// Inline checks of the register and edit forms. They mirror the API's own checks
// (backend models/buckets.py) so a mistake shows beside its field; the API checks again and its
// answer is what counts.
const BUCKET_NAME_PATTERN = /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/;
const PREFIX_CHARACTERS = /^[A-Za-z0-9!_.'()/-]*$/;
const REGION_PATTERN = /^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$/;
const KMS_KEY_ARN_PATTERN =
    /^arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:key\/(mrk-[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;
const DATABASE_ID_PATTERN = /^[-_a-zA-Z0-9]{3,63}$/;
export const MAX_PREFIX_LENGTH = 256;
export const MAX_DESCRIPTION_LENGTH = 256;

export const bucketNameError = (name: string): string | undefined => {
    if (!name.trim()) return "Enter the bucket name.";
    if (!BUCKET_NAME_PATTERN.test(name.trim())) {
        return "3-63 lower-case letters, digits and hyphens, starting and ending with a letter or digit (no dots).";
    }
    return undefined;
};

export const prefixError = (prefix: string): string | undefined => {
    if (prefix.length > MAX_PREFIX_LENGTH) return `At most ${MAX_PREFIX_LENGTH} characters.`;
    if (!PREFIX_CHARACTERS.test(prefix)) {
        return "Letters, digits and / ! - _ . ' ( ) only.";
    }
    const inner = prefix.replace(/^\/+|\/+$/g, "");
    if (inner && inner.split("/").some((segment) => segment === "")) {
        return "No empty folder (//).";
    }
    if (inner && inner.split("/").some((segment) => segment === "." || segment === "..")) {
        return "No . or .. folder.";
    }
    return undefined;
};

/**
 * The Regions a run-time bucket may be in, as `GET /secure-config` answers them
 * (`runtimeBucketRegions`: the deployment Region first). Empty when the answer has none (run-time
 * registration off, or an API from before the field), and the wizard then takes a typed Region.
 */
export const allowedBucketRegions = (config: unknown): string[] => {
    const regions = (config as { runtimeBucketRegions?: unknown } | null | undefined)
        ?.runtimeBucketRegions;
    if (!Array.isArray(regions)) return [];
    return regions.filter(
        (region): region is string => typeof region === "string" && region.trim() !== ""
    );
};

/**
 * The Region field's error. With the deployment's Regions known (`allowed`), only one of them is
 * accepted; the API refuses any other Region either way.
 */
export const regionError = (
    region: string,
    allowed: readonly string[] = []
): string | undefined => {
    if (!region.trim()) return "Enter the bucket's AWS Region.";
    if (allowed.length > 0) {
        return allowed.includes(region.trim())
            ? undefined
            : "Choose one of the Regions this deployment allows for run-time buckets.";
    }
    return REGION_PATTERN.test(region.trim())
        ? undefined
        : "An AWS Region name, such as us-east-1.";
};

export const kmsKeyArnError = (arn: string): string | undefined => {
    if (!arn.trim()) return undefined;
    return KMS_KEY_ARN_PATTERN.test(arn.trim())
        ? undefined
        : "A KMS key ARN (arn:<partition>:kms:<Region>:<account>:key/<key id>).";
};

export const databaseIdError = (databaseId: string): string | undefined => {
    if (!databaseId.trim()) return "Choose the fallback database.";
    return DATABASE_ID_PATTERN.test(databaseId.trim())
        ? undefined
        : "3-63 letters, digits, - and _.";
};

export const descriptionError = (description: string): string | undefined =>
    description.trim().length > MAX_DESCRIPTION_LENGTH
        ? `At most ${MAX_DESCRIPTION_LENGTH} characters.`
        : undefined;

const CHECK_LABELS: Record<string, string> = {
    start: "Run start",
    ownerAndRegion: "Owner and Region",
    versioning: "Versioning",
    encryption: "Encryption",
    notPublic: "Not public",
    layout: "Layout",
    probeReadWrite: "Read and write test",
    prefixScope: "Prefix scope",
    canaryDenied: "Untagged role refused",
    events: "Events",
    cors: "CORS",
    location: "Location",
    accessLogging: "Access logging",
    bucketPolicy: "Bucket policy",
};

/** A check's name as the report shows it; an id the page does not know is shown as it is. */
export const checkLabel = (check: string): string => CHECK_LABELS[check] ?? check;

const RESULT_DISPLAY: Record<string, { label: string; type: StatusType }> = {
    pass: { label: "Passed", type: "success" },
    fail: { label: "Failed", type: "error" },
    warn: { label: "Warning", type: "warning" },
};

export const checkResultDisplay = (result: string): { label: string; type: StatusType } =>
    RESULT_DISPLAY[result] ?? { label: result, type: "info" };

/** How often the report is read again while a run is going, and for how long at most. */
export const VALIDATION_POLL_INTERVAL_MS = 5000;
export const VALIDATION_POLL_LIMIT_MS = 4 * 60 * 1000;

/** Whether the validation the API answered is the finished result of the run `runId`. */
export const runFinished = (
    validation: BucketValidation | null | undefined,
    runId: string
): boolean => !!validation && validation.runId === runId && validation.state !== "running";

/**
 * Whether the registration now holds another run than `runId`: a newer request replaced it, and the
 * API does not write the older run's result.
 */
export const runReplaced = (
    validation: BucketValidation | null | undefined,
    runId: string
): boolean => !!validation && !!validation.runId && validation.runId !== runId;
