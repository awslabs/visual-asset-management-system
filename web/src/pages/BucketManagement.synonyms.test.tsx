/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Bucket Management reads every "asset" and "database" it shows from `Synonyms` (web/CLAUDE.md 9.4):
 * with a deployment's own words, the list, each row dialog, every wizard step and every toast name
 * them, and no hard-coded word is left in the text, the labels, the placeholders or the reasons.
 * The API payloads keep their field names.
 */

import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { RuntimeConfigContext } from "../context/RuntimeConfigContext";
import BucketManagement from "./BucketManagement";
import {
    accessPolicyOf,
    ACTIVE_ROW,
    DISABLED_ROW,
    PASSED_RUN,
    PENDING_ROW,
    STATIC_ROW,
} from "../features/buckets/bucketRegistrations.testdata";

jest.mock("../synonyms", () => ({
    __esModule: true,
    default: {
        Asset: "Model",
        Assets: "Models",
        asset: "model",
        assets: "models",
        Database: "Project",
        Databases: "Projects",
        database: "project",
        databases: "projects",
        Comment: "Comment",
        Comments: "Comments",
        comment: "comment",
        comments: "comments",
    },
}));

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

jest.mock("../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: false,
        retry: jest.fn(),
        can: () => true,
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

/** A whole word "asset(s)" or "database(s)", in any case; `{databaseId}` is an identifier, not a word. */
const HARD_CODED = /\b(assets?|databases?)\b/i;

/** Every text a user meets on the page now: the text and the attributes that are read or shown. */
const shownText = (): string => {
    const attributes = ["aria-label", "aria-description", "placeholder", "title", "alt"];
    const values = Array.from(document.body.querySelectorAll("*")).flatMap((element) =>
        attributes.map((name) => element.getAttribute(name) ?? "")
    );
    return [document.body.textContent ?? "", ...values].join("\n");
};

const toastText = (): string =>
    [mockToast.success, mockToast.error, mockToast.info, mockToast.warning]
        .flatMap((mock) => mock.mock.calls.map((call: unknown[]) => JSON.stringify(call)))
        .join("\n");

const expectNoHardCodedWord = () => {
    const text = shownText();
    const found = text.match(HARD_CODED);
    // The word with its context, so a failure names the text that holds it.
    expect(found ? text.slice(Math.max(0, found.index! - 60), found.index! + 30) : null).toBeNull();
    expect(toastText().match(HARD_CODED)?.[0] ?? null).toBeNull();
};

const renderPage = (path = "/buckets/") =>
    render(
        <MemoryRouter initialEntries={[path]}>
            <RuntimeConfigContext.Provider value={{ featuresEnabled: ["RUNTIMEBUCKETS"] }}>
                <BucketManagement />
            </RuntimeConfigContext.Provider>
        </MemoryRouter>
    );

const openDialog = async (
    user: ReturnType<typeof userEvent.setup>,
    location: string,
    action: string
) => {
    screen.getByLabelText(`Actions for ${location}`).focus();
    await user.keyboard("{Enter}");
    await user.click(await screen.findByRole("menuitem", { name: action }));
    return screen.findByRole("dialog");
};

beforeEach(() => {
    jest.clearAllMocks();
    api.fetchBucketRegistrations.mockResolvedValue([
        true,
        // The configuration row's name is data; renamed so the word check sees only the page's text.
        {
            Items: [
                { ...STATIC_ROW, bucketName: "vams-store" },
                PENDING_ROW,
                DISABLED_ROW,
                ACTIVE_ROW,
            ],
            NextToken: null,
        },
    ]);
    api.fetchAllDatabases.mockResolvedValue([{ databaseId: "lidar" }]);
    api.fetchBucketRegistration.mockResolvedValue([
        true,
        { ...PENDING_ROW, validation: PASSED_RUN },
    ]);
    api.fetchBucketAccessPolicy.mockResolvedValue([true, accessPolicyOf("scans")]);
    api.updateBucketRegistration.mockResolvedValue([true, { message: "ok" }]);
    api.deleteBucketRegistration.mockResolvedValue([true, { action: "disconnected" }]);
});

describe("Synonyms on Bucket Management", () => {
    it("names the deployment's words in the list and every row dialog", async () => {
        const user = userEvent.setup();
        renderPage();
        await screen.findByText("scans");
        expect(
            screen.getByText("The Amazon S3 buckets and prefixes VAMS keeps models in.")
        ).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /Fallback project/ })).toBeInTheDocument();
        expectNoHardCodedWord();

        for (const [location, action] of [
            ["scans/lidar/", "Edit settings"],
            ["scans/lidar/", "Validate"],
            ["scans/lidar/", "Access policy"],
            ["scans/lidar/", "Enable"],
            ["renders/out/", "Disable"],
        ]) {
            const dialog = await openDialog(user, location, action);
            if (action === "Validate") await within(dialog).findByText("Bucket policy");
            if (action === "Access policy") await within(dialog).findByTestId("bucket-policy");
            expectNoHardCodedWord();
            await user.keyboard("{Escape}");
            await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
        }
        const edit = await openDialog(user, "scans/lidar/", "Edit settings");
        expect(within(edit).getByLabelText("Fallback project")).toBeInTheDocument();
        expect(
            within(edit).getByText("Create models for files written into folders no model owns")
        ).toBeInTheDocument();
        await user.keyboard("{Escape}");
        await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

        const remove = await openDialog(user, "photos/", "Delete");
        expect(within(remove).getByTestId("delete-bucket-outcome")).toHaveTextContent(
            "its projects and models stay"
        );
        expectNoHardCodedWord();
        await user.type(within(remove).getByLabelText("Type photos to confirm"), "photos");
        await user.click(within(remove).getByTestId("confirm-delete-bucket-button"));
        await waitFor(() =>
            expect(mockToast.success).toHaveBeenCalledWith("Bucket disconnected", {
                description: "photos/: its projects and models are kept.",
            })
        );
        expectNoHardCodedWord();
    });

    it("names the deployment's words on every wizard step and in its errors", async () => {
        api.registerBucket.mockResolvedValue([
            true,
            {
                message: "ok",
                revived: true,
                bucket: { ...DISABLED_ROW, status: "pending" },
                accessPolicy: accessPolicyOf("photos"),
            },
        ]);
        const user = userEvent.setup();
        renderPage("/buckets/?register=1");
        await screen.findByTestId("register-bucket-wizard");
        await user.click(screen.getByRole("button", { name: "Next" }));
        // The inline errors of an empty form.
        expect(await screen.findByText("Choose the fallback project.")).toBeInTheDocument();
        expect(
            screen.getByText(
                "A folder per project, then per model. A location registered before keeps its layout."
            )
        ).toBeInTheDocument();
        // The fallback field states the rule in the deployment's words.
        expect(
            screen.getByText(
                /a new project it creates on this bucket, named <name>-<8 hex characters>/
            )
        ).toBeInTheDocument();
        expectNoHardCodedWord();
        await user.type(screen.getByLabelText("Bucket name"), "photos");
        await user.type(screen.getByLabelText("Region"), "us-east-1");
        await user.type(screen.getByLabelText("Fallback project"), "lidar");
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(await screen.findByTestId("bucket-revived")).toHaveTextContent(
            "it keeps its ID, layout and models"
        );
        expectNoHardCodedWord();
        await user.click(screen.getByRole("button", { name: "Next" }));
        await screen.findByTestId("validation-report");
        expectNoHardCodedWord();
        await user.click(screen.getByRole("button", { name: "Next" }));
        expect(
            screen.getByText(/Start using the bucket for projects and models\./)
        ).toBeInTheDocument();
        expectNoHardCodedWord();
        await user.click(screen.getByRole("button", { name: "Finish later" }));
        await waitFor(() => expect(mockToast.info).toHaveBeenCalled());
        expectNoHardCodedWord();
    });
});
