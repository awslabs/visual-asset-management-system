/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The subscribe toggle asks about, subscribes to and unsubscribes from the asset of the page's
 * database (#1860): two databases may hold assets with the same asset id, so every request names the
 * database. Each subscription route acts for the signed-in user only, so the toggle names the user ID
 * the route listing (`useAllowedRoutes`) was read for, never a value the browser stored. It waits for
 * that listing, is offered only when the listing grants the route it would call, and reports a refused
 * unsubscribe. The API decides each request; the pane only shows the state the API returned.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
    AssetDetailsPane,
    SUBSCRIBE_DENIED_REASON,
    SUBSCRIPTION_NO_USER_REASON,
    UNSUBSCRIBE_DENIED_REASON,
} from "./AssetDetailsPane";
import { PERMISSIONS_LOADING_REASON } from "../../features/orchestration/permissions/routeDisabledReason";
import {
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
} from "../../features/orchestration/permissions/templateRoleRoutes.testdata";

/** The "METHOD path" grants of a template role's route listing. */
const grantsOf = (routes: { path: string; methods: string[] }[]) =>
    routes.flatMap((listed) => listed.methods.map((method) => `${method} ${listed.path}`));

jest.mock("react-router", () => ({ useNavigate: () => jest.fn() }));

const mockCheckSubscription = jest.fn();
const mockCreateSubscription = jest.fn();
const mockUnsubscribe = jest.fn();
jest.mock("../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    checkSubscription: (...args: any[]) => mockCheckSubscription(...args),
    createSubscription: (...args: any[]) => mockCreateSubscription(...args),
    unsubscribeFromAsset: (...args: any[]) => mockUnsubscribe(...args),
}));

const mockShowMessage = jest.fn();
jest.mock("../common/StatusMessage", () => ({
    useStatusMessage: () => ({ showMessage: mockShowMessage }),
}));

// The route listing: its state, the user ID it was read for and the "METHOD path" pairs it grants.
let mockRoutes: { loading: boolean; failed: boolean; userId?: string; granted: string[] };
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: mockRoutes.loading,
        failed: mockRoutes.failed,
        retry: jest.fn(),
        userId: mockRoutes.userId,
        can: (method: string, path: string) =>
            !mockRoutes.loading && mockRoutes.granted.includes(`${method} ${path}`),
    }),
}));
jest.mock("../../services/ComplianceService", () => ({
    ...jest.requireActual("../../services/ComplianceService"),
    fetchComplianceState: jest.fn(),
}));

const SELF_SERVICE = ["POST /subscriptions", "DELETE /unsubscribe"];

const asset = {
    assetId: "x1",
    assetName: "Widget",
    description: "A widget",
    databaseId: "db-b",
    isDistributable: true,
};

const renderPane = () =>
    render(
        <AssetDetailsPane
            asset={asset}
            databaseId="db-b"
            assetId="x1"
            onOpenUpdateAsset={jest.fn()}
            onOpenDeleteModal={jest.fn()}
            onOpenUnarchiveModal={jest.fn()}
        />
    );

const toggle = (name: string) => screen.findByRole("button", { name });

