/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Edit settings dialog of Bucket Management (#1735) and the fallback database rules it shares with
 * the register form. The API names a registration's fallback database only to a role that may read that
 * database (`defaultSyncDatabaseId` null otherwise): such a role still saves its other changes, and the
 * empty field is not sent, so the stored database stays. The inline checks mirror the API's: a new
 * registration's fallback is the base of a new database (at most 54 characters), and a description holds
 * no control character. The API checks again and decides.
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { EditBucketDialog } from "./BucketDialogs";
import {
    BucketRegistration,
    databaseIdError,
    descriptionError,
    detailsError,
    EMPTY_DETAILS,
    settingsError,
} from "../bucketRegistrations";
import { FALLBACK_NEW_DATABASE_BASE_MAX, FIELD_ERRORS, SETTINGS_TEXT } from "../constants";
import { PENDING_ROW } from "../bucketRegistrations.testdata";

jest.mock("../../../services/APIService", () => ({
    fetchAllDatabases: jest.fn(),
    fetchBucketRegistration: jest.fn(),
    validateBucketRegistration: jest.fn(),
    updateBucketRegistration: jest.fn(),
    deleteBucketRegistration: jest.fn(),
    fetchBucketAccessPolicy: jest.fn(),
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
jest.mock("../../orchestration/components/ToastProvider", () => ({
    ...jest.requireActual("../../orchestration/components/ToastProvider"),
    useToast: () => mockToast,
}));

const api = jest.requireMock("../../../services/APIService");
const READABLE = PENDING_ROW as unknown as BucketRegistration;
// The same registration as answered to a role that may not read its fallback database.
const HIDDEN = { ...READABLE, defaultSyncDatabaseId: null } as unknown as BucketRegistration;

const renderDialog = (bucket: BucketRegistration) => {
    const onDone = jest.fn();
    render(<EditBucketDialog bucket={bucket} onClose={jest.fn()} onDone={onDone} />);
    return onDone;
};

beforeEach(() => {
    jest.clearAllMocks();
    api.fetchAllDatabases.mockResolvedValue([]);
    api.updateBucketRegistration.mockResolvedValue([
        true,
        { message: "Bucket registration updated" },
    ]);
});

describe("the Edit settings dialog with a fallback database the role may not read", () => {
    it("saves a description change and does not send the fallback database", async () => {
        const onDone = renderDialog(HIDDEN);
        const user = userEvent.setup();
        expect(screen.getByTestId("bucket-fallback-database")).toHaveValue("");
        expect(
            screen.getByText(SETTINGS_TEXT.fallbackDatabaseHiddenDescription())
        ).toBeInTheDocument();
        await user.type(screen.getByRole("textbox", { name: SETTINGS_TEXT.description }), "Lidar");
        await user.click(screen.getByTestId("save-bucket-settings-button"));
        await waitFor(() => expect(onDone).toHaveBeenCalledWith({}));
        expect(api.updateBucketRegistration).toHaveBeenCalledTimes(1);
        expect(api.updateBucketRegistration).toHaveBeenCalledWith({
            bucketId: HIDDEN.bucketId,
            description: "Lidar",
        });
        expect(screen.queryByText(FIELD_ERRORS.databaseIdMissing())).toBeNull();
    });

    it("sends a fallback database the role types", async () => {
        const onDone = renderDialog(HIDDEN);
        const user = userEvent.setup();
        await user.type(screen.getByTestId("bucket-fallback-database"), "lidar-new");
        await user.click(screen.getByTestId("save-bucket-settings-button"));
        await waitFor(() => expect(onDone).toHaveBeenCalled());
        expect(api.updateBucketRegistration).toHaveBeenCalledWith({
            bucketId: HIDDEN.bucketId,
            defaultSyncDatabaseId: "lidar-new",
        });
    });
});

describe("the Edit settings dialog with a fallback database the role may read", () => {
    it("refuses an emptied fallback database inline and sends nothing", async () => {
        const onDone = renderDialog(READABLE);
        const user = userEvent.setup();
        expect(screen.getByTestId("bucket-fallback-database")).toHaveValue("lidar");
        expect(
            screen.getByText(SETTINGS_TEXT.fallbackDatabaseEditDescription())
        ).toBeInTheDocument();
        await user.clear(screen.getByTestId("bucket-fallback-database"));
        await user.click(screen.getByTestId("save-bucket-settings-button"));
        expect(await screen.findByText(FIELD_ERRORS.databaseIdMissing())).toBeInTheDocument();
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();
        expect(onDone).not.toHaveBeenCalled();
    });

    it("refuses a description with a line break inline and sends nothing", async () => {
        renderDialog(READABLE);
        const user = userEvent.setup();
        const description = screen.getByRole("textbox", { name: SETTINGS_TEXT.description });
        await user.type(description, "first line{Enter}second line");
        await user.click(screen.getByTestId("save-bucket-settings-button"));
        expect(
            await screen.findByText(FIELD_ERRORS.descriptionControlCharacters)
        ).toBeInTheDocument();
        expect(description).toHaveAttribute("aria-invalid", "true");
        expect(api.updateBucketRegistration).not.toHaveBeenCalled();
    });
});

describe("the fallback database and description rules", () => {
    const longest = "d".repeat(FALLBACK_NEW_DATABASE_BASE_MAX);
    const tooLong = `${longest}d`;

    it("leaves room for the suffix bucket sync adds to a new database on register only", () => {
        expect(FALLBACK_NEW_DATABASE_BASE_MAX).toBe(54);
        expect(databaseIdError(longest, { register: true })).toBeUndefined();
        expect(databaseIdError(tooLong, { register: true })).toBe(
            FIELD_ERRORS.fallbackNewNameTooLong()
        );
        // An edit may name a database already on the registration, up to the 63 characters of any id.
        expect(databaseIdError("d".repeat(63))).toBeUndefined();
        const details = {
            ...EMPTY_DETAILS,
            bucketName: "scans",
            bucketRegion: "us-east-1",
            settings: { ...EMPTY_DETAILS.settings, defaultSyncDatabaseId: tooLong },
        };
        expect(detailsError(details)).toBe(FIELD_ERRORS.fallbackNewNameTooLong());
    });

    it("lets only a hidden fallback database stay empty", () => {
        expect(databaseIdError("")).toBe(FIELD_ERRORS.databaseIdMissing());
        expect(databaseIdError("", { fallbackHidden: true })).toBeUndefined();
        expect(databaseIdError("a b", { fallbackHidden: true })).toBe(
            FIELD_ERRORS.databaseIdFormat
        );
        expect(
            settingsError(
                { ...EMPTY_DETAILS.settings, defaultSyncDatabaseId: "" },
                { fallbackHidden: true }
            )
        ).toBeUndefined();
    });

    it.each([
        ["a tab", "a\tb"],
        ["a line break", "a\nb"],
        ["an escape sequence", "\u001b[31mred"],
        ["DEL", "a\u007fb"],
        ["a C1 control", "a\u0085b"],
    ])("refuses %s in a description", (_name, text) => {
        expect(descriptionError(text)).toBe(FIELD_ERRORS.descriptionControlCharacters);
    });

    it("trims before it checks, as the API does, and takes other characters", () => {
        expect(descriptionError("\n  Site scans \t")).toBeUndefined();
        expect(descriptionError("Scans – Gebäude 3 (é, ü, 漢字)")).toBeUndefined();
    });
});
