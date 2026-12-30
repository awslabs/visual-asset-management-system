/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every fixed value of the Bucket Management feature (#1735) in one place: the route, the limits, the
 * values the API answers, the labels the page shows for them and every user-visible text. Components
 * and the rules module read them from here, so no check id, status, label or message is repeated as a
 * literal elsewhere. A text that names an asset or a database is a function, so it reads `Synonyms`
 * as the page renders it; API payload values stay plain strings.
 */

import Synonyms from "../../synonyms";
import { featuresEnabled } from "../../common/constants/featuresEnabled";

// ----- Route, switch and limits -----

/** The page's route (HashRouter path) and its navigation href. */
export const BUCKETS_ROUTE = "/buckets";
/** The query parameter that opens the register wizard (`#/buckets/?register=1`). */
export const REGISTER_PARAM = "register";
export const REGISTER_PARAM_ON = "1";

export const BUCKET_MANAGEMENT_TITLE = "Bucket Management";

/** The feature switch every run-time registration action carries. */
export const RUNTIME_BUCKETS_FEATURE = featuresEnabled.RUNTIMEBUCKETS;

/** Rows per page of `GET /buckets?showInactive=true`; the server pages the list. */
export const BUCKET_LISTING_PAGE_SIZE = 100;

/** How often the report is read again while a run is going, and for how long at most. */
export const VALIDATION_POLL_INTERVAL_MS = 5000;
export const VALIDATION_POLL_LIMIT_MS = 4 * 60 * 1000;
/**
 * The status the API answers a validation start with when the registration's state does not take it
 * (a run already going, a disconnected registration); the page then reads the registration again.
 */
export const VALIDATION_START_CONFLICT_STATUS = 409;

/** How long a passed validation run counts for an enable, as the API decides it. */
export const ENABLE_VALIDATION_WINDOW_HOURS = 24;

/** The bucket policy size limit as the page names it; the byte counts come from the API. */
export const BUCKET_POLICY_SIZE_LIMIT_TEXT = "20 KB";

export const MAX_PREFIX_LENGTH = 256;
export const MAX_DESCRIPTION_LENGTH = 256;
// The longest name of a new fallback database: bucket sync creates it as <name>-<8 hex characters>, and a
// database ID has at most 63 characters (backend handlers/buckets/bucketService.py
// FALLBACK_NEW_DATABASE_BASE_MAX). A new registration has no database yet, so its fallback is always new.
export const FALLBACK_NEW_DATABASE_BASE_MAX = 63 - "-12345678".length;

/**
 * Below this width of the page's content (px), the list shows one card per registration instead of
 * the table; the side navigation narrows the content (a 1280 px laptop with it open leaves about
 * 960 px, a 1440 px one about 1,120 px), so the table shows there as the Pipelines and Executions
 * tables do. The compact table needs about 910 px.
 */
export const BUCKET_CARD_LAYOUT_BELOW_PX = 920;

/**
 * Below this content width (px) the table leaves out its lower-priority columns (Source, Settings and
 * History) and shows their values in the row's Bucket cell, so it never scrolls sideways; from it the
 * table has every column. The nine columns need about 1,400 px at their narrowest (their minimum
 * widths; the layout, the status pills and the settings chips keep to one line); the six of the
 * compact table about 910 px.
 */
export const BUCKET_COMPACT_TABLE_BELOW_PX = 1440;

/** From this card width (px) a card lays its four values out in one row; below it in two. */
export const BUCKET_CARD_FOUR_COLUMNS_FROM_PX = 720;

/** How long a copy button says "Copied". */
export const COPIED_NOTICE_MS = 2000;

/** The setup guide the access policy panel points to: External Amazon S3 bucket setup in the docs. */
export const EXTERNAL_BUCKET_SETUP_DOCS =
    "https://awslabs.github.io/visual-asset-management-system/deployment/external-s3-setup";
export const EXTERNAL_BUCKET_SETUP_POLICY_ANCHOR = "#the-generated-access-policy";

// ----- API routes the actions call (the route listing decides each) -----

export const BUCKET_REGISTER_ROUTE = "/buckets/register";
export const BUCKET_ITEM_ROUTE = "/buckets/{bucketId}";
export const BUCKET_VALIDATE_ROUTE = "/buckets/{bucketId}/validate";
export const BUCKET_ACCESS_POLICY_ROUTE = "/buckets/{bucketId}/accessPolicy";

// ----- Values the API answers (and accepts) -----

export const SOURCE_STATIC = "static";
export const SOURCE_RUNTIME = "runtime";

export const STATUS_ACTIVE = "active";
export const STATUS_PENDING = "pending";
export const STATUS_DISABLED = "disabled";
export const STATUS_DISCONNECTED = "disconnected";
/** A history entry's state label, `<source>:<state>` (the API's `transitions`). */
export const transitionLabel = (source: string, state: string) => `${source}:${state}`;
/** The `from` of the history entry that created a row (there was no row before). */
export const TRANSITION_FROM_NONE = "none";
/** The `by` of a history entry a deployment made (a route records the caller's user id). */
export const TRANSITION_BY_DEPLOYMENT = "deployment";
export const STATUS_FILTER_VALUES = [
    STATUS_ACTIVE,
    STATUS_PENDING,
    STATUS_DISABLED,
    STATUS_DISCONNECTED,
];

/** The placeholders of the two layouts; a layout resolved for one database keeps `{assetId}`. */
export const LAYOUT_DATABASE_ID_PLACEHOLDER = "{databaseId}";
export const LAYOUT_ASSET_ID_PLACEHOLDER = "{assetId}";
export const LAYOUT_DATABASE_ASSET = `${LAYOUT_DATABASE_ID_PLACEHOLDER}/${LAYOUT_ASSET_ID_PLACEHOLDER}`;
export const LAYOUT_ASSET = LAYOUT_ASSET_ID_PLACEHOLDER;
/** The wizard's layout choice that sends no `assetLayout`, so a revive keeps its stored one. */
export const LAYOUT_DEFAULT_CHOICE = "default";

export const DELETE_ACTION_REMOVE = "remove";
export const DELETE_ACTION_DISCONNECT = "disconnect";
export const DELETE_RESULT_REMOVED = "removed";
export const DELETE_RESULT_DISCONNECTED = "disconnected";

export const RUN_STATE_RUNNING = "running";
export const RUN_STATE_PASSED = "passed";
export const RUN_STATE_FAILED = "failed";

export const CHECK_RESULT_PASS = "pass";
export const CHECK_RESULT_FAIL = "fail";
export const CHECK_RESULT_WARN = "warn";
/** A check that did not run because an earlier check failed; only `fail` fails a run. */
export const CHECK_RESULT_NOT_RUN = "notRun";
/**
 * The fixed reason of a check that did not run. A server from before `notRun` answers such a check as
 * `fail` with this reason, which the page reads as not run too.
 */
export const CHECK_NOT_RUN_REASON = "Not run because an earlier check failed";

/** The keys of a row's `permissions` object, as the API answers them per row. */
export const PERMISSION_UPDATE = "update";
export const PERMISSION_VALIDATE = "validate";
export const PERMISSION_ACCESS_POLICY = "accessPolicy";
export const PERMISSION_DELETE = "delete";
export const PERMISSION_REGISTER = "register";

// ----- Labels the page shows for those values -----

/** The tone a status or result is shown with. */
export type BucketTone =
    | "success"
    | "pending"
    | "stopped"
    | "warning"
    | "error"
    | "info"
    | "running";

export const SOURCE_LABELS: Record<string, string> = {
    [SOURCE_STATIC]: "Deployment configuration",
    [SOURCE_RUNTIME]: "Added at run time",
};

export const STATUS_DISPLAY: Record<string, { label: string; tone: BucketTone }> = {
    [STATUS_ACTIVE]: { label: "Active", tone: "success" },
    [STATUS_PENDING]: { label: "Pending", tone: "pending" },
    [STATUS_DISABLED]: { label: "Disabled", tone: "stopped" },
    [STATUS_DISCONNECTED]: { label: "Disconnected", tone: "warning" },
};

/** The validation checks the API runs, by id, as the report names them. */
export const CHECK_LABELS: Record<string, string> = {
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
    // The one check of a run that stopped on an unexpected error.
    run: "Validation run",
};

/**
 * What each check of `CHECK_LABELS` verifies and what the bucket needs to pass it, shown in the report's
 * information control beside the check's name. Each is read from what the check does (backend
 * handlers/buckets/bucketValidation.py; `start` from bucketService.py); the external bucket guide's check
 * table says the same at more length, and the CLI prints the same `toPass` under a failed or warned check
 * (tools/VamsCLI/vamscli/constants.py BUCKET_CHECK_TO_PASS). `constants.checkHelp.test.ts` holds one entry
 * to every check id the backend defines.
 */
export const CHECK_HELP: Record<string, { checks: string; toPass: string }> = {
    start: {
        checks: "Whether VAMS could start the validation function for this run.",
        toPass: "Run the validation again. The bucket was not checked.",
    },
    ownerAndRegion: {
        checks: "The bucket exists, belongs to the AWS account VAMS is deployed in (every Amazon S3 call of the run names that account as the bucket owner) and is in the Region the registration names.",
        toPass: "Register a bucket of the deployment's account with its real Region, and apply the registration's access policy: its VamsValidationInspect statement lets VAMS read the bucket's settings. A bucket of another account cannot be registered at run time; add it to the deployment configuration.",
    },
    versioning: {
        checks: "Versioning is enabled on the bucket. Suspended versioning does not pass.",
        toPass: "Turn on Bucket Versioning in the bucket's Properties in the Amazon S3 console.",
    },
    encryption: {
        checks: "The bucket has default encryption. When the registration names a KMS key, the default is SSE-KMS with that key; a customer managed key the registration does not name fails.",
        toPass: "Set Default encryption in the bucket's Properties. For a customer managed KMS key, enter its ARN as the registration's KMS key (Edit settings, or vamscli bucket update --bucket-kms-key-arn) and add the access policy's key-policy statements to the key's policy.",
    },
    notPublic: {
        checks: "Amazon S3 does not rate the bucket policy as public.",
        toPass: "Remove the bucket policy statements that allow every principal without a narrowing condition, and keep Block Public Access on in the bucket's Permissions.",
    },
    layout: {
        checks: "For a registration made without an explicit layout, the prefix holds no files, older versions or delete markers yet. A registration given a layout, brought back, or enabled before passes.",
        toPass: "Register an empty prefix. For a prefix that already holds files, delete this registration and register it again with the files' layout given explicitly (vamscli bucket register --asset-layout). Listing the prefix needs the access policy's VamsList statement.",
    },
    probeReadWrite: {
        checks: "VAMS writes a small test object under .vams-validation/ in the prefix, reads it back, lists it and removes every version of it, also when a later check fails. Nothing is written when the bucket has an Object Lock default retention.",
        toPass: "Apply the registration's access policy: VamsWriteObjects, VamsReadObjects and VamsList in the bucket policy, and VamsKeyWrite and VamsKeyRead in the key policy of a customer managed key. A bucket with an Object Lock default retention cannot be registered at run time.",
    },
    prefixScope: {
        checks: "VAMS is refused when it lists keys outside the registered prefix. A registration of the whole bucket passes.",
        toPass: "Allow listing only under the registered prefix, as the access policy's VamsList statement does, and remove any broader list permission the deployment's roles get from the bucket policy.",
    },
    canaryDenied: {
        checks: "A role of this account with no permissions and none of the deployment's access tags is refused when it reads the test object or writes a key beside it.",
        toPass: "Remove bucket policy and key policy statements that allow every principal of the account. Grant access by the deployment's access tags, as the access policy does.",
    },
    events: {
        checks: "Amazon EventBridge notifications are on for the bucket, and a test object's Object Created event reaches VAMS within 90 seconds.",
        toPass: "Turn on Amazon EventBridge in the bucket's Properties, Event notifications. For a bucket in another Region, that Region must be listed in the deployment's app.assetBuckets.runtimeRegistration.regions.",
    },
    cors: {
        checks: "A CORS rule allows the VAMS web app's origin for GET, PUT and HEAD and exposes the ETag header. A deployment without a web app passes; a rule for every origin is a warning.",
        toPass: "Add the CORS rule of the external bucket setup guide in the bucket's Permissions, Cross-origin resource sharing (CORS), with the web app's address as an allowed origin.",
    },
    location: {
        checks: "No other registration overlaps this bucket and prefix, the location is not in the deployment configuration, and the bucket is not one VAMS keeps its own data in.",
        toPass: "Register a prefix that does not overlap another registration of the bucket, or another bucket. A location in the deployment configuration is managed there.",
    },
    accessLogging: {
        checks: "Advisory: server access logging is on for the bucket. A warning does not fail the run.",
        toPass: "Turn on Server access logging in the bucket's Properties.",
    },
    bucketPolicy: {
        checks: "Advisory: the bucket policy holds every statement VAMS generates for this registration, their IDs aside. A warning does not fail the run.",
        toPass: "Apply the registration's access policy as generated (Access policy in Bucket Management, or vamscli bucket access-policy).",
    },
    run: {
        checks: "Shown alone when the validation stopped on an unexpected error before it finished its checks.",
        toPass: "Run the validation again.",
    },
};

export const CHECK_RESULT_DISPLAY: Record<string, { label: string; tone: BucketTone }> = {
    [CHECK_RESULT_PASS]: { label: "Passed", tone: "success" },
    [CHECK_RESULT_FAIL]: { label: "Failed", tone: "error" },
    [CHECK_RESULT_WARN]: { label: "Warning", tone: "warning" },
    [CHECK_RESULT_NOT_RUN]: { label: "Not run", tone: "info" },
};

export const RUN_STATE_DISPLAY: Record<string, { label: string; tone: BucketTone }> = {
    [RUN_STATE_RUNNING]: { label: "Running", tone: "running" },
    [RUN_STATE_PASSED]: { label: "Passed", tone: "success" },
    [RUN_STATE_FAILED]: { label: "Failed", tone: "error" },
};

// ----- Actions -----

export const ACTION_LABELS = {
    register: "Register bucket",
    edit: "Edit settings",
    validate: "Validate",
    policy: "Access policy",
    enable: "Enable",
    disable: "Disable",
    delete: "Delete",
} as const;

export const DENIED_REASONS = {
    register: "Your role does not allow registering buckets.",
    change: "Your role does not allow changing buckets.",
    validate: "Your role does not allow validating buckets.",
    accessPolicy: "Your role does not allow reading a bucket's access policy.",
    delete: "Your role does not allow deleting buckets.",
} as const;

/** Why the row's state does not take an action, as the API would refuse it (409). */
export const STATE_REASONS = {
    disconnected:
        "This registration was deleted. Register the same bucket and prefix again to bring it back.",
    alreadyEnabled: "The bucket is already enabled.",
    onlyEnabledDisables: "Only an enabled bucket can be disabled.",
    disableBeforeDelete: "Disable the bucket before you delete it.",
    // The registration's latest validation run, as the API answered it, did not pass for its current
    // settings, so the API would refuse an enable (409).
    validateFirst: "Run a validation that passes first.",
} as const;

// ----- Inline field checks (they mirror the API's input rules; the API checks again) -----

export const FIELD_ERRORS = {
    bucketNameMissing: "Enter the bucket name.",
    bucketNameFormat:
        "3-63 lower-case letters, digits and hyphens, starting and ending with a letter or digit (no dots).",
    prefixTooLong: `At most ${MAX_PREFIX_LENGTH} characters.`,
    prefixCharacters: "Letters, digits and / ! - _ . ' ( ) only.",
    prefixEmptyFolder: "No empty folder (//).",
    prefixDotFolder: "No . or .. folder.",
    regionMissing: "Enter the bucket's AWS Region.",
    regionNotAllowed: "Choose one of the Regions this deployment allows for run-time buckets.",
    regionFormat: "An AWS Region name, such as us-east-1.",
    kmsKeyArnFormat: "A KMS key ARN (arn:<partition>:kms:<Region>:<account>:key/<key id>).",
    databaseIdMissing: () => `Choose the fallback ${Synonyms.database}.`,
    databaseIdFormat: "3-63 letters, digits, - and _.",
    fallbackNewNameTooLong: () =>
        `At most ${FALLBACK_NEW_DATABASE_BASE_MAX} characters: bucket sync adds -<8 hex characters> to the name of the new ${Synonyms.database}.`,
    descriptionTooLong: `At most ${MAX_DESCRIPTION_LENGTH} characters.`,
    descriptionControlCharacters: "No line breaks, tabs or other control characters.",
};

// ----- History line -----

/** The word between a history step and its date ("enabled on 2027-01-06"). */
const HISTORY_DATE_WORD = "on";
export const HISTORY_TEXT = {
    // When a deployment created a configuration row (rows an earlier version created record no date).
    addedByDeployment: "added by the deployment",
    // When a row now in the configuration was registered at run time: its source does not say it.
    registeredAtRunTime: "added at run time",
    // When a run-time row was registered: its source already says "Added at run time", so the history
    // does not repeat it.
    registered: "registered",
    // A registration of a location that was deleted or left the configuration, registered again (the
    // word the revive toast uses).
    revived: "brought back at run time",
    activated: "enabled",
    adopted: "adopted by the deployment",
    retiredConfiguration: "removed from the deployment configuration",
    // A configuration row a later deployment (or the rollback of the one that removed it) named again.
    addedAgainByDeployment: "added again by the deployment",
    // A registration adopted by a deployment whose rollback gave it back to run time.
    adoptionRolledBack: "returned to run time by a rollback",
    retiredRuntime: "deleted",
    dateWord: HISTORY_DATE_WORD,
    on: (event: string, day: string) => `${event} ${HISTORY_DATE_WORD} ${day}`,
};

// ----- Page texts -----

/** A value the API left empty, in a table cell or a summary. */
export const EMPTY_VALUE = "-";

export const PAGE_TEXT = {
    description: () => `The Amazon S3 buckets and prefixes VAMS keeps ${Synonyms.assets} in.`,
    readOnly:
        "Run-time bucket registration is not turned on for this deployment, so buckets are listed read-only.",
    configurationRow: "Defined in the deployment configuration",
    // A configuration row a deployment removed (Disconnected): how to bring it back, as a deleted run-time
    // row's reason says it (STATE_REASONS.disconnected). Its history line says when it was removed, so this
    // does not repeat it.
    configurationRowRemoved:
        "To bring it back, register the same bucket and prefix at run time, or add it to the deployment configuration again.",
    searchLabel: "Search buckets",
    searchPlaceholder: "Search buckets",
    refreshLabel: "Refresh buckets",
    sourceFilterLabel: "Source",
    statusFilterLabel: "Status",
    clearFilters: "Clear filters",
    loading: "Loading buckets...",
    loadFailureWhat: "the buckets",
    retry: "Retry",
    emptyTitle: "No buckets",
    emptyBody: "No bucket registration is visible to your role.",
    noMatchTitle: "No matches",
    noMatchBody: "No bucket loaded so far matches the search and filters.",
    noMatchLoadMore: "Load more to keep looking.",
    tableLabel: "Buckets",
    cardListLabel: "Buckets",
    // The counter after the page title, as a Cloudscape Header counter shows it on the other list
    // pages: `(14)`, `(3/14)` while a search or filter hides some rows, and `+` after the loaded
    // number while more pages remain (the Audit Logs and asset history lists).
    counter: (shown: number, loaded: number, filtered: boolean, more: boolean) => {
        const total = `${loaded}${more ? "+" : ""}`;
        return filtered && shown !== loaded ? `(${shown}/${total})` : `(${total})`;
    },
    // The same count in words, for the polite status screen readers hear when it changes.
    countAnnouncement: (shown: number, loaded: number, filtered: boolean, more: boolean) => {
        const noun = (n: number) => (n === 1 ? "bucket" : "buckets");
        const base = filtered
            ? `${shown} of ${loaded} ${noun(loaded)} match`
            : `${loaded} ${noun(loaded)}`;
        return more ? `${base} (more to load)` : base;
    },
    filtersCoverLoaded: "The search, filters and column sorting cover the buckets loaded so far.",
    sortScopeNote: (loaded: number) =>
        `Sorted within the ${loaded} buckets loaded so far. Load more to sort over the rest.`,
    loadMore: "Load more",
    loadingMore: "Loading more...",
    duplicateOf: (location: string) => `Second record of ${location}`,
    actionsFor: (location: string) => `Actions for ${location}`,
};

export const COLUMN_TEXT = {
    bucket: "Bucket",
    region: "Region",
    source: "Source",
    status: "Status",
    layout: "Layout",
    fallbackDatabase: () => `Fallback ${Synonyms.database}`,
    settings: "Settings",
    history: "History",
    actions: "Actions",
};

/** The settings chips a row shows. */
export const CHIP_TEXT = {
    vamsDefault: "VAMS default",
    accelerated: "Accelerated",
    kmsKey: (keyId: string) => `KMS key ${keyId}`,
};

// ----- Dialogs -----

export const DIALOG_TEXT = {
    cancel: "Cancel",
    close: "Close",
    editTitle: (location: string) => `Edit settings of ${location}`,
    editIntro: "The bucket name, prefix, Region and layout do not change.",
    save: "Save",
    saving: "Saving...",
    nothingChanged: "Nothing changed.",
    deleteTitle: (location: string) => `Delete ${location}`,
    deleteDisconnects: () =>
        `This registration was enabled before, so it is disconnected, not removed: it keeps its ID, and its ${Synonyms.databases} and ${Synonyms.assets} stay but cannot read or write files until the same bucket and prefix are registered again. Nothing in Amazon S3 changes.`,
    deleteRemoves:
        "This registration was never enabled, so it is removed. Nothing in Amazon S3 changes.",
    deleteEither:
        "A registration that was never enabled is removed; one that was enabled before is disconnected and keeps its ID. Nothing in Amazon S3 changes.",
    deletePolicyNote: "The bucket policy statements you added for VAMS stay until you remove them.",
    deleteConfirmLabel: (bucketName: string) => `Type ${bucketName} to confirm`,
    typeToConfirm: "Type the bucket name to confirm.",
    delete: "Delete",
    deleting: "Deleting...",
    disableTitle: (location: string) => `Disable ${location}`,
    disableBody: () =>
        `VAMS stops using the bucket: its ${Synonyms.assets} cannot read or write files, and no ${Synonyms.database} can be put on it until it is enabled again. The bucket's access for VAMS stays until you remove the bucket policy statements.`,
    disableFilesNote: () =>
        `Files written to the bucket while it is disabled are not added to VAMS and stay in the bucket; enabling it again does not add them. A file written into an existing ${Synonyms.asset}'s folder shows in that ${Synonyms.asset}'s file list once the bucket is enabled again, without metadata or a search entry.`,
    disable: "Disable",
    disabling: "Disabling...",
    enableTitle: (location: string) => `Enable ${location}`,
    enableBody: () =>
        `Enabling needs a validation run of the current settings that passed in the last ${ENABLE_VALIDATION_WINDOW_HOURS} hours. Once enabled, ${Synonyms.databases} can be put on the bucket and files written to it directly are synced.`,
    enable: "Enable",
    enabling: "Enabling...",
    /** While the dialog reads the registration's latest validation run. */
    enableChecking: "Checking the latest validation run.",
    /** The latest run did not pass for the current settings, as the API answered it. */
    enableNotValidated:
        "The latest validation run of this bucket did not pass for its current settings. Run Validate from the bucket's actions, fix every failed check, then enable it.",
    validateTitle: (location: string) => `Validate ${location}`,
    policyTitle: (location: string) => `Access policy of ${location}`,
};

// ----- Settings fields -----

export const SETTINGS_TEXT = {
    fallbackDatabase: () => `Fallback ${Synonyms.database}`,
    // The rule the register and update routes apply: a database on this registration, or the base name
    // of the one bucket sync creates on it; a database on another bucket is refused.
    fallbackDatabaseRegisterDescription: () =>
        `Where bucket sync puts a file written directly to the bucket when its folder names no ${Synonyms.database} it can use: a new ${Synonyms.database} it creates on this bucket, named <name>-<8 hex characters>. Enter the name to start from; a ${Synonyms.database} on another bucket is refused.`,
    fallbackDatabaseEditDescription: () =>
        `Where bucket sync puts a file written directly to the bucket when its folder names no ${Synonyms.database} it can use: a ${Synonyms.database} on this bucket, or for any other name a new ${Synonyms.database} it creates on this bucket, named <name>-<8 hex characters>. A ${Synonyms.database} on another bucket is refused.`,
    // The API names a registration's fallback database only to a role that may read that database; the
    // edit form then shows the field empty and keeps the stored one unless a new name is typed.
    fallbackDatabaseHiddenDescription: () =>
        `Your role cannot read this registration's fallback ${Synonyms.database}, so it is not shown. Leave the field empty to keep it, or enter a ${Synonyms.database} on this bucket or a name for a new one.`,
    fallbackDatabasePlaceholder: () => `${Synonyms.Database} ID`,
    fallbackDatabaseSuggestions: () => `${Synonyms.Databases} on this bucket your role can list`,
    kmsKey: "KMS key ARN - optional",
    kmsKeyRegisterDescription:
        "The customer managed key the bucket encrypts with: a key of this account in the bucket's Region. When the bucket's default encryption uses one, name it here, so the access setup includes its key-policy statements; validation fails otherwise. Leave empty for SSE-S3.",
    kmsKeyEditDescription:
        "The customer managed key the bucket encrypts with; when its default encryption uses one, name it here. A changed key sets the bucket back to pending until it passes validation again; clear the field to remove the key.",
    directWrites: "Direct writes",
    autoCreateAssets: () => `Create ${Synonyms.assets} for new folders`,
    autoCreateDatabases: () =>
        `Create a ${Synonyms.database} when a folder names one that does not exist`,
    autoCreateDatabasesLayoutOnly: `Only with the ${LAYOUT_DATABASE_ASSET} layout.`,
    tagSyncedObjects: () =>
        `Tag each synced file version with its ${Synonyms.database} and ${Synonyms.asset}`,
    description: "Description - optional",
    descriptionConstraint: `At most ${MAX_DESCRIPTION_LENGTH} characters.`,
};

/**
 * The information controls beside the direct-write settings, the layout choice and the fallback
 * database: what bucket sync (backend handlers/indexing/sqsBucketSync.py) does with a file written straight
 * to the bucket with the setting on and with it off, with an example key in the registration's layout
 * (relative to the prefix). The external bucket guide, the CLI option help and the API docs say the same.
 */
const EXAMPLE_DATABASE = "survey";
const EXAMPLE_ASSET = "site-17";
const EXAMPLE_FILE = "scan.e57";
/** The example key of a layout, relative to the prefix (`null` is the default layout). */
export const exampleKey = (layout: string | null | undefined): string =>
    layout === LAYOUT_ASSET
        ? `${EXAMPLE_ASSET}/${EXAMPLE_FILE}`
        : `${EXAMPLE_DATABASE}/${EXAMPLE_ASSET}/${EXAMPLE_FILE}`;

export const SETTINGS_HELP = {
    /** The accessible name of a setting's information control. */
    label: (name: string) => `About: ${name}`,
    whenOn: "When on:",
    whenOff: "When off:",
    autoCreateAssets: (layout: string | null | undefined) => ({
        on:
            layout === LAYOUT_ASSET
                ? `A file written straight to the bucket into a folder no ${
                      Synonyms.asset
                  } owns creates a new ${
                      Synonyms.asset
                  } named after the folder, and the file is its first file. Example: ${exampleKey(
                      layout
                  )} under the prefix creates the ${
                      Synonyms.asset
                  } ${EXAMPLE_ASSET} in the bucket's one ${Synonyms.database}, or in the fallback ${
                      Synonyms.database
                  } when the bucket has none or more than one.`
                : `A file written straight to the bucket into a folder no ${
                      Synonyms.asset
                  } owns creates a new ${
                      Synonyms.asset
                  } named after the folder, and the file is its first file. Example: ${exampleKey(
                      layout
                  )} under the prefix creates the ${Synonyms.asset} ${EXAMPLE_ASSET} in the ${
                      Synonyms.database
                  } ${EXAMPLE_DATABASE}.`,
        off: `Such a file is not added to VAMS: bucket sync counts it as not attributed and creates nothing. A file written into the folder of an existing ${Synonyms.asset} is synced either way.`,
    }),
    autoCreateDatabases: (layout: string | null | undefined) =>
        layout === LAYOUT_ASSET
            ? {
                  on: `With the ${LAYOUT_ASSET} layout no folder names a ${Synonyms.database}, so this setting does not apply.`,
                  off: `New ${Synonyms.assets} go in the bucket's ${Synonyms.database} or the fallback ${Synonyms.database}.`,
              }
            : {
                  on: `A new ${Synonyms.asset} whose first folder names a ${
                      Synonyms.database
                  } that does not exist creates that ${
                      Synonyms.database
                  } on this bucket first. Example: ${exampleKey(layout)} with no ${
                      Synonyms.database
                  } ${EXAMPLE_DATABASE} creates the ${
                      Synonyms.database
                  } ${EXAMPLE_DATABASE}, then the ${
                      Synonyms.asset
                  } ${EXAMPLE_ASSET} in it. The new ${
                      Synonyms.database
                  } has no permission constraint of its own, so only roles whose constraints already cover its ID reach it. Turning this on needs a role that may create any ${
                      Synonyms.database
                  }, and it applies only while new folders create ${Synonyms.assets}.`,
                  off: `The new ${Synonyms.asset} goes in the fallback ${Synonyms.database} and keeps ${EXAMPLE_DATABASE}/${EXAMPLE_ASSET}/ as its location. Either way, a folder that names a ${Synonyms.database} on another bucket, an archived ${Synonyms.database}, or an ID that is not valid or is reserved is rejected, and nothing is created.`,
              },
    tagSyncedObjects: (layout: string | null | undefined) => ({
        on: `Bucket sync writes the object tags VAMS:databaseId and VAMS:assetId on each file version it adds to ${
            Synonyms.assets
        } (on ${exampleKey(layout)}: ${
            layout === LAYOUT_ASSET ? `the ${Synonyms.database}'s ID` : EXAMPLE_DATABASE
        } and ${EXAMPLE_ASSET}), so Amazon S3 Lifecycle and Replication rules can match them. The file's other tags are kept, a version that already has 10 tags gets none, and tagging adds no file version.`,
        off: "No tags are written; the files are synced the same way. VAMS never reads these tags to decide access or where a file belongs.",
    }),
    layout: () =>
        `${LAYOUT_DATABASE_ASSET}: a file at ${exampleKey(null)} under the prefix belongs to the ${
            Synonyms.asset
        } ${EXAMPLE_ASSET} of the ${Synonyms.database} ${EXAMPLE_DATABASE}, so several ${
            Synonyms.databases
        } can share the bucket. ${LAYOUT_ASSET}: a file at ${exampleKey(
            LAYOUT_ASSET
        )} belongs to the ${Synonyms.asset} ${EXAMPLE_ASSET} of the bucket's ${
            Synonyms.database
        }. A prefix that already holds files fails the Layout check unless the layout is given explicitly: choose ${LAYOUT_ASSET}, or register ${LAYOUT_DATABASE_ASSET} with vamscli bucket register --asset-layout.`,
    fallbackDatabase: () =>
        `Bucket sync puts a new ${Synonyms.asset} here when its folder names no ${
            Synonyms.database
        } it can use: with ${LAYOUT_ASSET}, when the bucket has no ${
            Synonyms.database
        } or more than one; with ${LAYOUT_DATABASE_ASSET}, when the folder names a ${
            Synonyms.database
        } that does not exist and creating ${Synonyms.databases} is off. Example: ${exampleKey(
            null
        )} with no ${Synonyms.database} ${EXAMPLE_DATABASE} becomes the ${
            Synonyms.asset
        } ${EXAMPLE_ASSET} here, kept at ${EXAMPLE_DATABASE}/${EXAMPLE_ASSET}/.`,
};

