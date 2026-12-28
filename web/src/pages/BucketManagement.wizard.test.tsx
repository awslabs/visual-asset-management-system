/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The register wizard of Bucket Management (#1735), a page of its own at `#/buckets/?register=1` on
 * the Tailwind kit (Breadcrumb, Stepper). Next on the details registers the location as pending; the
 * access step shows the API's generated access; Validate and Enable are greyed from the route
 * listing and the register answer's own `permissions`. Registration, revive, enable and leaving with
 * a pending registration are confirmed with a toast; a refusal is shown inline and as a toast.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { RuntimeConfigContext } from "../context/RuntimeConfigContext";
import BucketManagement from "./BucketManagement";
import {
    accessPolicyOf,
    ALL_ALLOWED,
    DISABLED_ROW,
    PENDING_ROW,
    STATIC_ROW,
} from "../features/buckets/bucketRegistrations.testdata";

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
} = { loading: false, failed: false, allow: () => true };
jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: mockRoutes.loading,
        failed: mockRoutes.failed,
        retry: jest.fn(),
        can: (method: string, path: string) =>
            !mockRoutes.loading && mockRoutes.allow(method, path),
    }),
}));

const mockToast = {
    success: jest.fn(),
    error: jest.fn(),
    info: jest.fn(),
    warning: jest.fn(),
    notify: jest.fn(),
    dismiss: jest.fn(),
    dismissAll: jest.fn(),
    toasts: [],
};
jest.mock("../features/orchestration/components/ToastProvider", () => ({
    ...jest.requireActual("../features/orchestration/components/ToastProvider"),
    useToast: () => mockToast,
}));

const api = jest.requireMock("../services/APIService");
const ON = ["RUNTIMEBUCKETS"];

let currentSearch = "";
const LocationProbe: React.FC = () => {
    currentSearch = useLocation().search;
    return null;
};

const renderPage = (
    config: Record<string, unknown> = { featuresEnabled: ON },
    path = "/buckets/"
) =>
    render(
        <MemoryRouter initialEntries={[path]}>
            <RuntimeConfigContext.Provider value={config}>
                <BucketManagement />
                <LocationProbe />
            </RuntimeConfigContext.Provider>
        </MemoryRouter>
    );

const fillDetails = async (
    user: ReturnType<typeof userEvent.setup>,
    { name = "photos", region = "us-east-1", database = "lidar" } = {}
) => {
    await user.type(screen.getByLabelText("Bucket name"), name);
    if (region) await user.type(screen.getByLabelText("Region"), region);
    await user.type(screen.getByLabelText("Fallback database"), database);
};

const openWizard = async (user: ReturnType<typeof userEvent.setup>) => {
    await screen.findByText("scans");
    await user.click(screen.getByTestId("register-bucket-button"));
    await screen.findByTestId("register-bucket-wizard");
};

const registerAnswer = (patch: Record<string, unknown> = {}) => [
    true,
    {
        message: "Bucket registered as pending",
        revived: false,
        bucket: { ...DISABLED_ROW, status: "pending" },
        nextSteps: [],
        accessPolicy: accessPolicyOf("photos"),
        ...patch,
    },
];

beforeEach(() => {
    jest.clearAllMocks();
    mockRoutes = { loading: false, failed: false, allow: () => true };
    api.fetchBucketRegistrations.mockResolvedValue([
        true,
        { Items: [STATIC_ROW, PENDING_ROW], NextToken: null },
    ]);
    api.fetchAllDatabases.mockResolvedValue([{ databaseId: "lidar" }]);
    api.fetchBucketRegistration.mockResolvedValue([true, { ...DISABLED_ROW, validation: null }]);
});

