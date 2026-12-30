/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Bucket Management page's rules, as pure functions the page and its tests share. Nothing here
 * decides a permission: an action is offered from the deployment's feature switches, the API's
 * route listing, the per-row `permissions` the API answers and the row's state as the API answered
 * it. The API still authorizes every call, and its refusal (403, 409) is shown as it answers.
 * Every fixed value and text comes from `./constants`.
 */

import { routeDisabledReason } from "../orchestration/permissions/routeDisabledReason";
import {
    ACTION_LABELS,
    BUCKET_ACCESS_POLICY_ROUTE,
    BUCKET_ITEM_ROUTE,
    BUCKET_REGISTER_ROUTE,
    BUCKET_VALIDATE_ROUTE,
    BucketTone,
    CHECK_HELP,
    CHECK_LABELS,
    CHECK_NOT_RUN_REASON,
    CHECK_RESULT_DISPLAY,
    CHECK_RESULT_FAIL,
    CHECK_RESULT_NOT_RUN,
    DELETE_ACTION_DISCONNECT,
    DELETE_ACTION_REMOVE,
    DELETE_RESULT_DISCONNECTED,
    DELETE_RESULT_REMOVED,
    DENIED_REASONS,
    FALLBACK_NEW_DATABASE_BASE_MAX,
    FIELD_ERRORS,
    HISTORY_TEXT,
    LAYOUT_ASSET,
    LAYOUT_DATABASE_ASSET,
    LAYOUT_DATABASE_ID_PLACEHOLDER,
    LAYOUT_DEFAULT_CHOICE,
    MAX_DESCRIPTION_LENGTH,
    MAX_PREFIX_LENGTH,
    PAGE_TEXT,
    PERMISSION_ACCESS_POLICY,
    PERMISSION_DELETE,
    PERMISSION_REGISTER,
    PERMISSION_UPDATE,
    PERMISSION_VALIDATE,
    RUN_STATE_PASSED,
    RUN_STATE_RUNNING,
    RUNTIME_BUCKETS_FEATURE,
    SOURCE_LABELS,
    SOURCE_RUNTIME,
    SOURCE_STATIC,
    STATE_REASONS,
    STATUS_ACTIVE,
    STATUS_DISCONNECTED,
    STATUS_DISPLAY,
    STATUS_PENDING,
    TRANSITION_BY_DEPLOYMENT,
    TRANSITION_FROM_NONE,
    transitionLabel,
} from "./constants";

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
    /** When a run-time registration created the row; a revive keeps it. Null on a row a deployment wrote. */
    createdAt?: string | null;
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

/** "bucket-name/prefix/" as the page names a registration. */
export const locationText = (bucket: Pick<BucketRegistration, "bucketName" | "baseAssetsPrefix">) =>
    `${bucket.bucketName}/${
        bucket.baseAssetsPrefix && bucket.baseAssetsPrefix !== "/" ? bucket.baseAssetsPrefix : ""
    }`;

/**
 * A registration's `baseAssetsPrefix` in the API's canonical form (backend
 * `assetLocations.normalize_base_prefix`): every leading and trailing `/` dropped and one trailing `/`
 * added, "" for the bucket root. `aba`, `aba/`, `/aba` and `/aba/` are one prefix; `/` and `//` are the
 * root.
 */
export const normalizeBasePrefix = (prefix: string | null | undefined): string => {
    const trimmed = (prefix ?? "").replace(/^\/+|\/+$/g, "");
    return trimmed ? `${trimmed}/` : "";
};

/**
 * Where a new asset of a database is written in its bucket, as the backend derives it
 * (`assetLocations.derive_location`): the registration's canonical prefix, then the layout's folders
 * with `{databaseId}` replaced by the database's id and `{assetId}` kept as the placeholder, ending
 * with `/`. `/aba` with `{databaseId}/{assetId}` on the database `test` is `aba/test/{assetId}/`; `cfg/`
 * with `{assetId}` is `cfg/{assetId}/`. An asset that already has a stored location keeps it.
 *
 * `null` when the layout is not one of the two (`bucketLayout` is null for a database without a
 * bucket, and a server before 2.8.0 does not answer it), or a `{databaseId}/{assetId}` layout has no
 * database id: no layout is guessed. The 2.8.0 API answers only the two layouts (`layout_of` reads a
 * row without one, or with another value, as `{assetId}`), so another value would come from a
 * different server, whose stored row this page cannot know.
 */