// ----- Validation report -----

export const VALIDATION_TEXT = {
    heading: "Validation",
    finished: (time: string) => `Finished ${time}.`,
    notFinished: "The run has not finished.",
    none: "No validation has run for this bucket yet.",
    refresh: "Refresh the validation report",
    run: "Run validation",
    running: "Running...",
    stale: "The settings changed after this run. Run the validation again before you enable the bucket.",
    checksRunning: "The checks are running.",
    noChecks: "No checks to show.",
    checksLabel: "Validation checks",
    /** The accessible name of a check's information control. */
    checkHelpLabel: (label: string) => `About the ${label} check`,
    checkHelpChecks: "Checks:",
    checkHelpToPass: "To pass:",
    stillRunning: "The run is still going. Select Refresh to read its result later.",
    runGoing: "A validation run is going. Its result shows here when it ends.",
    replaced: "A newer validation run replaced this one; the report shows the newer run.",
    stepDescription:
        "The run checks the bucket's owner, Region, versioning, encryption, policy, events and CORS. It takes up to about two minutes.",
    timeUtc: (day: string, time: string) => `${day} ${time} UTC`,
    /** The failed checks by name ("1 check failed: Layout"), only `fail`: a check that did not run is none. */
    failedChecks: (labels: readonly string[]) =>
        `${labels.length} ${labels.length === 1 ? "check" : "checks"} failed: ${labels.join(", ")}`,
    /** How many checks did not run because the failed ones failed. */
    notRunChecks: (count: number, failed: number) =>
        `${count} ${count === 1 ? "check" : "checks"} did not run because of ${
            failed === 1 ? "it" : "them"
        }.`,
};