describe("Register wizard", () => {
    it("opens as a page of its own with a breadcrumb and the stepper, and Cancel returns to the list", async () => {
        const user = userEvent.setup();
        const { container } = renderPage();
        await openWizard(user);
        expect(currentSearch).toBe("?register=1");
        expect(
            screen.getByRole("heading", { level: 1, name: "Register bucket" })
        ).toBeInTheDocument();
        const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
        expect(within(crumbs).getByRole("link", { name: "Bucket Management" })).toBeInTheDocument();
        expect(document.querySelector("[aria-current='step']")).toHaveTextContent("Details");
        expect(container.querySelector("[class*='awsui_']")).toBeNull();
        await user.click(screen.getByRole("button", { name: "Cancel" }));
        expect(await screen.findByRole("table", { name: "Buckets" })).toBeInTheDocument();
        expect(currentSearch).toBe("");
        // Nothing was registered, so nothing is said to stay pending.
        expect(mockToast.info).not.toHaveBeenCalled();
    });

    it("opens from a deep link, and a link the deployment or the role does not offer opens the list", async () => {
        const { unmount } = renderPage({ featuresEnabled: ON }, "/buckets/?register=1");
        expect(await screen.findByTestId("register-bucket-wizard")).toBeInTheDocument();
        unmount();

        const off = renderPage({ featuresEnabled: [] }, "/buckets/?register=1");
        await screen.findByText("scans");
        expect(screen.queryByTestId("register-bucket-wizard")).not.toBeInTheDocument();
        await waitFor(() => expect(currentSearch).toBe(""));
        off.unmount();

        mockRoutes.allow = (method, path) => !(method === "POST" && path === "/buckets/register");
        renderPage({ featuresEnabled: ON }, "/buckets/?register=1");
        await screen.findByText("scans");
        expect(screen.queryByTestId("register-bucket-wizard")).not.toBeInTheDocument();
        await waitFor(() => expect(currentSearch).toBe(""));
    });

    it("registers, then shows the revive message and the answer's generated access", async () => {
        api.registerBucket.mockResolvedValue(
            registerAnswer({
                message: "Bucket registration brought back as pending",
                revived: true,
            })
        );
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user);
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
        expect(await screen.findByTestId("bucket-revived")).toHaveTextContent(
            "This location was registered before; it keeps its ID, layout and assets"
        );
        expect(mockToast.success).toHaveBeenCalledWith("Bucket registration brought back", {
            description: "photos/: Bucket registration brought back as pending",
        });
        // The step heading takes focus as the step opens.
        expect(screen.getByRole("heading", { level: 2, name: "Access setup" })).toHaveFocus();
        expect(screen.getByTestId("access-policy-panel")).toBeInTheDocument();
        expect(screen.getByTestId("bucket-policy")).toHaveTextContent("arn:aws:s3:::photos/*");
        expect(screen.getByTestId("bucket-policy-size")).toHaveTextContent("2,944 of 20,480 bytes");
        expect(screen.getByRole("meter", { name: "Bucket policy size" })).toHaveAttribute(
            "aria-valuenow",
            "2944"
        );
        // An answer with no notes shows none: the page adds no fixed text of its own.
        expect(screen.queryByTestId("access-policy-notes")).not.toBeInTheDocument();
        expect(screen.getByTestId("access-policy-panel")).not.toHaveTextContent("HeadBucket");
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
        api.registerBucket.mockResolvedValue(registerAnswer({ accessPolicy: null }));
        api.fetchBucketAccessPolicy.mockResolvedValue([
            true,
            accessPolicyOf("photos", {
                bucketPolicyFits: false,
                bucketPolicySizeBytes: 21000,
                keyPolicyStatements: [{ Sid: "VamsKeyRead0a1b2c3d", Action: "kms:Decrypt" }],
                keyPolicySteps: ["Save the key policy as key-policy.json"],
            }),
        ]);
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user);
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
        expect(screen.queryByRole("meter")).not.toBeInTheDocument();
        expect(
            screen.getByRole("button", { name: "Copy key policy statements" })
        ).toBeInTheDocument();
    });

    it("copies a block and says so, or says to select the text without the Clipboard API", async () => {
        api.registerBucket.mockResolvedValue(registerAnswer());
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user);
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByTestId("bucket-policy");
        const writeText = jest.spyOn(navigator.clipboard, "writeText");
        await user.click(screen.getByRole("button", { name: "Copy bucket policy" }));
        expect(writeText).toHaveBeenCalledWith(expect.stringContaining("VamsWriteObjects0a1b2c3d"));
        expect(await screen.findByText("Copied")).toBeInTheDocument();
        writeText.mockRejectedValueOnce(new Error("denied"));
        await user.click(screen.getByRole("button", { name: "Copy CORS rule" }));
        expect(
            await screen.findByText("Could not copy; select the text and copy it")
        ).toBeInTheDocument();
    });

    const registerAndGoTo = async (permissions: Record<string, boolean>, steps: number) => {
        api.registerBucket.mockResolvedValue(
            registerAnswer({ bucket: { ...DISABLED_ROW, status: "pending", permissions } })
        );
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user);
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
        expect(run).toHaveAttribute(
            "aria-description",
            "Your role does not allow validating buckets."
        );
        await user.click(run);
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("enable-denied")).toHaveTextContent(
            "Your role does not allow changing buckets."
        );
        await user.click(screen.getByRole("button", { name: "Enable bucket" }));
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();
        expect(api.validateBucketRegistration).not.toHaveBeenCalled();
    });

    const validationOf = (runId: string, state: string, checks: Record<string, unknown>[]) => [
        true,
        {
            ...DISABLED_ROW,
            validation: {
                runId,
                state,
                current: true,
                finishedAt: "2027-01-05T09:02:00Z",
                checks,
            },
        },
    ];

    it("validates and enables when the register answer allows them, and returns to the list", async () => {
        api.validateBucketRegistration
            .mockResolvedValueOnce([
                true,
                {
                    message: "Validation requested",
                    bucketId: DISABLED_ROW.bucketId,
                    runId: "run-1",
                },
            ])
            .mockResolvedValueOnce([
                true,
                {
                    message: "Validation requested",
                    bucketId: DISABLED_ROW.bucketId,
                    runId: "run-2",
                },
            ]);
        api.fetchBucketRegistration.mockResolvedValue(
            validationOf("run-1", "failed", [
                { check: "cors", result: "fail", reason: "No CORS rule" },
                {
                    check: "location",
                    result: "notRun",
                    reason: "Not run because an earlier check failed",
                },
            ])
        );
        api.updateBucketRegistration.mockResolvedValue([
            true,
            { message: "Bucket registration enabled" },
        ]);
        const user = await registerAndGoTo(ALL_ALLOWED, 2);
        const run = await screen.findByTestId("run-validation-button");
        expect(run).not.toHaveAttribute("aria-disabled");
        await user.click(run);
        expect(await screen.findByText("No CORS rule")).toBeInTheDocument();
        // Only the failed check counts, by its name; the one that did not run is no failure.
        expect(mockToast.warning).toHaveBeenCalledWith("Validation did not pass", {
            description: "photos/: 1 check failed: CORS",
        });
        // The run failed, as the API answered it: Enable is greyed with the reason, and sends nothing.
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("enable-denied")).toHaveTextContent(
            "Run a validation that passes first."
        );
        const greyed = screen.getByRole("button", { name: "Enable bucket" });
        expect(greyed).toHaveAttribute("aria-disabled", "true");
        await user.click(greyed);
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();

        // A run that passes lets the enable go to the API.
        api.fetchBucketRegistration.mockResolvedValue(
            validationOf("run-2", "passed", [{ check: "cors", result: "pass", reason: null }])
        );
        await user.click(screen.getByRole("button", { name: "Back" }));
        await user.click(await screen.findByTestId("run-validation-button"));
        await waitFor(() =>
            expect(mockToast.success).toHaveBeenCalledWith("Validation passed", {
                description: "photos/",
            })
        );
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(screen.queryByTestId("enable-denied")).not.toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Enable bucket" }));
        await waitFor(() =>
            expect(api.updateBucketRegistration).toHaveBeenCalledWith({
                bucketId: DISABLED_ROW.bucketId,
                status: "active",
            })
        );
        expect(await screen.findByRole("table", { name: "Buckets" })).toBeInTheDocument();
        expect(mockToast.success).toHaveBeenCalledWith("Bucket enabled", {
            description: "photos/: Bucket registration enabled",
        });
        // Enabled: no "left pending" notice.
        expect(mockToast.info).not.toHaveBeenCalledWith("Bucket left pending", expect.anything());
    });

    it("keeps the enable step with the API's refusal inline and as a toast", async () => {
        // The latest run passed, as the Validate step read it; the API still decides (here its 24-hour
        // window has passed).
        api.fetchBucketRegistration.mockResolvedValue(
            validationOf("run-1", "passed", [{ check: "cors", result: "pass", reason: null }])
        );
        api.updateBucketRegistration.mockResolvedValue([
            false,
            "The bucket has no passed validation run of its current settings",
            409,
        ]);
        const user = await registerAndGoTo(ALL_ALLOWED, 3);
        await waitFor(() =>
            expect(screen.getByRole("button", { name: "Enable bucket" })).not.toHaveAttribute(
                "aria-disabled"
            )
        );
        await user.click(screen.getByRole("button", { name: "Enable bucket" }));
        expect(await screen.findByTestId("enable-bucket-error")).toHaveTextContent(
            "The bucket has no passed validation run of its current settings"
        );
        expect(mockToast.error).toHaveBeenCalledWith("Enable failed", {
            description: "photos/: The bucket has no passed validation run of its current settings",
        });
        expect(screen.getByTestId("register-bucket-wizard")).toBeInTheDocument();
    });

    it("says a registration left before the last step stays pending (Finish later)", async () => {
        const user = await registerAndGoTo(ALL_ALLOWED, 1);
        await user.click(screen.getByRole("button", { name: "Finish later" }));
        expect(await screen.findByRole("table", { name: "Buckets" })).toBeInTheDocument();
        expect(mockToast.info).toHaveBeenCalledWith("Bucket left pending", {
            description: "photos/: validate and enable it from the list.",
        });
        expect(mockToast.info).toHaveBeenCalledTimes(1);
    });

    it("says it stays pending when the breadcrumb leaves the wizard too", async () => {
        const user = await registerAndGoTo(ALL_ALLOWED, 1);
        await user.click(screen.getByRole("link", { name: "Bucket Management" }));
        expect(await screen.findByRole("table", { name: "Buckets" })).toBeInTheDocument();
        expect(mockToast.info).toHaveBeenCalledWith("Bucket left pending", expect.anything());
    });

    it("jumps back to a completed step and shows the registered location, which no longer changes", async () => {
        const user = await registerAndGoTo(ALL_ALLOWED, 2);
        await user.click(screen.getByRole("button", { name: /Details: go to step 1/ }));
        const summary = await screen.findByTestId("registered-location");
        expect(summary).toHaveTextContent("photos/");
        expect(summary).toHaveTextContent(DISABLED_ROW.bucketId);
        expect(screen.queryByLabelText("Bucket name")).not.toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Next" }));
        // A registered location is not registered again.
        expect(api.registerBucket).toHaveBeenCalledTimes(1);
    });

    it("keeps the details step and shows the API's message when registration is refused", async () => {
        api.registerBucket.mockResolvedValue([
            false,
            "This bucket and prefix are already registered",
            409,
        ]);
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await user.type(screen.getByLabelText("Bucket name"), "scans");
        await user.clear(screen.getByLabelText("Prefix"));
        await user.type(screen.getByLabelText("Prefix"), "lidar/");
        await user.type(screen.getByLabelText("Region"), "us-east-1");
        await user.type(screen.getByLabelText("Fallback database"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("register-bucket-error")).toHaveTextContent(
            "This bucket and prefix are already registered"
        );
        expect(mockToast.error).toHaveBeenCalledWith("Registration failed", {
            description: "scans/lidar/: This bucket and prefix are already registered",
        });
        expect(screen.getByLabelText("Bucket name")).toBeInTheDocument();
    });

    it("offers the deployment's Regions as a list, the deployment Region chosen first", async () => {
        api.registerBucket.mockResolvedValue(registerAnswer());
        const user = userEvent.setup();
        renderPage({ featuresEnabled: ON, runtimeBucketRegions: ["us-east-1", "eu-west-1"] });
        await openWizard(user);
        const region = screen.getByRole("combobox", { name: "Region" });
        expect(region).toHaveValue("us-east-1");
        expect(
            within(region).getByRole("option", { name: "us-east-1 (deployment Region)" })
        ).toBeInTheDocument();
        await user.selectOptions(region, "eu-west-1");
        await fillDetails(user, { region: "" });
        await user.click(screen.getByRole("button", { name: "Next" }));
        await waitFor(() =>
            expect(api.registerBucket).toHaveBeenCalledWith(
                expect.objectContaining({ bucketName: "photos", bucketRegion: "eu-west-1" })
            )
        );
    });

    it("explains the layout choice in an information control in its legend", async () => {
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        const legend = screen.getByText("Layout", { selector: "legend span" });
        const control = within(legend).getByRole("button", { name: "About: Layout" });
        await user.hover(control);
        const copy = await screen.findByRole("tooltip");
        expect(copy).toHaveTextContent("survey/site-17/scan.e57");
        expect(copy).toHaveTextContent("--asset-layout");
        // A press on it chooses no layout.
        const chosen = screen.getByRole("radio", { checked: true });
        await user.click(control);
        expect(screen.getByRole("radio", { checked: true })).toBe(chosen);
    });

    it("sends the chosen layout, and offers database auto-create only with the database layout", async () => {
        api.registerBucket.mockResolvedValue(registerAnswer());
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        const create = screen.getByRole("checkbox", {
            name: "Create a database when a folder names one that does not exist",
        });
        expect(create).toBeEnabled();
        await user.click(create);
        await user.click(screen.getByRole("radio", { name: /^\{assetId\}/ }));
        expect(
            screen.getByRole("checkbox", {
                name: /Create a database when a folder names one that does not exist/,
            })
        ).toBeDisabled();
        await fillDetails(user);
        await user.click(screen.getByRole("button", { name: "Next" }));
        await waitFor(() =>
            expect(api.registerBucket).toHaveBeenCalledWith(
                expect.objectContaining({ assetLayout: "{assetId}", autoCreateDatabases: false })
            )
        );
    });

    it("shows inline errors and sends nothing for invalid details", async () => {
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await user.type(screen.getByLabelText("Bucket name"), "My.Bucket");
        await user.clear(screen.getByLabelText("Prefix"));
        await user.type(screen.getByLabelText("Prefix"), "a//b/");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(
            await screen.findByText(
                "3-63 lower-case letters, digits and hyphens, starting and ending with a letter or digit (no dots)."
            )
        ).toBeInTheDocument();
        expect(screen.getByText("No empty folder (//).")).toBeInTheDocument();
        expect(screen.getByText("Enter the bucket's AWS Region.")).toBeInTheDocument();
        expect(screen.getByText("Choose the fallback database.")).toBeInTheDocument();
        expect(screen.getByLabelText("Bucket name")).toHaveAttribute("aria-invalid", "true");
        expect(screen.getByLabelText("Bucket name")).toHaveAccessibleDescription(
            "3-63 lower-case letters, digits and hyphens, starting and ending with a letter or digit (no dots)."
        );
        // Focus moves to the first field to fix, and the summary above the form is announced.
        expect(screen.getByLabelText("Bucket name")).toHaveFocus();
        expect(screen.getByTestId("register-bucket-invalid")).toHaveTextContent(
            "4 fields need a change before the bucket can be registered."
        );
        expect(
            within(screen.getByTestId("register-bucket-invalid")).getByRole("alert")
        ).toBeInTheDocument();
        expect(api.registerBucket).not.toHaveBeenCalled();
    });

    it("moves focus to the field to fix when only a later one is wrong, and drops the summary once fixed", async () => {
        api.registerBucket.mockResolvedValue(registerAnswer());
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user, { database: "x" });
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(screen.getByLabelText("Fallback database")).toHaveFocus();
        expect(screen.getByTestId("register-bucket-invalid")).toHaveTextContent(
            "1 field needs a change before the bucket can be registered."
        );
        await user.type(screen.getByLabelText("Fallback database"), "yz");
        expect(screen.queryByTestId("register-bucket-invalid")).not.toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("access-policy-panel")).toBeInTheDocument();
    });

    it("offers two layouts: the recommended one sends none, so a location registered before keeps its own", async () => {
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        const radios = screen.getAllByRole("radio");
        expect(radios).toHaveLength(2);
        const recommended = screen.getByRole("radio", {
            name: /^\{databaseId\}\/\{assetId\} \(recommended\)/,
        });
        expect(recommended).toBeChecked();
        expect(recommended.closest("label")).toHaveTextContent(
            "A folder per database, then per asset. A location registered before keeps its layout."
        );
        expect(screen.getByRole("radio", { name: /^\{assetId\}/ })).not.toBeChecked();
    });

    it("says what the fallback database names and to name the bucket's KMS key, and suggests no database", async () => {
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        const fallback = screen.getByLabelText("Fallback database");
        expect(fallback).toHaveAccessibleDescription(
            "Where bucket sync puts a file written directly to the bucket when its folder names no database it can use: a new database it creates on this bucket, named <name>-<8 hex characters>. Enter the name to start from; a database on another bucket is refused."
        );
        // A new registration has no database: an existing one, on another bucket, would be refused.
        expect(fallback).not.toHaveAttribute("list");
        expect(api.fetchAllDatabases).not.toHaveBeenCalled();
        expect(screen.getByLabelText("KMS key ARN - optional")).toHaveAccessibleDescription(
            /When the bucket's default encryption uses one, name it here, so the access setup includes its key-policy statements; validation fails otherwise\./
        );
    });

    it("sends one registration for a double press of Next, which reads Registering... meanwhile", async () => {
        let answer: (value: unknown) => void = () => undefined;
        api.registerBucket.mockReturnValue(
            new Promise((resolve) => {
                answer = resolve;
            })
        );
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user);
        const next = screen.getByTestId("wizard-next-button");
        await user.click(next);
        expect(next).toHaveTextContent("Registering...");
        expect(next).toHaveAttribute("aria-disabled", "true");
        await user.click(next);
        expect(screen.getByLabelText("Bucket name")).toHaveAttribute("readonly");
        answer(registerAnswer());
        expect(await screen.findByTestId("access-policy-panel")).toBeInTheDocument();
        expect(api.registerBucket).toHaveBeenCalledTimes(1);
    });
});