export const resolveAssetLocation = (
    baseAssetsPrefix: string | null | undefined,
    bucketLayout: string | null | undefined,
    databaseId: string | null | undefined
): string | null => {
    if (bucketLayout === LAYOUT_ASSET)
        return `${normalizeBasePrefix(baseAssetsPrefix)}${LAYOUT_ASSET}/`;
    if (bucketLayout !== LAYOUT_DATABASE_ASSET || !databaseId) return null;
    return `${normalizeBasePrefix(baseAssetsPrefix)}${LAYOUT_DATABASE_ASSET.split(
        LAYOUT_DATABASE_ID_PLACEHOLDER
    ).join(databaseId)}/`;
};

/** Whether the row comes from the deployment configuration (also a row written before `source`). */
export const isConfigurationRow = (row: Pick<BucketRegistration, "source">): boolean =>
    (row.source ?? SOURCE_STATIC) !== SOURCE_RUNTIME;

/**
 * What a configuration row says in place of its actions: that the deployment configuration defines it,
 * or, once a deployment removed it from the configuration (Disconnected), that and how to bring it back.
 */
export const configurationNote = (row: Pick<BucketRegistration, "status">): string =>
    (row.status ?? STATUS_ACTIVE) === STATUS_DISCONNECTED
        ? PAGE_TEXT.configurationRowRemoved
        : PAGE_TEXT.configurationRow;

/** The row's source as the filters compare it. */
export const sourceOf = (row: Pick<BucketRegistration, "source">): string =>
    isConfigurationRow(row) ? SOURCE_STATIC : SOURCE_RUNTIME;

export const sourceLabel = (row: Pick<BucketRegistration, "source">): string =>
    SOURCE_LABELS[sourceOf(row)];

/** The row's status as the API answered it; a row written before `status` is active. */
export const statusOf = (row: Pick<BucketRegistration, "status">): string =>
    row.status ?? STATUS_ACTIVE;

/** The status as the table shows it: the API's status, with its label and tone. */
export const statusDisplay = (
    status: string | undefined | null
): { label: string; tone: BucketTone } =>
    STATUS_DISPLAY[status ?? STATUS_ACTIVE] ?? { label: String(status), tone: "info" };

/** The date part (UTC) of an ISO timestamp, or null when it is not a date. */
export const dateOnly = (value: string | null | undefined): string | null => {
    if (!value) return null;
    const ms = Date.parse(value);
    if (Number.isNaN(ms)) return null;
    return new Date(ms).toISOString().slice(0, 10);
};

/** The time part (UTC, hh:mm:ss) of an ISO timestamp, or null when it is not a date. */
export const timeOnly = (value: string | null | undefined): string | null => {
    if (!value) return null;
    const ms = Date.parse(value);
    if (Number.isNaN(ms)) return null;
    return new Date(ms).toISOString().slice(11, 19);
};

const endsDisconnected = (label: string | null | undefined) =>
    typeof label === "string" && label.endsWith(`:${STATUS_DISCONNECTED}`);

const RUNTIME_PREFIX = `${SOURCE_RUNTIME}:`;
const STATIC_PREFIX = `${SOURCE_STATIC}:`;
const CONFIGURED = transitionLabel(SOURCE_STATIC, STATUS_ACTIVE);
const RUNTIME_PENDING = transitionLabel(SOURCE_RUNTIME, STATUS_PENDING);
const RUNTIME_ACTIVE = transitionLabel(SOURCE_RUNTIME, STATUS_ACTIVE);

/** One step of a row's history: what happened (`text`, lower case) and its date (`day`, UTC). */
export interface HistoryStep {
    at: number;
    text: string;
    day: string;
}

/**
 * What a step is, so a timestamp that names the same step at the same instant as a `transitions` entry is
 * not shown twice.
 */
export type StepKind =
    | "created"
    | "registration"
    | "enabled"
    | "adopted"
    | "left"
    | "returned"
    | "rolledBack";

/**
 * The step of one `transitions` entry, or null for a change the line does not name (a disable, an enable
 * after a disable or a key change: the Status column holds the current state). `awaitingEnable`: the
 * entry follows a registration or a revive that no enable has followed yet, so its enable is a step.
 * The API trims a row's history by the same rule (`transition_steps` in the backend's
 * `common/bucketRegistrations.py`): the entries this names null go first.
 */