describe("AssetDetailsPane subscription requests", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        mockRoutes = { loading: false, failed: false, userId: "alice", granted: SELF_SERVICE };
        // A stored browser user is not who the toggle acts for
        localStorage.setItem("user", JSON.stringify({ username: "mallory" }));
    });

    afterEach(() => {
        localStorage.removeItem("user");
    });

    it("asks about the subscription of the page's database for the listing's user", async () => {
        mockCheckSubscription.mockResolvedValue([true, "Subscription doesn't exists."]);
        renderPane();
        await waitFor(() => expect(mockCheckSubscription).toHaveBeenCalled());
        expect(mockCheckSubscription.mock.calls[0][0]).toEqual({
            userId: "alice",
            assetId: "x1",
            databaseId: "db-b",
        });
    });

    it("subscribes and unsubscribes the listing's user with the page's database in the body", async () => {
        mockCheckSubscription.mockResolvedValue([true, "Subscription doesn't exists."]);
        mockCreateSubscription.mockResolvedValue({ message: "success" });
        mockUnsubscribe.mockResolvedValue([true, "success"]);
        renderPane();
        await waitFor(() => expect(mockCheckSubscription).toHaveBeenCalled());

        fireEvent.click(await toggle("Subscribe"));
        await waitFor(() => expect(mockCreateSubscription).toHaveBeenCalled());
        expect(mockCreateSubscription.mock.calls[0][0]).toMatchObject({
            entityName: "Asset",
            entityId: "x1",
            databaseId: "db-b",
            subscribers: ["alice"],
        });

        // Subscribed: the same toggle now unsubscribes
        fireEvent.click(await toggle("Subscribed"));
        await waitFor(() => expect(mockUnsubscribe).toHaveBeenCalled());
        expect(mockUnsubscribe.mock.calls[0][0]).toMatchObject({
            entityId: "x1",
            databaseId: "db-b",
            subscribers: ["alice"],
        });
    });

    it("waits for the listing before asking, and offers no toggle while it loads", async () => {
        mockRoutes = { loading: true, failed: false, userId: undefined, granted: [] };
        mockCheckSubscription.mockResolvedValue([true, "Subscription doesn't exists."]);
        renderPane();
        const button = await toggle("Subscribe");
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(await screen.findAllByText(PERMISSIONS_LOADING_REASON)).not.toHaveLength(0);
        expect(mockCheckSubscription).not.toHaveBeenCalled();
    });

    it("disables the toggle with a reason when the listing named no user", async () => {
        mockRoutes = { loading: false, failed: false, userId: undefined, granted: SELF_SERVICE };
        renderPane();
        const button = await toggle("Subscribe");
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(await screen.findAllByText(SUBSCRIPTION_NO_USER_REASON)).not.toHaveLength(0);
        fireEvent.click(button);
        expect(mockCheckSubscription).not.toHaveBeenCalled();
        expect(mockCreateSubscription).not.toHaveBeenCalled();
    });

    it("disables Subscribed with a reason when the role cannot unsubscribe", async () => {
        mockRoutes = {
            loading: false,
            failed: false,
            userId: "alice",
            granted: ["POST /subscriptions"],
        };
        mockCheckSubscription.mockResolvedValue([true, "success"]);
        renderPane();
        const button = await toggle("Subscribed");
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(await screen.findAllByText(UNSUBSCRIBE_DENIED_REASON)).not.toHaveLength(0);
        fireEvent.click(button);
        expect(mockUnsubscribe).not.toHaveBeenCalled();
    });

    it("lets a role that can only unsubscribe leave, and not subscribe", async () => {
        mockRoutes = {
            loading: false,
            failed: false,
            userId: "alice",
            granted: ["DELETE /unsubscribe"],
        };
        mockCheckSubscription.mockResolvedValue([true, "success"]);
        mockUnsubscribe.mockResolvedValue([true, "success"]);
        renderPane();
        const subscribedButton = await toggle("Subscribed");
        expect(subscribedButton).not.toHaveAttribute("aria-disabled", "true");
        fireEvent.click(subscribedButton);
        await waitFor(() => expect(mockUnsubscribe).toHaveBeenCalled());

        const subscribeButton = await toggle("Subscribe");
        expect(subscribeButton).toHaveAttribute("aria-disabled", "true");
        expect(await screen.findAllByText(SUBSCRIBE_DENIED_REASON)).not.toHaveLength(0);
    });

    // Both templates grant DELETE /unsubscribe; only database-user grants POST /subscriptions.
    it.each([
        ["database-readonly", DATABASE_READONLY_ROUTES, false],
        ["database-user", DATABASE_USER_ROUTES, true],
    ])(
        "offers a %s template role the toggle its route listing allows",
        async (_template, routes, canSubscribe) => {
            mockRoutes = {
                loading: false,
                failed: false,
                userId: "alice",
                granted: grantsOf(routes),
            };

            mockCheckSubscription.mockResolvedValue([true, "Subscription doesn't exists."]);
            const notSubscribed = renderPane();
            const subscribe = await toggle("Subscribe");
            if (canSubscribe) {
                expect(subscribe).not.toHaveAttribute("aria-disabled", "true");
            } else {
                expect(subscribe).toHaveAttribute("aria-disabled", "true");
                expect(await screen.findAllByText(SUBSCRIBE_DENIED_REASON)).not.toHaveLength(0);
            }
            notSubscribed.unmount();

            mockCheckSubscription.mockResolvedValue([true, "success"]);
            renderPane();
            expect(await toggle("Subscribed")).not.toHaveAttribute("aria-disabled", "true");
        }
    );

    it("reports a refused unsubscribe and stays subscribed", async () => {
        mockCheckSubscription.mockResolvedValue([true, "success"]);
        mockUnsubscribe.mockResolvedValue([false, "Not Authorized"]);
        renderPane();
        fireEvent.click(await toggle("Subscribed"));
        await waitFor(() => expect(mockShowMessage).toHaveBeenCalled());
        expect(mockShowMessage.mock.calls[0][0]).toMatchObject({
            type: "error",
            message: "Failed to unsubscribe: Not Authorized",
        });
        expect(await toggle("Subscribed")).toBeTruthy();
    });

    it("keeps the subscribe confirmation on screen until the user dismisses it (#2030)", async () => {
        mockCheckSubscription.mockResolvedValue([true, "Subscription doesn't exists."]);
        mockCreateSubscription.mockResolvedValue({ message: "success" });
        renderPane();
        await waitFor(() => expect(mockCheckSubscription).toHaveBeenCalled());

        fireEvent.click(await screen.findByRole("button", { name: "Subscribe" }));
        await waitFor(() => expect(mockShowMessage).toHaveBeenCalled());

        // The message asks the user to confirm from their inbox, so it is not removed on a timer.
        const shown = mockShowMessage.mock.calls[mockShowMessage.mock.calls.length - 1][0];
        expect(shown).toMatchObject({ type: "success", dismissible: true });
        expect(shown.autoDismiss).toBeFalsy();
        render(<>{shown.message}</>);
        expect(screen.getByText(/check your inbox and confirm/i)).toBeInTheDocument();
    });
});
