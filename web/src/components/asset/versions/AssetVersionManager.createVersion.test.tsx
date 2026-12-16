/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Create New Version is offered only to a role whose allowed-routes listing grants the route its
 * dialog calls (POST createVersion), greyed with the reason otherwise. The listings are read through
 * the real `useAllowedRoutes`; the template listings come from `templateRoleRoutes.testdata.ts`.
 */
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AssetVersionManager } from "./AssetVersionManager";
import * as APIService from "../../../services/APIService";
import { __resetCache } from "../../../features/orchestration/permissions/useAllowedRoutes";
import {
    ADMIN_ROUTES,
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../../../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../../../synonyms";

jest.mock("react-router", () => ({
    ...jest.requireActual("react-router"),
    useParams: () => ({ databaseId: "db1", assetId: "a1" }),
}));
jest.mock("../../../services/APIService", () => ({
    fetchAssetS3Files: jest.fn(() => new Promise(() => undefined)),
    fetchAllowedApiRoutes: jest.fn(),
}));
jest.mock("./hooks/useAssetVersions", () => ({
    useAssetVersions: () => ({
        loading: false,
        error: null,
        versions: [],
        selectedVersion: null,
        selectedVersionDetails: null,
        totalVersions: 0,
        currentPage: 1,
        pageSize: 10,
        setCurrentPage: jest.fn(),
        setPageSize: jest.fn(),
        setSelectedVersion: jest.fn(),
        refreshVersions: jest.fn(),
        loadVersionDetails: jest.fn(),
        filterText: "",
        setFilterText: jest.fn(),
        sortingColumn: undefined,
        setSortingColumn: jest.fn(),
        showArchivedVersions: false,
        setShowArchivedVersions: jest.fn(),
    }),
}));
jest.mock("./components/AssetVersionList", () => ({ AssetVersionList: () => null }));
jest.mock("./components/FileVersionsList", () => ({ FileVersionsList: () => null }));
jest.mock("./components/CreateAssetVersionModal", () => ({
    CreateAssetVersionModal: ({ visible }: any) =>
        visible ? <div data-testid="create-version-modal" /> : null,
}));
jest.mock("./components/RevertVersionModal", () => ({
    ...jest.requireActual("./components/RevertVersionModal"),
    RevertVersionModal: () => null,
}));
jest.mock("./components/EditVersionModal", () => ({ EditVersionModal: () => null }));
jest.mock("./components/ArchiveVersionModal", () => ({ ArchiveVersionModal: () => null }));
jest.mock("./AssetVersionComparison", () => ({
    __esModule: true,
    default: () => null,
    EnhancedAssetVersionComparison: () => null,
}));

const CREATE_VERSION_ROUTE = "/database/{databaseId}/assets/{assetId}/createVersion";
const REFUSED_REASON = `Your role does not allow creating versions of this ${Synonyms.asset}.`;

const READ_ROUTE = {
    path: "/database/{databaseId}/assets/{assetId}",
    methods: ["GET"],
    category: "test",
};

function renderAs(routes: any[] | Promise<any>) {
    (APIService.fetchAllowedApiRoutes as jest.Mock).mockImplementation(() =>
        Array.isArray(routes) ? Promise.resolve(allowedRoutesResponse(routes)) : routes
    );
    render(<AssetVersionManager />);
}

const createButton = () => screen.findByRole("button", { name: /Create New Version/ });

/** Waits until the button is offered (the listing has landed and grants the route). */
async function expectOffered(button: HTMLElement) {
    await waitFor(() => expect(button).not.toHaveAttribute("aria-disabled", "true"));
}

/** Waits until the button is greyed with the refused reason. */
async function expectRefused(button: HTMLElement) {
    await waitFor(() => expect(button).toHaveAccessibleDescription(REFUSED_REASON));
    expect(button).toHaveAttribute("aria-disabled", "true");
}

describe("AssetVersionManager — Create New Version on its own route", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it("is allowed with POST createVersion alone, and its dialog opens", async () => {
        renderAs([READ_ROUTE, { path: CREATE_VERSION_ROUTE, methods: ["POST"], category: "test" }]);
        const button = await createButton();
        await expectOffered(button);
        await userEvent.click(button);
        expect(screen.getByTestId("create-version-modal")).toBeInTheDocument();
    });

    it("is refused without POST createVersion, whatever else the role may do; no dialog", async () => {
        renderAs(ADMIN_ROUTES.filter((route) => route.path !== CREATE_VERSION_ROUTE));
        const button = await createButton();
        await expectRefused(button);
        await userEvent.click(button);
        expect(screen.queryByTestId("create-version-modal")).toBeNull();
    });

    it("is greyed for a database-readonly role and stays shown with Compare Versions", async () => {
        renderAs(DATABASE_READONLY_ROUTES);
        const button = await createButton();
        await expectRefused(button);
        expect(screen.getByRole("button", { name: /Compare Versions/ })).toBeInTheDocument();
    });

    it("is offered to a database-user role", async () => {
        renderAs(DATABASE_USER_ROUTES);
        const button = await createButton();
        await expectOffered(button);
    });

    it("[control] is offered to an administrator role", async () => {
        renderAs(ADMIN_ROUTES);
        const button = await createButton();
        await expectOffered(button);
    });

    it("is greyed while the permission check loads", async () => {
        renderAs(new Promise(() => undefined));
        const button = await createButton();
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).toHaveAccessibleDescription("Checking your permissions.");
    });
});