// ----- Access policy panel -----

export const POLICY_TEXT = {
    loading: "Loading the access policy...",
    readFailed: "The access policy could not be read.",
    docsLink: "External Amazon S3 bucket setup",
    docsSuffix: "describes the statements.",
    retry: "Retry",
    bucketPolicyTitle: "Bucket policy",
    bucketPolicyDescription: "Lets this deployment's roles reach the registered bucket and prefix.",
    bucketPolicyIntro: (bucketName: string, statementIdPrefix: string) =>
        `Add these statements to the bucket policy of ${bucketName}. Their IDs start with ${statementIdPrefix}, so you can merge them into an existing policy and find them again.`,
    sizeFits: (size: string, limit: string) =>
        `${size} of ${limit} bytes. A bucket policy holds at most ${BUCKET_POLICY_SIZE_LIMIT_TEXT}, the bucket's other statements included.`,
    sizeTooLarge: (size: string, limit: string) =>
        `These statements are ${size} bytes, more than the bucket policy limit of ${limit} bytes. Ask the deployment administrator to shorten the additional bucket policy statement.`,
    sizeMeterLabel: "Bucket policy size",
    copyBucketPolicy: "Copy bucket policy",
    notesTitle: "Notes",
    keyPolicyTitle: "Key policy",
    keyPolicyDescription: "The bucket encrypts with a customer managed key.",
    keyPolicyIntro:
        "Add these statements to the key policy. Every registration of this deployment on this key uses the same two, so they are already in place when another registration on the key added them. The key needs no IAM grant.",
    copyKeyPolicy: "Copy key policy statements",
    eventBridgeTitle: "Amazon EventBridge notifications",
    eventBridgeDescription:
        "VAMS learns about files written to the bucket from its Amazon EventBridge events.",
    eventBridgeIntro:
        "Add this entry to the bucket's notification configuration, or turn on Amazon EventBridge in the Amazon S3 console (the bucket's Properties tab). Writing the configuration replaces all of it, so keep the entries it already holds.",
    copyEventBridge: "Copy EventBridge entry",
    corsTitle: "CORS rule",
    corsDescription: "The browser uploads and downloads files straight from the bucket.",
    corsIntro:
        "Add this rule to the bucket's CORS rules (Permissions, Cross-origin resource sharing). It allows this web app's origin only.",
    copyCors: "Copy CORS rule",
    copied: "Copied",
    copyFailed: "Could not copy; select the text and copy it",
};