describe("Register wizard: the step rail and the flow's toasts", () => {
    afterEach(() => {
        for (const raise of [
            mockToast.success,
            mockToast.info,
            mockToast.warning,
            mockToast.error,
        ]) {
            raise.mockImplementation(() => undefined);
        }
    });

    const goToEnable = async (permissions: Record<string, boolean>, run: boolean) => {
        api.registerBucket.mockResolvedValue(
            registerAnswer({ bucket: { ...DISABLED_ROW, status: "pending", permissions } })
        );
        const user = userEvent.setup();
        renderPage();
        await openWizard(user);
        await fillDetails(user);
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByTestId("access-policy-panel");
        await user.click(screen.getByRole("button", { name: "Next" }));
        const button = await screen.findByTestId("run-validation-button");
        if (run) {
            await user.click(button);
            await screen.findByTestId("validation-state");
        }
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByRole("heading", { level: 2, name: "Enable" });
        return user;
    };
    const validateStep = () => screen.getByRole("button", { name: /^3 Validate .*go to step 3$/ });

    it("shows Validate as not run, with the step's reason, for a role that may not validate", async () => {
        await goToEnable(
            { update: false, validate: false, accessPolicy: true, delete: true },
            false
        );
        const step = validateStep();
        expect(step).toHaveAccessibleName("3 Validate Not run: go to step 3");
        expect(step).toHaveAttribute(
            "aria-description",
            "Your role does not allow validating buckets."
        );
        expect(step).not.toHaveTextContent("\u2713");
    });

    it("shows Validate as not run when Next passed it without a run", async () => {
        await goToEnable(ALL_ALLOWED, false);
        expect(validateStep()).toHaveAccessibleName("3 Validate Not run: go to step 3");
        expect(validateStep()).toHaveAttribute(
            "aria-description",
            "No validation has run for this bucket yet."
        );
    });

    it("shows a run that did not pass as Failed, and a passed one as done", async () => {
        api.validateBucketRegistration.mockResolvedValue([
            true,
            { message: "Validation requested", bucketId: DISABLED_ROW.bucketId, runId: "run-1" },
        ]);
        const failed = {
            runId: "run-1",
            state: "failed",
            current: true,
            finishedAt: "2027-01-05T09:02:00Z",
            checks: [{ check: "cors", result: "fail", reason: "No CORS rule" }],
        };
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...DISABLED_ROW, validation: null }])
            .mockResolvedValue([true, { ...DISABLED_ROW, validation: failed }]);
        const user = await goToEnable(ALL_ALLOWED, true);
        expect(validateStep()).toHaveAccessibleName("3 Validate Failed: go to step 3");

        api.fetchBucketRegistration.mockResolvedValue([
            true,
            { ...DISABLED_ROW, validation: { ...failed, state: "passed", checks: [] } },
        ]);
        await user.click(validateStep());
        await screen.findByRole("heading", { level: 2, name: "Validate" });
        await user.click(await screen.findByTestId("run-validation-button"));
        await waitFor(() =>
            expect(screen.getByTestId("validation-state")).toHaveTextContent("Passed")
        );
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByRole("heading", { level: 2, name: "Enable" });
        const done = screen.getByRole("button", { name: "Validate: go to step 3" });
        expect(done).toHaveTextContent("\u2713");
        expect(done).not.toHaveAttribute("aria-description");
    });

    it("replaces the flow's earlier toast with each later one (register, run started, run result)", async () => {
        let serial = 0;
        const id = () => `toast-${++serial}`;
        mockToast.success.mockImplementation(id);
        mockToast.info.mockImplementation(id);
        mockToast.warning.mockImplementation(id);
        mockToast.error.mockImplementation(id);
        api.validateBucketRegistration.mockResolvedValue([
            true,
            { message: "Validation requested", bucketId: DISABLED_ROW.bucketId, runId: "run-1" },
        ]);
        api.fetchBucketRegistration
            .mockResolvedValueOnce([true, { ...DISABLED_ROW, validation: null }])
            .mockResolvedValue([
                true,
                {
                    ...DISABLED_ROW,
                    validation: {
                        runId: "run-1",
                        state: "passed",
                        current: true,
                        finishedAt: "2027-01-05T09:02:00Z",
                        checks: [],
                    },
                },
            ]);
        await goToEnable(ALL_ALLOWED, true);
        expect(mockToast.success).toHaveBeenCalledWith("Bucket registered", expect.anything());
        expect(mockToast.info).toHaveBeenCalledWith("Validation started", expect.anything());
        expect(mockToast.success).toHaveBeenCalledWith("Validation passed", expect.anything());
        // Register was toast-1, the start toast-2, the result toast-3: each later one dismissed the
        // one before, through the app's toast provider.
        expect(mockToast.dismiss.mock.calls).toEqual([["toast-1"], ["toast-2"]]);
        expect(mockToast.dismissAll).not.toHaveBeenCalled();
    });
});