const transitionStep = (
    entry: BucketTransition,
    row: BucketRegistration,
    awaitingEnable: boolean
): { kind: StepKind; text: string } | null => {
    const from = typeof entry.from === "string" ? entry.from : "";
    const to = typeof entry.to === "string" ? entry.to : "";
    if (from === TRANSITION_FROM_NONE && to === CONFIGURED) {
        // A configuration row a deployment created (no route creates one).
        return entry.by === TRANSITION_BY_DEPLOYMENT
            ? { kind: "created", text: HISTORY_TEXT.addedByDeployment }
            : null;
    }
    if (to === RUNTIME_PENDING && from === TRANSITION_FROM_NONE) {
        // Registered at run time: a configuration row (adopted since) says it, a run-time row's source does.
        return {
            kind: "registration",
            text: isConfigurationRow(row)
                ? HISTORY_TEXT.registeredAtRunTime
                : HISTORY_TEXT.registered,
        };
    }
    if (to === RUNTIME_PENDING && endsDisconnected(from)) {
        return { kind: "registration", text: HISTORY_TEXT.revived };
    }
    if (to === RUNTIME_ACTIVE && from === RUNTIME_PENDING && awaitingEnable) {
        return { kind: "enabled", text: HISTORY_TEXT.activated };
    }
    if (to === CONFIGURED && from.startsWith(RUNTIME_PREFIX)) {
        return { kind: "adopted", text: HISTORY_TEXT.adopted };
    }
    if (to === CONFIGURED && endsDisconnected(from) && from.startsWith(STATIC_PREFIX)) {
        // Named again by a later deployment, or by the rollback of the one that removed it.
        return { kind: "returned", text: HISTORY_TEXT.addedAgainByDeployment };
    }
    if (from.startsWith(STATIC_PREFIX) && to.startsWith(RUNTIME_PREFIX)) {
        // The rollback of the deployment that adopted a run-time registration.
        return { kind: "rolledBack", text: HISTORY_TEXT.adoptionRolledBack };
    }
    if (endsDisconnected(to) && !endsDisconnected(from)) {
        return {
            kind: "left",
            text: to.startsWith(STATIC_PREFIX)
                ? HISTORY_TEXT.retiredConfiguration
                : HISTORY_TEXT.retiredRuntime,
        };
    }
    return null;
};

/**
 * For each `transitions` entry of a row (newest first, as the API answers them), the step it names, or
 * null: the rule `historySteps` reads the entries by, and the one the API trims a history by
 * (`transition_steps` in the backend's `common/bucketRegistrations.py`). The shared cases of
 * backend/tests/fixtures/bucketHistoryLines.json hold the two to the same answer.
 */
export const transitionStepKinds = (row: BucketRegistration): (StepKind | null)[] => {
    const transitions = Array.isArray(row.transitions) ? row.transitions : [];
    const kinds: (StepKind | null)[] = transitions.map(() => null);
    let awaitingEnable = false;
    for (let index = transitions.length - 1; index >= 0; index -= 1) {
        const entry = transitions[index];
        if (!entry || typeof entry !== "object") continue;
        const step = transitionStep(entry, row, awaitingEnable);
        kinds[index] = step ? step.kind : null;
        if (step?.kind === "registration") awaitingEnable = true;
        if (entry.to === RUNTIME_ACTIVE || endsDisconnected(entry.to)) awaitingEnable = false;
    }
    return kinds;
};

/**
 * The row's history, oldest first: one step for each `transitions` entry that names one, so a location
 * removed and added again, deleted and brought back more than once, or brought back and then adopted reads
 * every time it happened. A configuration row a deployment created starts with it ("added by the
 * deployment on 2027-01-04"), and one a later deployment named again says so ("removed from the
 * deployment configuration on 2027-02-01, added again by the deployment on 2027-03-01"). A run-time row
 * starts with when it was registered ("registered on 2027-01-05, enabled on 2027-01-06"): its source
 * already says it was added at run time; a configuration row the deployment adopted says it ("added at
 * run time on 2027-01-05, adopted by the deployment on 2027-02-01"). "Enabled" is the first enable after
 * each registration or revive. The API keeps at most 10 entries and drops the ones the line does not name
 * first, so the row's timestamps add the steps the entries no longer hold (`createdAt`, the first
 * registration, which a revive keeps; `registeredAt`, the latest; `activatedAt`, `adoptedAt`,
 * `retiredAt`), and are the whole history of a row an earlier version wrote: a row enabled before it was
 * registered was brought back (only a revive keeps an earlier `activatedAt`). Empty when the row records
 * none (a configuration row an earlier version created that never moved).
 */
