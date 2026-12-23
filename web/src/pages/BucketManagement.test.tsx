/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Bucket Management (#1735). The page lists every registration GET /buckets answers
 * with showInactive=true. Without the RUNTIMEBUCKETS switch it is read-only and says so; with it the
 * register wizard and the row actions appear, each offered from the switch, the API's route listing
 * and the row's state, and hidden only by a per-row decision the API sent. A refusal (403, 409)
 * shows the API's message. Delete says, from the row the API answered, whether it removes or
 * disconnects the registration; a revived registration says it keeps its ID, layout and assets.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RuntimeConfigContext } from "../context/RuntimeConfigContext";
import BucketManagement from "./BucketManagement";
import { BucketAccessPolicy, REVIVE_MESSAGE } from "../components/buckets/bucketRegistrations";
import { AccessPolicyDetails } from "../components/buckets/AccessSetupStep";

jest.mock("../services/APIService", () => ({
    fetchBucketRegistrations: jest.fn(),
    fetchBucketRegistration: jest.fn(),
    registerBucket: jest.fn(),
    updateBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
    deleteBucketRegistration: jest.fn(),
    fetchAllDatabases: jest.fn(),
    fetchBucketAccessPolicy: jest.fn(),
}));

let mockRoutes: {
    loading: boolean;
    failed: boolean;
    allow: (method: string, path: string) => boolean;
} = {
    loading: false,
    failed: false,
    allow: () => true,
};
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: mockRoutes.loading,
        failed: mockRoutes.failed,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            !mockRoutes.loading && mockRoutes.allow(method, path),
    }),
}));

const api = jest.requireMock("../services/APIService");