// ----- Register wizard -----

export const WIZARD_TEXT = {
    title: "Register bucket",
    revive: () =>
        `This location was registered before; it keeps its ID, layout and ${Synonyms.assets}`,
    stepDetails: "Details",
    stepAccess: "Access setup",
    stepValidate: "Validate",
    /** The rail's status of the Validate step when it was passed with no validation run (a run that
     * failed or is going shows its state's label). */
    validateNotRun: "Not run",
    stepEnable: "Enable",
    detailsStepDescription: "The bucket, its prefix and Region, and how VAMS uses it.",
    detailsHeading: "Bucket and prefix",
    detailsDescription:
        "A bucket of this account; a bucket of another account goes in the deployment configuration. Next registers it as pending; it is used only once it passes validation and is enabled.",
    settingsHeading: "Settings",
    settingsDescription: "How bucket sync treats files written directly to the bucket.",
    bucketName: "Bucket name",
    prefix: "Prefix",
    prefixDescription:
        "The folder VAMS uses in the bucket; / is the whole bucket. It may not overlap another registration of the bucket.",
    region: "Region",
    regionDescription:
        "The bucket's AWS Region: the deployment Region or one the deployment allows for run-time buckets.",
    regionPlaceholder: "Choose a Region",
    regionTypedPlaceholder: "us-east-1",
    deploymentRegion: (region: string) => `${region} (deployment Region)`,
    layout: "Layout",
    layoutDescription: () =>
        `The folders of new ${Synonyms.assets} under the prefix. It does not change after registration.`,
    // One choice for the recommended layout: it sends no assetLayout, so a location registered before
    // keeps its stored layout and a new one gets {databaseId}/{assetId}.
    layoutDefault: `${LAYOUT_DATABASE_ASSET} (recommended)`,
    layoutDefaultDescription: () =>
        `A folder per ${Synonyms.database}, then per ${Synonyms.asset}. A location registered before keeps its layout.`,
    layoutAssetDescription: () => `A folder per ${Synonyms.asset}.`,
    registeredHeading: "Registered location",
    registeredLocation: "Bucket and prefix",
    registeredId: "Bucket ID",
    registeredStatus: "Status",
    registeredNote:
        "The bucket is registered as pending. Its name, prefix, Region and layout do not change; to use other values, delete this registration from the list and register again.",
    accessDescription: "What the bucket needs before the validation run.",
    enableDescription: () =>
        `Start using the bucket for ${Synonyms.databases} and ${Synonyms.assets}.`,
    enableRequirement: () => DIALOG_TEXT.enableBody(),
    registerFirst: "Register the bucket first.",
    cancel: "Cancel",
    finishLater: "Finish later",
    back: "Back",
    next: "Next",
    /** Announced when Next finds invalid details; focus moves to the first field to fix. */
    fixFields: (count: number) =>
        `${count} ${
            count === 1 ? "field needs" : "fields need"
        } a change before the bucket can be registered.`,
    registering: "Registering...",
    enableBucket: "Enable bucket",
    enabling: "Enabling...",
};

// ----- Toasts (a short outcome header; the entity and the API's message go in the description) -----

export const TOAST_TEXT = {
    registered: "Bucket registered",
    revived: "Bucket registration brought back",
    registerFailed: "Registration failed",
    leftPending: "Bucket left pending",
    leftPendingDescription: (location: string) =>
        `${location}: validate and enable it from the list.`,
    saved: "Bucket settings saved",
    saveFailed: "Save failed",
    enabled: "Bucket enabled",
    enableFailed: "Enable failed",
    disabled: "Bucket disabled",
    disableFailed: "Disable failed",
    removed: "Bucket removed",
    disconnected: "Bucket disconnected",
    disconnectedDescription: (location: string) =>
        `${location}: its ${Synonyms.databases} and ${Synonyms.assets} are kept.`,
    deleteFailed: "Delete failed",
    validationStarted: "Validation started",
    validationStartFailed: "Validation not started",
    validationPassed: "Validation passed",
    validationDidNotPass: "Validation did not pass",
    /** `<location>: <the API's message>`, or the location alone when the API sent none. */
    about: (location: string, message?: string | null) =>
        message ? `${location}: ${message}` : location,
};