export const historySteps = (row: BucketRegistration): HistoryStep[] => {
    const steps: (HistoryStep & { kind: StepKind })[] = [];
    const add = (value: string | null | undefined, kind: StepKind, text: string) => {
        const day = dateOnly(value);
        if (day) steps.push({ at: Date.parse(value as string), kind, text, day });
    };
    const transitions = (Array.isArray(row.transitions) ? row.transitions : []).filter(
        (entry): entry is BucketTransition => !!entry && typeof entry === "object"
    );
    // Oldest first (the API answers newest first).
    let awaitingEnable = false;
    for (const entry of [...transitions].reverse()) {
        const step = transitionStep(entry, row, awaitingEnable);
        if (step) add(entry.at, step.kind, step.text);
        if (step?.kind === "registration") awaitingEnable = true;
        if (entry.to === RUNTIME_ACTIVE || endsDisconnected(entry.to)) awaitingEnable = false;
    }
    // A timestamp names its step unless an entry already named it at that instant.
    const named = (value: string | null | undefined, kind: StepKind) =>
        steps.some((step) => step.kind === kind && step.at === Date.parse(value ?? ""));
    const fallback = (value: string | null | undefined, kind: StepKind, text: string) => {
        if (!named(value, kind)) add(value, kind, text);
    };
    const registeredText = isConfigurationRow(row)
        ? HISTORY_TEXT.registeredAtRunTime
        : HISTORY_TEXT.registered;
    // The first registration, which a revive keeps (a revive sets `registeredAt`).
    fallback(row.createdAt, "registration", registeredText);
    const registered = Date.parse(row.registeredAt ?? "");
    const activated = Date.parse(row.activatedAt ?? "");
    fallback(
        row.registeredAt,
        "registration",
        !isNaN(registered) && !isNaN(activated) && activated < registered
            ? HISTORY_TEXT.revived
            : registeredText
    );
    fallback(row.activatedAt, "enabled", HISTORY_TEXT.activated);
    fallback(row.adoptedAt, "adopted", HISTORY_TEXT.adopted);
    fallback(
        row.retiredAt,
        "left",
        isConfigurationRow(row) ? HISTORY_TEXT.retiredConfiguration : HISTORY_TEXT.retiredRuntime
    );
    // Array.prototype.sort is stable: steps of one instant keep the entries' order, then the timestamps'.
    return steps.sort((a, b) => a.at - b.at).map(({ at, text, day }) => ({ at, text, day }));
};

/** A step's text as the line shows it: the first one capitalised. */
export const historyStepText = (step: HistoryStep, index: number): string =>
    index === 0 ? step.text.charAt(0).toUpperCase() + step.text.slice(1) : step.text;

/**
 * The row's history in one line (`historySteps`): "Registered on 2027-01-05, enabled on 2027-01-06".
 * Null when the row records none.
 */
export const historyLine = (row: BucketRegistration): string | null => {
    const steps = historySteps(row);
    if (steps.length === 0) return null;
    return steps
        .map((step, index) => HISTORY_TEXT.on(historyStepText(step, index), step.day))
        .join(", ");
};

/**
 * What `DELETE` does to the row, as the API answers it in `deleteAction`: `disconnected` (it keeps
 * its ID) or `removed`; undefined when the API sent no answer, and the dialog then names both.
 */
export const deleteOutcome = (
    row: Pick<BucketRegistration, "deleteAction">
): typeof DELETE_RESULT_REMOVED | typeof DELETE_RESULT_DISCONNECTED | undefined => {
    if (row.deleteAction === DELETE_ACTION_DISCONNECT) return DELETE_RESULT_DISCONNECTED;
    if (row.deleteAction === DELETE_ACTION_REMOVE) return DELETE_RESULT_REMOVED;
    return undefined;
};

/** The KMS key id (the ARN's last segment), for a narrow cell; the full ARN is its title. */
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
    /** Shown in the danger style (it removes or stops something). */
    danger?: boolean;
}

const RUNTIME_ONLY = [RUNTIME_BUCKETS_FEATURE];

export const REGISTER_ACTION: BucketActionDefinition<"register"> = {
    id: "register",
    label: ACTION_LABELS.register,
    featuresEnabledRestriction: RUNTIME_ONLY,
    requiresApiRoute: { method: "POST", path: BUCKET_REGISTER_ROUTE },
    permission: PERMISSION_REGISTER,
    deniedReason: DENIED_REASONS.register,
};

