/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The create-database form keeps its validation errors hidden until the user edits a field.
 *
 * The dialog opens with an empty name, description and bucket, and each of those values fails its
 * check. Showing those messages on an untouched form reads as if the user had already made three
 * mistakes, so the form follows UpdateAsset: an error text appears only once a field has been
 * edited. The Create button stays disabled while the form is invalid, with or without the messages.
 *
 * One bucket message is the exception. When the role can list no bucket, the field says so at
 * once: that explains why the list is empty, rather than reporting something the user typed.
 */

import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import CreateDatabase from "./CreateDatabase";
import Synonyms from "../../synonyms";

jest.mock("../../services/APIService", () => ({
    createDatabase: jest.fn(),
    updateDatabase: jest.fn(),
    fetchBuckets: jest.fn(),
}));

jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        failed: false,
        retry: jest.fn(),
        can: () => true,
    }),
}));

const { fetchBuckets } = jest.requireMock("../../services/APIService");

const NAME_MESSAGE = "Between 4 and 63 characters";
const DESCRIPTION_MESSAGE = "Between 4 and 256 characters";
const BUCKET_REQUIRED_MESSAGE = "A default bucket is required";
const NO_BUCKET_MESSAGE =
    "No bucket is available to your role. Ask an administrator for a bucket permission.";

async function renderOpened() {
    render(<CreateDatabase open={true} setOpen={jest.fn()} setReload={jest.fn()} />);
    await waitFor(() => expect(fetchBuckets).toHaveBeenCalled());
}

beforeEach(() => {
    jest.clearAllMocks();
    fetchBuckets.mockResolvedValue({ Items: [] });
});

describe("CreateDatabase error state", () => {
    it("shows no validation error when the dialog opens", async () => {
        fetchBuckets.mockResolvedValue({
            Items: [
                { bucketId: "bucket-one", bucketName: "a", baseAssetsPrefix: "/" },
                { bucketId: "bucket-two", bucketName: "b", baseAssetsPrefix: "/" },
            ],
        });
        await renderOpened();

        expect(screen.queryByText(NAME_MESSAGE)).toBeNull();
        expect(screen.queryByText(DESCRIPTION_MESSAGE)).toBeNull();
        expect(screen.queryByText(BUCKET_REQUIRED_MESSAGE)).toBeNull();
    });

    it("says at once when the role can list no bucket", async () => {
        await renderOpened();

        expect(screen.getByText(NO_BUCKET_MESSAGE)).toBeInTheDocument();
    });

    it("shows the name error once the name has been edited", async () => {
        await renderOpened();
        const input = screen.getByPlaceholderText(`${Synonyms.Database} Name`);

        fireEvent.change(input, { target: { value: "d" } });

        expect(screen.getByText(NAME_MESSAGE)).toBeInTheDocument();
    });

    it("shows the description error once the description has been edited", async () => {
        await renderOpened();
        const textarea = screen.getByPlaceholderText(`${Synonyms.Database} Description`);

        fireEvent.change(textarea, { target: { value: "d" } });

        expect(screen.getByText(DESCRIPTION_MESSAGE)).toBeInTheDocument();
    });

    it("shows the bucket's required message once the form has been edited", async () => {
        fetchBuckets.mockResolvedValue({
            Items: [
                { bucketId: "bucket-one", bucketName: "a", baseAssetsPrefix: "/" },
                { bucketId: "bucket-two", bucketName: "b", baseAssetsPrefix: "/" },
            ],
        });
        await renderOpened();
        expect(screen.queryByText(BUCKET_REQUIRED_MESSAGE)).toBeNull();

        fireEvent.change(screen.getByPlaceholderText(`${Synonyms.Database} Name`), {
            target: { value: "d" },
        });

        expect(screen.getByText(BUCKET_REQUIRED_MESSAGE)).toBeInTheDocument();
    });

    it("clears the messages when the dialog is dismissed", async () => {
        await renderOpened();
        fireEvent.change(screen.getByPlaceholderText(`${Synonyms.Database} Name`), {
            target: { value: "d" },
        });
        expect(screen.getByText(NAME_MESSAGE)).toBeInTheDocument();

        // Cancel and dismiss both go through closeModal, which resets the form and its flag.
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

        expect(screen.queryByText(NAME_MESSAGE)).toBeNull();
    });

    it("keeps Create disabled while the untouched form is invalid", async () => {
        await renderOpened();

        expect(screen.getByTestId("Create-database-button")).toBeDisabled();
    });

    it("opens clean again after a successful create", async () => {
        const { createDatabase } = jest.requireMock("../../services/APIService");
        createDatabase.mockResolvedValue([true, "Database created"]);
        fetchBuckets.mockResolvedValue({
            Items: [{ bucketId: "bucket-one", bucketName: "a", baseAssetsPrefix: "/" }],
        });
        // The database list page keeps the dialog mounted between openings.
        function Page() {
            const [open, setOpen] = React.useState(true);
            return (
                <>
                    <button onClick={() => setOpen(true)}>Open create</button>
                    <CreateDatabase open={open} setOpen={setOpen} setReload={jest.fn()} />
                </>
            );
        }
        render(<Page />);
        await waitFor(() => expect(fetchBuckets).toHaveBeenCalled());
        const name = screen.getByPlaceholderText(`${Synonyms.Database} Name`) as HTMLInputElement;
        fireEvent.change(name, { target: { value: "db-new" } });
        fireEvent.change(screen.getByPlaceholderText(`${Synonyms.Database} Description`), {
            target: { value: "a new database" },
        });
        await waitFor(() => expect(screen.getByTestId("Create-database-button")).toBeEnabled());

        fireEvent.click(screen.getByTestId("Create-database-button"));
        await waitFor(() => expect(createDatabase).toHaveBeenCalledTimes(1));
        await waitFor(() => expect(name.value).toBe(""));
        fireEvent.click(screen.getByRole("button", { name: "Open create" }));

        expect(screen.queryByText(NAME_MESSAGE)).toBeNull();
        expect(screen.queryByText(DESCRIPTION_MESSAGE)).toBeNull();
    });
});