const STATIC_ROW = {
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
/** The per-row decisions GET /buckets answers to a role that may take every action. */
const ALL_ALLOWED = { update: true, validate: true, accessPolicy: true, delete: true };

/** The generated access of a registration, as GET /buckets/{bucketId}/accessPolicy answers it. */
const accessPolicyOf = (bucketName: string, patch: Record<string, unknown> = {}) => ({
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
        `Read the bucket policy: aws s3api get-bucket-policy --bucket ${bucketName}`,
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
        steps: ["Add the rule below to the CORSRules list"],
    },
    notes: [],
    ...patch,
});
const PENDING_ROW = {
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
const DISABLED_ROW = {
    ...PENDING_ROW,
    bucketId: "cccccccc-3333-4333-8333-333333333333",
    bucketName: "photos",
    baseAssetsPrefix: "/",
    status: "disabled",
    activatedAt: "2027-01-06T09:00:00Z",
    deleteAction: "disconnect",
};

const renderPage = (featuresEnabled: string[]) =>
    render(
        <RuntimeConfigContext.Provider value={{ featuresEnabled }}>
            <BucketManagement />
        </RuntimeConfigContext.Provider>
    );

const ON = ["RUNTIMEBUCKETS"];

const openActionsFor = async (user: ReturnType<typeof userEvent.setup>, label: string) => {
    screen.getByLabelText(`Actions for ${label}`).focus();
    await user.keyboard("{Enter}");
    await screen.findByRole("menu");
};
const menuLabels = () => screen.getAllByRole("menuitem").map((item) => item.textContent);

beforeEach(() => {
    jest.clearAllMocks();
    mockRoutes = { loading: false, failed: false, allow: () => true };
    api.fetchBucketRegistrations.mockResolvedValue([
        true,
        { Items: [STATIC_ROW, PENDING_ROW, DISABLED_ROW], NextToken: null },
    ]);
    api.fetchAllDatabases.mockResolvedValue([{ databaseId: "lidar" }]);
    api.fetchBucketRegistration.mockResolvedValue([true, { ...PENDING_ROW, validation: null }]);
});

describe("Bucket Management list", () => {
    it("lists every registration, inactive ones included, with source, status and history", async () => {
        renderPage(ON);
        await screen.findByText("scans");
        expect(api.fetchBucketRegistrations).toHaveBeenCalledWith(
            expect.objectContaining({ pageSize: 100 })
        );
        const table = screen.getByTestId("bucket-table");
        expect(within(table).getAllByText("Added at run time").length).toBe(2);
        expect(within(table).getByText("Deployment configuration")).toBeInTheDocument();
        expect(within(table).getByText("Pending")).toBeInTheDocument();
        expect(within(table).getByText("Disabled")).toBeInTheDocument();
        expect(within(table).getByText("Added at run time on 2027-01-05")).toBeInTheDocument();
    });

    it("is read-only without the switch and says why in one line", async () => {
        renderPage([]);
        await screen.findByText("scans");
        expect(screen.getByTestId("bucket-read-only")).toHaveTextContent(
            "Run-time bucket registration is not turned on for this deployment"
        );
        expect(screen.queryByTestId("register-bucket-button")).not.toBeInTheDocument();
        expect(screen.queryByLabelText("Actions for scans/lidar/")).not.toBeInTheDocument();
        expect(screen.queryByText("Actions")).not.toBeInTheDocument();
    });

    it("offers Register and the row actions with the switch, and keeps configuration rows read-only", async () => {
        renderPage(ON);
        await screen.findByText("scans");
        expect(screen.queryByTestId("bucket-read-only")).not.toBeInTheDocument();
        expect(screen.getByTestId("register-bucket-button")).not.toHaveAttribute("aria-disabled");
        expect(screen.getByText("Defined in the deployment configuration")).toBeInTheDocument();
        expect(screen.queryByLabelText("Actions for vams-assets/")).not.toBeInTheDocument();
        expect(screen.getByLabelText("Actions for scans/lidar/")).toBeInTheDocument();
    });

    it("greys Register when the route listing refuses it", async () => {
        mockRoutes.allow = (method, path) => !(method === "POST" && path === "/buckets/register");
        renderPage(ON);
        await screen.findByText("scans");
        // A button greyed with a reason stays focusable (aria-disabled), so its reason can be read.
        expect(screen.getByTestId("register-bucket-button")).toHaveAttribute(
            "aria-disabled",
            "true"
        );
    });

    it("shows a restricted role only the actions the API allows on each row", async () => {
        // A read-only role: the API lists the rows and allows no action on them.
        const NONE = { update: false, validate: false, delete: false };
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            {
                Items: [
                    { ...PENDING_ROW, permissions: NONE },
                    { ...DISABLED_ROW, permissions: { ...NONE, delete: true } },
                    // A row answered without per-row decisions offers nothing either.
                    {
                        ...PENDING_ROW,
                        bucketId: "dddddddd-4444-4444-8444-444444444444",
                        bucketName: "drafts",
                        permissions: undefined,
                    },
                ],
            },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        expect(screen.queryByLabelText("Actions for scans/lidar/")).not.toBeInTheDocument();
        expect(screen.queryByLabelText("Actions for drafts/lidar/")).not.toBeInTheDocument();
        await openActionsFor(user, "photos/");
        expect(menuLabels()).toEqual(["Delete"]);
    });

    it("hides a row action only when the API's per-row decision refuses it", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([
            true,
            {
                Items: [
                    PENDING_ROW,
                    {
                        ...DISABLED_ROW,
                        permissions: { update: true, validate: true, delete: false },
                    },
                ],
            },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await openActionsFor(user, "scans/lidar/");
        expect(menuLabels()).toEqual([
            "Edit settings",
            "Validate",
            "Access policy",
            "Enable",
            "Disable",
            "Delete",
        ]);
        await user.keyboard("{Escape}");
        await openActionsFor(user, "photos/");
        expect(menuLabels()).toEqual(["Edit settings", "Validate", "Enable", "Disable"]);
    });

    it("opens the access policy of a row from the route, and shows the API's refusal", async () => {
        api.fetchBucketAccessPolicy.mockResolvedValueOnce([true, accessPolicyOf("scans")]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await openActionsFor(user, "scans/lidar/");
        await user.click(screen.getByRole("menuitem", { name: "Access policy" }));
        expect(await screen.findByTestId("bucket-policy")).toHaveTextContent(
            "VamsWriteObjects0a1b2c3d"
        );
        expect(api.fetchBucketAccessPolicy).toHaveBeenCalledWith({
            bucketId: PENDING_ROW.bucketId,
        });
        expect(screen.getByRole("button", { name: "Copy bucket policy" })).toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Close" }));

        api.fetchBucketAccessPolicy.mockResolvedValueOnce([false, "Not Authorized", 403]);
        await openActionsFor(user, "scans/lidar/");
        await user.click(screen.getByRole("menuitem", { name: "Access policy" }));
        expect(await screen.findByTestId("access-policy-error")).toHaveTextContent(
            "Not Authorized"
        );
    });

    it("shows the API's 403 message when it refuses an enable", async () => {
        api.updateBucketRegistration.mockResolvedValue([false, "Not Authorized", 403]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        await openActionsFor(user, "photos/");
        await user.click(screen.getByRole("menuitem", { name: "Enable" }));
        expect(await screen.findByText("Not Authorized")).toBeInTheDocument();
        expect(api.updateBucketRegistration).toHaveBeenCalledWith({
            bucketId: DISABLED_ROW.bucketId,
            status: "active",
        });
    });

    it("shows the API's message when the list cannot be loaded", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([false, "Not Authorized", 403]);
        renderPage(ON);
        expect(await screen.findByTestId("bucket-load-error")).toHaveTextContent(
            "Could not load the buckets: Not Authorized"
        );
    });

    it("filters the page by source and text", async () => {
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.type(screen.getByLabelText("Find buckets"), "photo");
        expect(screen.queryByText("scans")).not.toBeInTheDocument();
        expect(screen.getByText("photos")).toBeInTheDocument();
    });

    it("pages through the server's listing with its token", async () => {
        api.fetchBucketRegistrations
            .mockResolvedValueOnce([true, { Items: [PENDING_ROW], NextToken: "token-2" }])
            .mockResolvedValueOnce([true, { Items: [DISABLED_ROW], NextToken: null }]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        expect(
            screen.getByText(/The search and filters cover the page shown\./)
        ).toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Next page of buckets" }));
        await screen.findByText("photos");
        expect(api.fetchBucketRegistrations).toHaveBeenLastCalledWith({
            pageSize: 100,
            startingToken: "token-2",
        });
    });

    it("says when no registration is visible", async () => {
        api.fetchBucketRegistrations.mockResolvedValue([true, { Items: [] }]);
        renderPage(ON);
        expect(
            await screen.findByText("No bucket registration is visible to your role.")
        ).toBeInTheDocument();
    });
});

describe("Delete", () => {
    it("says a never-enabled registration is removed, and asks for the bucket name", async () => {
        api.deleteBucketRegistration.mockResolvedValue([
            true,
            { message: "ok", bucketId: PENDING_ROW.bucketId, action: "removed" },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await openActionsFor(user, "scans/lidar/");
        await user.click(screen.getByRole("menuitem", { name: "Delete" }));
        expect(screen.getByTestId("delete-bucket-outcome")).toHaveTextContent(
            "This registration was never enabled, so it is removed."
        );
        const confirm = screen.getByTestId("confirm-delete-bucket-button");
        expect(confirm).toHaveAttribute("aria-disabled", "true");
        await user.type(screen.getByLabelText("Bucket name to confirm"), "scans");
        expect(confirm).not.toHaveAttribute("aria-disabled");
        await user.click(confirm);
        await waitFor(() =>
            expect(api.deleteBucketRegistration).toHaveBeenCalledWith({
                bucketId: PENDING_ROW.bucketId,
            })
        );
        expect(await screen.findByText("scans/lidar/ is removed.")).toBeInTheDocument();
    });

    it("says an enabled-before registration is disconnected, and shows the API's 409", async () => {
        api.deleteBucketRegistration.mockResolvedValue([
            false,
            "This registration changed at the same time; try again",
            409,
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("photos");
        await openActionsFor(user, "photos/");
        await user.click(screen.getByRole("menuitem", { name: "Delete" }));
        expect(screen.getByTestId("delete-bucket-outcome")).toHaveTextContent(
            "so it is disconnected, not removed"
        );
        await user.type(screen.getByLabelText("Bucket name to confirm"), "photos");
        await user.click(screen.getByTestId("confirm-delete-bucket-button"));
        expect(await screen.findByTestId("delete-bucket-error")).toHaveTextContent(
            "This registration changed at the same time; try again"
        );
    });
});

describe("Access policy notes", () => {
    const OMITTED =
        "This deployment's additional bucket policy statement (infra/config/policy/s3AdditionalBucketPolicyConfig.json) is too large to include; add it to the bucket policy yourself.";
    const NO_PREFIX =
        "This deployment sets no IAM role name prefix, so the statements admit any role of the account that carries this deployment's tags. Reserve the vams: tag keys with a service control policy so only VAMS can set them.";
    const REMOVE =
        "Disabling or deleting the registration stops VAMS from using the bucket; the bucket policy keeps its access until these statements are removed.";

    it("shows every note the API answers, as the API words them", () => {
        render(
            <AccessPolicyDetails
                policy={
                    accessPolicyOf("photos", {
                        notes: [NO_PREFIX, OMITTED, REMOVE],
                    }) as unknown as BucketAccessPolicy
                }
            />
        );
        const notes = screen.getByTestId("access-policy-notes");
        for (const note of [NO_PREFIX, OMITTED, REMOVE]) {
            expect(within(notes).getByText(note)).toBeInTheDocument();
        }
        expect(within(notes).getAllByRole("listitem")).toHaveLength(3);
        expect(screen.getByTestId("access-policy-panel")).not.toHaveTextContent("nothing else");
    });

    it("shows no notes panel when the answer has none", () => {
        render(
            <AccessPolicyDetails
                policy={accessPolicyOf("photos") as unknown as BucketAccessPolicy}
            />
        );
        expect(screen.queryByTestId("access-policy-notes")).not.toBeInTheDocument();
    });
});

describe("Register wizard", () => {
    it("registers, then shows the revive message when the location came back", async () => {
        api.registerBucket.mockResolvedValue([
            true,
            {
                message: "Bucket registration brought back as pending",
                revived: true,
                bucket: { ...DISABLED_ROW, status: "pending" },
                nextSteps: [],
                accessPolicy: accessPolicyOf("photos"),
            },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.click(screen.getByTestId("register-bucket-button"));
        await user.type(screen.getByLabelText("Bucket name"), "photos");
        await user.type(screen.getByLabelText("Region"), "us-east-1");
        await user.type(screen.getByLabelText("Fallback database"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        await waitFor(() =>
            expect(api.registerBucket).toHaveBeenCalledWith(
                expect.objectContaining({
                    bucketName: "photos",
                    baseAssetsPrefix: "/",
                    bucketRegion: "us-east-1",
                    defaultSyncDatabaseId: "lidar",
                })
            )
        );
        expect(api.registerBucket.mock.calls[0][0]).not.toHaveProperty("assetLayout");
        expect(await screen.findByTestId("bucket-revived")).toHaveTextContent(REVIVE_MESSAGE);
        // The panel shows the register answer's generated access; the page builds no policy of its own.
        expect(screen.getByTestId("access-policy-panel")).toBeInTheDocument();
        expect(screen.getByTestId("bucket-policy")).toHaveTextContent("arn:aws:s3:::photos/*");
        expect(screen.getByTestId("bucket-policy-size")).toHaveTextContent("2,944 of 20,480 bytes");
        // An answer with no notes shows none: the page adds no fixed text of its own (a bucket-root
        // registration has no HeadBucket note).
        expect(screen.queryByTestId("access-policy-notes")).not.toBeInTheDocument();
        expect(screen.getByTestId("access-policy-panel")).not.toHaveTextContent("HeadBucket");
        expect(screen.getByTestId("access-policy-panel")).not.toHaveTextContent("nothing else");
        expect(screen.getByTestId("eventbridge-entry")).toHaveTextContent(
            "EventBridgeConfiguration"
        );
        expect(screen.getByTestId("eventbridge-steps")).toHaveTextContent(
            "get-bucket-notification-configuration --bucket photos"
        );
        expect(screen.getByTestId("cors-rule")).toHaveTextContent("https://web.example.com");
        expect(screen.queryByTestId("key-policy-statements")).not.toBeInTheDocument();
        for (const name of ["Copy bucket policy", "Copy EventBridge entry", "Copy CORS rule"]) {
            expect(screen.getByRole("button", { name })).toBeInTheDocument();
        }
        expect(api.fetchBucketAccessPolicy).not.toHaveBeenCalled();
    });

    it("reads the access policy from the route when the register answer carries none", async () => {
        api.registerBucket.mockResolvedValue([
            true,
            {
                message: "Bucket registered as pending",
                revived: false,
                bucket: { ...DISABLED_ROW, status: "pending" },
                nextSteps: [],
                accessPolicy: null,
            },
        ]);
        api.fetchBucketAccessPolicy.mockResolvedValue([
            true,
            accessPolicyOf("photos", {
                bucketPolicyFits: false,
                bucketPolicySizeBytes: 21000,
                keyPolicyStatements: [{ Sid: "VamsKeyRead0a1b2c3d", Action: "kms:Decrypt" }],
                keyPolicySteps: ["Read the key policy"],
            }),
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.click(screen.getByTestId("register-bucket-button"));
        await user.type(screen.getByLabelText("Bucket name"), "photos");
        await user.type(screen.getByLabelText("Region"), "us-east-1");
        await user.type(screen.getByLabelText("Fallback database"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("key-policy-statements")).toHaveTextContent(
            "VamsKeyRead0a1b2c3d"
        );
        expect(api.fetchBucketAccessPolicy).toHaveBeenCalledWith({
            bucketId: DISABLED_ROW.bucketId,
        });
        expect(screen.getByTestId("bucket-policy-size")).toHaveTextContent(
            "more than the bucket policy limit of 20,480 bytes"
        );
        expect(
            screen.getByRole("button", { name: "Copy key policy statements" })
        ).toBeInTheDocument();
    });

    const registerAndGoTo = async (permissions: Record<string, boolean>, steps: number) => {
        api.registerBucket.mockResolvedValue([
            true,
            {
                message: "Bucket registered as pending",
                revived: false,
                bucket: { ...DISABLED_ROW, status: "pending", permissions },
                nextSteps: [],
                accessPolicy: accessPolicyOf("photos"),
            },
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.click(screen.getByTestId("register-bucket-button"));
        await user.type(screen.getByLabelText("Bucket name"), "photos");
        await user.type(screen.getByLabelText("Region"), "us-east-1");
        await user.type(screen.getByLabelText("Fallback database"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByTestId("access-policy-panel");
        for (let step = 1; step < steps; step++) {
            await user.click(screen.getByRole("button", { name: "Next" }));
        }
        return user;
    };

    it("greys Validate and Enable from the register answer's permissions", async () => {
        const user = await registerAndGoTo(
            { update: false, validate: false, accessPolicy: true, delete: true },
            2
        );
        const run = await screen.findByTestId("run-validation-button");
        expect(run).toHaveAttribute("aria-disabled", "true");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("enable-denied")).toHaveTextContent(
            "Your role does not allow changing buckets."
        );
        await user.click(screen.getByRole("button", { name: "Enable bucket" }));
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();
        expect(api.validateBucketRegistration).not.toHaveBeenCalled();
    });

    it("offers Validate and Enable when the register answer allows them", async () => {
        const user = await registerAndGoTo(ALL_ALLOWED, 2);
        const run = await screen.findByTestId("run-validation-button");
        expect(run).not.toHaveAttribute("aria-disabled");
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByRole("button", { name: "Enable bucket" });
        expect(screen.queryByTestId("enable-denied")).not.toBeInTheDocument();
    });

    it("keeps the details step and shows the API's message when registration is refused", async () => {
        api.registerBucket.mockResolvedValue([
            false,
            "This bucket and prefix are already registered",
            409,
        ]);
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.click(screen.getByTestId("register-bucket-button"));
        await user.type(screen.getByLabelText("Bucket name"), "scans");
        await user.clear(screen.getByLabelText("Prefix"));
        await user.type(screen.getByLabelText("Prefix"), "lidar/");
        await user.type(screen.getByLabelText("Region"), "us-east-1");
        await user.type(screen.getByLabelText("Fallback database"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("register-bucket-error")).toHaveTextContent(
            "This bucket and prefix are already registered"
        );
        expect(screen.getByLabelText("Bucket name")).toBeInTheDocument();
    });

    it("offers the deployment's Regions as a list, the deployment Region chosen first", async () => {
        api.registerBucket.mockResolvedValue([
            true,
            {
                message: "Bucket registered",
                revived: false,
                bucket: { ...PENDING_ROW, bucketName: "photos", bucketRegion: "eu-west-1" },
                nextSteps: [],
            },
        ]);
        const user = userEvent.setup();
        render(
            <RuntimeConfigContext.Provider
                value={{ featuresEnabled: ON, runtimeBucketRegions: ["us-east-1", "eu-west-1"] }}
            >
                <BucketManagement />
            </RuntimeConfigContext.Provider>
        );
        await screen.findByText("scans");
        await user.click(screen.getByTestId("register-bucket-button"));
        // A select, not a text field: the deployment Region is chosen, the other one is offered.
        expect(screen.queryByRole("textbox", { name: "Region" })).not.toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: /Region/ }));
        expect(await screen.findByRole("option", { name: /us-east-1/ })).toBeInTheDocument();
        await user.click(screen.getByRole("option", { name: /eu-west-1/ }));
        await user.type(screen.getByLabelText("Bucket name"), "photos");
        await user.type(screen.getByLabelText("Fallback database"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        await waitFor(() =>
            expect(api.registerBucket).toHaveBeenCalledWith(
                expect.objectContaining({ bucketName: "photos", bucketRegion: "eu-west-1" })
            )
        );
    });

    it("shows inline errors and sends nothing for invalid details", async () => {
        const user = userEvent.setup();
        renderPage(ON);
        await screen.findByText("scans");
        await user.click(screen.getByTestId("register-bucket-button"));
        await user.type(screen.getByLabelText("Bucket name"), "My.Bucket");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(
            await screen.findByText(
                "3-63 lower-case letters, digits and hyphens, starting and ending with a letter or digit (no dots)."
            )
        ).toBeInTheDocument();
        expect(screen.getByText("Enter the bucket's AWS Region.")).toBeInTheDocument();
        expect(api.registerBucket).not.toHaveBeenCalled();
    });
});