export const BUCKET_ROW_ACTIONS: BucketActionDefinition[] = [
    {
        id: "edit",
        label: ACTION_LABELS.edit,
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "PUT", path: BUCKET_ITEM_ROUTE },
        permission: PERMISSION_UPDATE,
        deniedReason: DENIED_REASONS.change,
    },
    {
        id: "validate",
        label: ACTION_LABELS.validate,
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "POST", path: BUCKET_VALIDATE_ROUTE },
        permission: PERMISSION_VALIDATE,
        deniedReason: DENIED_REASONS.validate,
    },
    {
        id: "policy",
        label: ACTION_LABELS.policy,
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "GET", path: BUCKET_ACCESS_POLICY_ROUTE },
        permission: PERMISSION_ACCESS_POLICY,
        deniedReason: DENIED_REASONS.accessPolicy,
    },
    {
        id: "enable",
        label: ACTION_LABELS.enable,
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "PUT", path: BUCKET_ITEM_ROUTE },
        permission: PERMISSION_UPDATE,
        deniedReason: DENIED_REASONS.change,
    },
    {
        id: "disable",
        label: ACTION_LABELS.disable,
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "PUT", path: BUCKET_ITEM_ROUTE },
        permission: PERMISSION_UPDATE,
        deniedReason: DENIED_REASONS.change,
        danger: true,
    },
    {
        id: "delete",
        label: ACTION_LABELS.delete,
        featuresEnabledRestriction: RUNTIME_ONLY,
        requiresApiRoute: { method: "DELETE", path: BUCKET_ITEM_ROUTE },
        permission: PERMISSION_DELETE,
        deniedReason: DENIED_REASONS.delete,
        danger: true,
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
    if (isConfigurationRow(row)) return configurationNote(row);
    const status = statusOf(row);
    if (status === STATUS_DISCONNECTED) return STATE_REASONS.disconnected;
    switch (action) {
        case "enable":
            return status === STATUS_ACTIVE ? STATE_REASONS.alreadyEnabled : undefined;
        case "disable":
            return status === STATUS_ACTIVE ? undefined : STATE_REASONS.onlyEnabledDisables;
        case "delete":
            return status === STATUS_ACTIVE ? STATE_REASONS.disableBeforeDelete : undefined;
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

/** The reason one action of a row is greyed (as its menu lists it), or undefined. */
export const rowActionReason = (
    actionId: BucketActionId,
    row: BucketRegistration,
    enabledFeatures: readonly string[],
    routes: RouteGate
): string | undefined =>
    rowActionStates(row, enabledFeatures, routes).find((state) => state.action.id === actionId)
        ?.disabledReason;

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

/** The loaded rows that match the search text and the source and status filters. */
export const filterBucketRows = (
    rows: readonly BucketRegistration[],
    { text, source, status }: BucketFilters
): BucketRegistration[] => {
    const needle = text.trim().toLowerCase();
    return rows.filter((row) => {
        if (source && sourceOf(row) !== source) return false;
        if (status && statusOf(row) !== status) return false;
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

/** A prefix as the list orders it: the bucket root ("/" or "") before every prefix. */
const prefixOrderKey = (prefix: string | null | undefined): string =>
    !prefix || prefix === "/" ? "" : prefix;

const byCodePoint = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);

/**
 * The list's order of two registrations: by bucket name, then by prefix (the root first), ascending, so
 * the prefixes of one bucket stand together. The Bucket column sorts with it, and the page's default
 * order is it.
 */
export const compareLocations = (
    a: Pick<BucketRegistration, "bucketName" | "baseAssetsPrefix">,
    b: Pick<BucketRegistration, "bucketName" | "baseAssetsPrefix">
): number =>
    byCodePoint(a.bucketName ?? "", b.bucketName ?? "") ||
    byCodePoint(prefixOrderKey(a.baseAssetsPrefix), prefixOrderKey(b.baseAssetsPrefix));

/**
 * The loaded rows in the list's default order (`compareLocations`), a copy. The API's own order is not
 * changed; this orders only the rows loaded so far, as the page's paging note says.
 */
export const sortBucketRows = (rows: readonly BucketRegistration[]): BucketRegistration[] =>
    [...rows].sort(compareLocations);

// Inline checks of the register and edit forms. They mirror the API's own checks
// (backend models/buckets.py) so a mistake shows beside its field; the API checks again and its
// answer is what counts.
const BUCKET_NAME_PATTERN = /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/;
const PREFIX_CHARACTERS = /^[A-Za-z0-9!_.'()/-]*$/;
const REGION_PATTERN = /^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$/;
const KMS_KEY_ARN_PATTERN =
    /^arn:aws[a-z-]*:kms:[a-z0-9-]+:\d{12}:key\/(mrk-[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/;
const DATABASE_ID_PATTERN = /^[-_a-zA-Z0-9]{3,63}$/;

export const bucketNameError = (name: string): string | undefined => {
    if (!name.trim()) return FIELD_ERRORS.bucketNameMissing;
    if (!BUCKET_NAME_PATTERN.test(name.trim())) return FIELD_ERRORS.bucketNameFormat;
    return undefined;
};

export const prefixError = (prefix: string): string | undefined => {
    if (prefix.length > MAX_PREFIX_LENGTH) return FIELD_ERRORS.prefixTooLong;
    if (!PREFIX_CHARACTERS.test(prefix)) return FIELD_ERRORS.prefixCharacters;
    const inner = prefix.replace(/^\/+|\/+$/g, "");
    if (inner && inner.split("/").some((segment) => segment === "")) {
        return FIELD_ERRORS.prefixEmptyFolder;
    }
    if (inner && inner.split("/").some((segment) => segment === "." || segment === "..")) {
        return FIELD_ERRORS.prefixDotFolder;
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
    if (!region.trim()) return FIELD_ERRORS.regionMissing;
    if (allowed.length > 0) {
        return allowed.includes(region.trim()) ? undefined : FIELD_ERRORS.regionNotAllowed;
    }
    return REGION_PATTERN.test(region.trim()) ? undefined : FIELD_ERRORS.regionFormat;
};

export const kmsKeyArnError = (arn: string): string | undefined => {
    if (!arn.trim()) return undefined;
    return KMS_KEY_ARN_PATTERN.test(arn.trim()) ? undefined : FIELD_ERRORS.kmsKeyArnFormat;
};

/**
 * Which fallback database rules of the API a form applies. `register`: a new registration has no
 * database yet, so its fallback is the base name of a new one (at most FALLBACK_NEW_DATABASE_BASE_MAX
 * characters). `fallbackHidden`: the API did not name the registration's fallback database to this role
 * (`defaultSyncDatabaseId` null), so an edit may leave the field empty and the stored one stays.
 */
export interface FallbackDatabaseRules {
    register?: boolean;
    fallbackHidden?: boolean;
}

export const databaseIdError = (
    databaseId: string,
    rules: FallbackDatabaseRules = {}
): string | undefined => {
    const id = databaseId.trim();
    if (!id) return rules.fallbackHidden ? undefined : FIELD_ERRORS.databaseIdMissing();
    if (!DATABASE_ID_PATTERN.test(id)) return FIELD_ERRORS.databaseIdFormat;
    if (rules.register && id.length > FALLBACK_NEW_DATABASE_BASE_MAX) {
        return FIELD_ERRORS.fallbackNewNameTooLong();
    }
    return undefined;
};

// The characters the API refuses in a description (backend models/buckets.py): C0, DEL and C1.
// eslint-disable-next-line no-control-regex
const DESCRIPTION_CONTROL_CHARACTERS = /[\u0000-\u001f\u007f-\u009f]/;

export const descriptionError = (description: string): string | undefined => {
    const text = description.trim();
    if (text.length > MAX_DESCRIPTION_LENGTH) return FIELD_ERRORS.descriptionTooLong;
    if (DESCRIPTION_CONTROL_CHARACTERS.test(text)) return FIELD_ERRORS.descriptionControlCharacters;
    return undefined;
};

/** A check's name as the report shows it; an id the page does not know is shown as it is. */
export const checkLabel = (check: string): string => CHECK_LABELS[check] ?? check;

/** What a check verifies and what the bucket needs to pass it, or null for an id the page does not know. */
export const checkHelp = (check: string): { checks: string; toPass: string } | null =>
    Object.prototype.hasOwnProperty.call(CHECK_HELP, check) ? CHECK_HELP[check] : null;

export const checkResultDisplay = (result: string): { label: string; tone: BucketTone } =>
    CHECK_RESULT_DISPLAY[result] ?? { label: result, tone: "info" };

/**
 * A check's result as the page reads it: `notRun` for a check that did not run, also when a server from
 * before that value answers it as `fail` with the fixed not-run reason; else the API's result.
 */
export const checkResult = (check: Pick<BucketValidationCheck, "result" | "reason">): string =>
    check.result === CHECK_RESULT_FAIL && check.reason === CHECK_NOT_RUN_REASON
        ? CHECK_RESULT_NOT_RUN
        : check.result;

/** The checks of a run that failed: only `fail`; a check that did not run is no failure. */
export const failedChecks = (
    validation: Pick<BucketValidation, "checks"> | null | undefined
): BucketValidationCheck[] =>
    (validation?.checks ?? []).filter((check) => checkResult(check) === CHECK_RESULT_FAIL);

/** The checks of a run that did not run because an earlier one failed. */
export const notRunChecks = (
    validation: Pick<BucketValidation, "checks"> | null | undefined
): BucketValidationCheck[] =>
    (validation?.checks ?? []).filter((check) => checkResult(check) === CHECK_RESULT_NOT_RUN);

/**
 * Why the register wizard's Enable is greyed by the registration's latest validation run as the API
 * answered it: none passed for the current settings (none ran, it failed, is going, or the settings
 * changed after it). The API decides the enable either way (its 24-hour window included) and its refusal
 * is shown as it answers.
 */
export const enableValidationReason = (
    validation: Pick<BucketValidation, "state" | "current"> | null | undefined
): string | undefined =>
    validation?.state === RUN_STATE_PASSED && validation.current !== false
        ? undefined
        : STATE_REASONS.validateFirst;

/** Whether the validation the API answered is the finished result of the run `runId`. */
export const runFinished = (
    validation: BucketValidation | null | undefined,
    runId: string
): boolean => !!validation && validation.runId === runId && validation.state !== RUN_STATE_RUNNING;

/**
 * Whether the registration now holds another run than `runId`: a newer request replaced it, and the
 * API does not write the older run's result.
 */
export const runReplaced = (
    validation: BucketValidation | null | undefined,
    runId: string
): boolean => !!validation && !!validation.runId && validation.runId !== runId;

// ----- The settings register and edit both set -----

/** The settings of a run-time registration that register and edit both set. */
export interface BucketSettings {
    defaultSyncDatabaseId: string;
    bucketKmsKeyArn: string;
    autoCreateAssets: boolean;
    autoCreateDatabases: boolean;
    tagSyncedObjects: boolean;
    description: string;
}

export const EMPTY_SETTINGS: BucketSettings = {
    defaultSyncDatabaseId: "",
    bucketKmsKeyArn: "",
    autoCreateAssets: true,
    autoCreateDatabases: false,
    tagSyncedObjects: true,
    description: "",
};

/** The first inline error of the settings, or undefined when the form may be sent. */
export const settingsError = (
    settings: BucketSettings,
    rules: FallbackDatabaseRules = {}
): string | undefined =>
    databaseIdError(settings.defaultSyncDatabaseId, rules) ||
    kmsKeyArnError(settings.bucketKmsKeyArn) ||
    descriptionError(settings.description);

/** Whether a layout offers database auto-create: only `{databaseId}/{assetId}` (or the default). */
export const layoutAllowsDatabaseCreate = (layout: string | null | undefined): boolean =>
    layout === null || layout === undefined || layout === LAYOUT_DATABASE_ASSET;

export const settingsOf = (bucket: BucketRegistration): BucketSettings => ({
    defaultSyncDatabaseId: bucket.defaultSyncDatabaseId ?? "",
    bucketKmsKeyArn: bucket.bucketKmsKeyArn ?? "",
    autoCreateAssets: bucket.autoCreateAssets ?? true,
    autoCreateDatabases: bucket.autoCreateDatabases ?? false,
    tagSyncedObjects: bucket.tagSyncedObjects ?? true,
    description: bucket.description ?? "",
});

/** The fields `PUT /buckets/{bucketId}` is sent: only those that changed. */
export const changedSettings = (
    before: BucketSettings,
    after: BucketSettings
): Record<string, string | boolean> => {
    const changes: Record<string, string | boolean> = {};
    if (after.defaultSyncDatabaseId.trim() !== before.defaultSyncDatabaseId) {
        changes.defaultSyncDatabaseId = after.defaultSyncDatabaseId.trim();
    }
    // An empty key removes the stored one.
    if (after.bucketKmsKeyArn.trim() !== before.bucketKmsKeyArn) {
        changes.bucketKmsKeyArn = after.bucketKmsKeyArn.trim();
    }
    (["autoCreateAssets", "autoCreateDatabases", "tagSyncedObjects"] as const).forEach((field) => {
        if (after[field] !== before[field]) changes[field] = after[field];
    });
    if (after.description.trim() !== before.description) {
        changes.description = after.description.trim();
    }
    return changes;
};

// ----- The register wizard's details -----

/** One run of a step text: plain words, or an AWS CLI command to set as code. */
export interface StepSegment {
    text: string;
    command: boolean;
}

/**
 * The AWS CLI commands in a step text the API words (`aws s3api ...`, `aws kms ...`): a command runs
 * from `aws ` to the end of the text, a ` (` that starts a remark, or a `. ` or final `.` that ends
 * the sentence. The page splits the API's text only to set the commands as code; it changes no word.
 */
const STEP_COMMAND = /\baws [a-z0-9-]+ .*?(?=\s\(|\.\s|\.$|$)/g;

export const stepSegments = (step: string): StepSegment[] => {
    const segments: StepSegment[] = [];
    let at = 0;
    for (const match of Array.from(step.matchAll(STEP_COMMAND))) {
        const start = match.index ?? 0;
        if (!match[0]) continue;
        if (start > at) segments.push({ text: step.slice(at, start), command: false });
        segments.push({ text: match[0], command: true });
        at = start + match[0].length;
    }
    if (at < step.length) segments.push({ text: step.slice(at), command: false });
    return segments;
};

/** The layout choice: the default lets a location registered before keep its stored layout. */
export type LayoutChoice =
    | typeof LAYOUT_DEFAULT_CHOICE
    | typeof LAYOUT_DATABASE_ASSET
    | typeof LAYOUT_ASSET;

export interface RegisterDetails {
    bucketName: string;
    baseAssetsPrefix: string;
    bucketRegion: string;
    layout: LayoutChoice;
    settings: BucketSettings;
}

export const EMPTY_DETAILS: RegisterDetails = {
    bucketName: "",
    baseAssetsPrefix: "/",
    bucketRegion: "",
    layout: LAYOUT_DEFAULT_CHOICE,
    settings: EMPTY_SETTINGS,
};

/** The layout the details send, or null for the default choice. */
export const chosenLayout = (details: { layout: LayoutChoice }): string | null =>
    details.layout === LAYOUT_DEFAULT_CHOICE ? null : details.layout;

/** The first inline error of the details step, or undefined. `regions`: the deployment's Regions. */
export const detailsError = (
    details: RegisterDetails,
    regions: readonly string[] = []
): string | undefined =>
    bucketNameError(details.bucketName) ||
    prefixError(details.baseAssetsPrefix) ||
    regionError(details.bucketRegion, regions) ||
    settingsError(details.settings, { register: true });

/** How many fields of the details step have an inline error (the wizard's summary after Next). */
export const detailsErrorCount = (
    details: RegisterDetails,
    regions: readonly string[] = []
): number =>
    [
        bucketNameError(details.bucketName),
        prefixError(details.baseAssetsPrefix),
        regionError(details.bucketRegion, regions),
        databaseIdError(details.settings.defaultSyncDatabaseId, { register: true }),
        kmsKeyArnError(details.settings.bucketKmsKeyArn),
        descriptionError(details.settings.description),
    ].filter(Boolean).length;

/** The `POST /buckets/register` body; optional fields that are empty are left out. */
export const registerBody = (details: RegisterDetails): Record<string, unknown> => {
    const { settings } = details;
    const layout = chosenLayout(details);
    const body: Record<string, unknown> = {
        bucketName: details.bucketName.trim(),
        baseAssetsPrefix: details.baseAssetsPrefix.trim() || "/",
        bucketRegion: details.bucketRegion.trim(),
        defaultSyncDatabaseId: settings.defaultSyncDatabaseId.trim(),
        autoCreateAssets: settings.autoCreateAssets,
        // Database auto-create exists only with the {databaseId}/{assetId} layout (the default one).
        autoCreateDatabases: layoutAllowsDatabaseCreate(layout) && settings.autoCreateDatabases,
        tagSyncedObjects: settings.tagSyncedObjects,
    };
    if (layout) body.assetLayout = layout;
    if (settings.bucketKmsKeyArn.trim()) body.bucketKmsKeyArn = settings.bucketKmsKeyArn.trim();
    if (settings.description.trim()) body.description = settings.description.trim();
    return body;
};
