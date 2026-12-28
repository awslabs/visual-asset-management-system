/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Rows and answers of the bucket registration routes, as the API answers them, for the Bucket
 * Management tests. Test data only: imported by tests, never by the page.
 */

/**
 * The text an element shows on screen: its text without the visually hidden copies that assistive
 * technology reads in place of a location's broken text.
 */
export const shownText = (element: Element): string => {
    const copy = element.cloneNode(true) as Element;
    copy.querySelectorAll("[data-testid='bucket-path-spoken']").forEach((spoken) =>
        spoken.remove()
    );
    return copy.textContent ?? "";
};

let probes = 0;
/**
 * An element named by `element`'s content (`aria-labelledby`), so a test reads the text assistive
 * technology gets from any element, whatever its role: `expect(spokenBy(el)).toHaveAccessibleName(..)`.
 */
export const spokenBy = (element: HTMLElement): HTMLElement => {
    probes += 1;
    if (!element.id) element.id = `spoken-probe-target-${probes}`;
    const probe = document.createElement("span");
    probe.setAttribute("role", "button");
    probe.setAttribute("aria-labelledby", element.id);
    document.body.appendChild(probe);
    return probe;
};

/** The per-row decisions GET /buckets answers to a role that may take every action. */
export const ALL_ALLOWED = { update: true, validate: true, accessPolicy: true, delete: true };
export const NONE_ALLOWED = { update: false, validate: false, accessPolicy: false, delete: false };

export const STATIC_ROW = {
    bucketId: "aaaaaaaa-1111-4111-8111-111111111111",
    bucketName: "vams-assets",
    baseAssetsPrefix: "/",
    bucketRegion: "us-east-1",
    source: "static",
    status: "active",
    isDefault: true,
    assetLayout: "{assetId}",
    defaultSyncDatabaseId: "default",
    transitions: [],
    deleteAction: null,
    permissions: { update: false, validate: false, delete: false },
};

export const PENDING_ROW = {
    bucketId: "bbbbbbbb-2222-4222-8222-222222222222",
    bucketName: "scans",
    baseAssetsPrefix: "lidar/",
    bucketRegion: "us-east-1",
    source: "runtime",
    status: "pending",
    assetLayout: "{databaseId}/{assetId}",
    defaultSyncDatabaseId: "lidar",
    registeredAt: "2027-01-05T09:00:00Z",
    transitions: [],
    deleteAction: "remove",
    permissions: ALL_ALLOWED,
};

export const DISABLED_ROW = {
    ...PENDING_ROW,
    bucketId: "cccccccc-3333-4333-8333-333333333333",
    bucketName: "photos",
    baseAssetsPrefix: "/",
    status: "disabled",
    activatedAt: "2027-01-06T09:00:00Z",
    deleteAction: "disconnect",
};

export const ACTIVE_ROW = {
    ...PENDING_ROW,
    bucketId: "eeeeeeee-5555-4555-8555-555555555555",
    bucketName: "renders",
    baseAssetsPrefix: "out/",
    status: "active",
    activatedAt: "2027-01-06T09:00:00Z",
    isAccelerated: true,
    bucketKmsKeyArn: "arn:aws:kms:us-east-1:111122223333:key/0a1b2c3d-1111-4222-8333-444455556666",
    deleteAction: "disconnect",
};

export const DISCONNECTED_ROW = {
    ...PENDING_ROW,
    bucketId: "ffffffff-6666-4666-8666-666666666666",
    bucketName: "archive",
    baseAssetsPrefix: "old/",
    status: "disconnected",
    retiredAt: "2027-01-07T09:00:00Z",
    deleteAction: null,
};

/** The generated access of a registration, as GET /buckets/{bucketId}/accessPolicy answers it. */
export const accessPolicyOf = (bucketName: string, patch: Record<string, unknown> = {}) => ({
    bucketId: "bbbbbbbb-2222-4222-8222-222222222222",
    bucketName,
    baseAssetsPrefix: "/",
    bucketRegion: "us-east-1",
    statementIdPrefix: "Vams",
    bucketPolicy: {
        Version: "2012-10-17",
        Statement: [
            {
                Sid: "VamsWriteObjects0a1b2c3d",
                Effect: "Allow",
                Principal: "*",
                Action: "s3:PutObject",
                Resource: `arn:aws:s3:::${bucketName}/*`,
            },
        ],
    },
    bucketPolicyStatementIds: ["VamsWriteObjects0a1b2c3d"],
    bucketPolicySizeBytes: 2944,
    bucketPolicySizeLimitBytes: 20480,
    bucketPolicyFits: true,
    bucketPolicySteps: [
        `Save the bucket policy as policy.json: aws s3api get-bucket-policy --bucket ${bucketName} --expected-bucket-owner 111122223333 --query Policy --output text > policy.json (NoSuchBucketPolicy means there is none).`,
    ],
    keyPolicyStatements: [],
    keyPolicySteps: [],
    eventBridge: {
        notificationConfigurationEntry: { EventBridgeConfiguration: {} },
        steps: [`aws s3api get-bucket-notification-configuration --bucket ${bucketName}`],
    },
    cors: {
        corsRule: {
            AllowedOrigins: ["https://web.example.com"],
            AllowedMethods: ["GET", "PUT", "HEAD"],
        },
        steps: [
            "Add the rule shown above to the CORSRules list of cors.json and keep the rules it already holds.",
        ],
    },
    notes: [],
    ...patch,
});

/** A finished validation run, as GET /buckets/{bucketId} answers it in `validation`. */
export const PASSED_RUN = {
    runId: "run-1",
    state: "passed",
    current: true,
    finishedAt: "2027-01-05T09:02:00Z",
    checks: [
        { check: "versioning", result: "pass", reason: null },
        { check: "accessLogging", result: "warn", reason: "Server access logging is off" },
        { check: "bucketPolicy", result: "pass", reason: null },
    ],
};

export const FAILED_RUN = {
    runId: "run-1",
    state: "failed",
    current: true,
    finishedAt: "2027-01-05T09:02:00Z",
    checks: [
        { check: "ownerAndRegion", result: "fail", reason: "The bucket is in another Region" },
        { check: "versioning", result: "fail", reason: "Not run because an earlier check failed" },
    ],
};
