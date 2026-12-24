/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Users in Roles page offers Create, Edit and Delete Selected only when the role may call each
 * button's own route: POST, PUT and DELETE on /user-roles (#2563).
 */
import { act, render, waitFor } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import UserRoles from "./UserRoles";
import { __resetCache } from "../../features/orchestration/permissions/useAllowedRoutes";

const mockFetchUserRoles = jest.fn();
const mockFetchAllowedApiRoutes = jest.fn();
jest.mock("../../services/APIService", () => ({
    fetchUserRoles: (...args: any[]) => mockFetchUserRoles(...args),
    deleteUserRole: jest.fn(),
    fetchAllowedApiRoutes: (...args: any[]) => mockFetchAllowedApiRoutes(...args),
}));
jest.mock("./CreateUserRole", () => ({ __esModule: true, default: () => null }));

const ROWS = [{ userId: "reader@example.com", roleName: ["readers"] }];

const allowedRoutes = (methods: string[]) => [
    true,
    {
        userId: "reader@example.com",
        routes: [{ path: "/user-roles", methods, category: "auth" }],
    },
];

async function renderPage() {
    const { container } = render(<UserRoles />);
    const wrapper = createWrapper(container);
    await waitFor(() => expect(wrapper.findTable()?.findRows()).toHaveLength(1));
    return wrapper;
}

const createButton = (wrapper: ReturnType<typeof createWrapper>) =>
    wrapper.findButton("[data-testid=create-new-element-button]");

const headerButton = (wrapper: ReturnType<typeof createWrapper>, label: string) =>
    wrapper
        .findTable()!
        .findHeaderSlot()!
        .findAllButtons()
        .find((button) => button.getElement().textContent === label) ?? null;

describe("UserRoles route gating", () => {
    beforeEach(() => {
        __resetCache();
        mockFetchUserRoles.mockReset();
        mockFetchAllowedApiRoutes.mockReset();
        mockFetchUserRoles.mockResolvedValue(ROWS);
    });

    it("offers no Create, Edit or Delete Selected to a role that may only read user roles", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutes(["GET"]));
        const wrapper = await renderPage();

        await waitFor(() =>
            expect(createButton(wrapper)!.getElement().textContent).toContain("Create")
        );
        await waitFor(() => expect(createButton(wrapper)!.isDisabled()).toBe(true));
        expect(headerButton(wrapper, "Edit")).toBeNull();
        expect(headerButton(wrapper, "Delete Selected")).toBeNull();
    });

    it("offers each button whose route the role may call", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(
            allowedRoutes(["GET", "POST", "PUT", "DELETE"])
        );
        const wrapper = await renderPage();

        await waitFor(() => expect(createButton(wrapper)!.isDisabled()).toBe(false));
        expect(headerButton(wrapper, "Edit")).not.toBeNull();
        expect(headerButton(wrapper, "Delete Selected")).not.toBeNull();
    });

    it("gates each button on its own method", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutes(["GET", "DELETE"]));
        const wrapper = await renderPage();

        await waitFor(() => expect(headerButton(wrapper, "Delete Selected")).not.toBeNull());
        expect(createButton(wrapper)!.isDisabled()).toBe(true);
        expect(headerButton(wrapper, "Edit")).toBeNull();
    });

    it("offers Edit, not Create, to a role that may update user roles but not add them", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutes(["GET", "PUT"]));
        const wrapper = await renderPage();

        await waitFor(() => expect(headerButton(wrapper, "Edit")).not.toBeNull());
        expect(createButton(wrapper)!.isDisabled()).toBe(true);
        expect(headerButton(wrapper, "Delete Selected")).toBeNull();
    });

    it("offers Create, not Edit, to a role that may add user roles but not update them", async () => {
        mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutes(["GET", "POST"]));
        const wrapper = await renderPage();

        await waitFor(() => expect(createButton(wrapper)!.isDisabled()).toBe(false));
        expect(headerButton(wrapper, "Edit")).toBeNull();
        expect(headerButton(wrapper, "Delete Selected")).toBeNull();
    });

    it("keeps Create disabled while the role's routes are still loading", async () => {
        let resolveRoutes: (value: any) => void = () => {};
        mockFetchAllowedApiRoutes.mockReturnValue(
            new Promise((resolve) => {
                resolveRoutes = resolve;
            })
        );
        const wrapper = await renderPage();

        expect(createButton(wrapper)!.isDisabled()).toBe(true);
        expect(headerButton(wrapper, "Delete Selected")).toBeNull();

        await act(async () => {
            resolveRoutes(allowedRoutes(["GET", "POST", "PUT", "DELETE"]));
        });
        await waitFor(() => expect(createButton(wrapper)!.isDisabled()).toBe(false));
    });
});
