/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Search view's card form offers Create Asset and Delete Selected as the table and Asset list
 * views do: from the reasons the search page computes from the API's route listing for the page's
 * database (#943). The page renders here for real, reading the listing through `useAllowedRoutes`;
 * its provider host is replaced by the card view with what the page hands the host. Roles come from
 * the shipped database-readonly and database-user templates (templateRoleRoutes.testdata.ts); the
 * listing of another database leaves out what the asset check refuses there, as the backend's scoped
 * listing tests pin.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import * as APIService from "../../../services/APIService";
import SearchPage from "../../../pages/search/SearchPage";
import { __resetCache } from "../../../features/orchestration/permissions/useAllowedRoutes";
import { PERMISSIONS_LOADING_REASON } from "../../../features/orchestration/permissions/routeDisabledReason";
import {
    DATABASE_READONLY_ROUTES,
    DATABASE_USER_ROUTES,
    allowedRoutesResponse,
} from "../../../features/orchestration/permissions/templateRoleRoutes.testdata";
import Synonyms from "../../../synonyms";
import CardView from "./CardView";

jest.mock("../../../services/APIService", () => ({ fetchAllowedApiRoutes: jest.fn() }));
jest.mock("../SearchPreviewThumbnail/PreviewThumbnailCell", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../SearchPreviewThumbnail/FilePreviewThumbnailCell", () => ({
    __esModule: true,
    default: () => null,
}));

const mockOnCreateAsset = jest.fn();
const mockOnDeleteSelected = jest.fn();
let mockSelectedItems: any[] = [];
jest.mock("../../../searchPlugin", () => {
    const { createElement } = jest.requireActual("react");
    const ActualCardView = jest.requireActual("./CardView").default;
    return {
        SearchTabsHost: (props: any) =>
            createElement(ActualCardView, {
                items: mockSelectedItems,
                selectedItems: mockSelectedItems,
                onSelectionChange: () => undefined,
                loading: false,
                cardSize: "medium",
                showThumbnails: false,
                recordType: "asset",
                currentPageIndex: 1,
                pagesCount: 1,
                onPageChange: () => undefined,
                onCreateAsset: mockOnCreateAsset,
                onDeleteSelected: mockOnDeleteSelected,
                assetActionDisabledReasons: props.assetActionDisabledReasons,
            }),
        searchPageTitle: () => "Assets and Files",
    };
});

const mockFetchAllowedApiRoutes = APIService.fetchAllowedApiRoutes as jest.Mock;

const without = (routes: any[], path: string, method: string) =>
    routes.map((route) =>
        route.path === path
            ? { ...route, methods: route.methods.filter((m: string) => m !== method) }
            : route
    );
// The database-user role's listing for another database: the asset checks refuse the create and the
// archive there.
const DATABASE_USER_OTHER_DATABASE_ROUTES = without(
    without(DATABASE_USER_ROUTES, "/assets", "POST"),
    "/database/{databaseId}/assets/{assetId}/archiveAsset",
    "DELETE"
);
const CREATE_IN_DATABASE_REASON = `Your role does not allow creating ${Synonyms.assets} in this ${Synonyms.database}.`;
const DELETE_REASON = `Your role does not allow archiving or deleting ${Synonyms.assets}.`;
const PERMANENT_DELETE_REASON = `Your role does not allow permanently deleting ${Synonyms.assets}.`;

const LIVE_ROW = { _id: "a1", _source: { str_assetid: "a1", str_assetname: "Bracket" } };
const ARCHIVED_ROW = {
    _id: "a2",
    _source: { str_assetid: "a2", str_assetname: "Old bracket", bool_archived: true },
};

/** The reason a disabled control announces: the hidden text its aria-describedby names. */
const describedReason = (el: HTMLElement) =>
    (el.getAttribute("aria-describedby") ?? "")
        .split(/\s+/)
        .filter(Boolean)
        .map((id) => document.getElementById(id)?.textContent ?? "")
        .join(" ")
        .trim();

const isDisabled = (el: HTMLElement) =>
    el.hasAttribute("disabled") || el.getAttribute("aria-disabled") === "true";

async function cardActionsOn(databaseId: string, listing: any[] | null, selected: any[]) {
    mockSelectedItems = selected;
    if (listing === null) {
        mockFetchAllowedApiRoutes.mockReturnValue(new Promise(() => undefined));
    } else {
        mockFetchAllowedApiRoutes.mockResolvedValue(allowedRoutesResponse(listing));
    }
    render(
        <MemoryRouter initialEntries={[`/databases/${databaseId}/assets`]}>
            <Routes>
                <Route path="/databases/:databaseId/assets" element={<SearchPage />} />
            </Routes>
        </MemoryRouter>
    );
    const create = await screen.findByRole("button", { name: `Create ${Synonyms.Asset}` });
    const deleteSelected = screen.getByRole("button", { name: "Delete Selected" });
    if (listing !== null) {
        await waitFor(() => expect(describedReason(create)).not.toBe(PERMISSIONS_LOADING_REASON));
    }
    return { create, deleteSelected };
}

describe("card view actions by role on a database's page (#943)", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        __resetCache();
        mockSelectedItems = [];
    });

    it("a database-readonly role on its database gets both disabled with the reasons", async () => {
        const { create, deleteSelected } = await cardActionsOn("own-db", DATABASE_READONLY_ROUTES, [
            LIVE_ROW,
        ]);
        expect(mockFetchAllowedApiRoutes).toHaveBeenCalledWith({ databaseId: "own-db" });
        expect(isDisabled(create)).toBe(true);
        expect(describedReason(create)).toBe(CREATE_IN_DATABASE_REASON);
        expect(isDisabled(deleteSelected)).toBe(true);
        expect(describedReason(deleteSelected)).toBe(DELETE_REASON);
        fireEvent.click(create);
        fireEvent.click(deleteSelected);
        expect(mockOnCreateAsset).not.toHaveBeenCalled();
        expect(mockOnDeleteSelected).not.toHaveBeenCalled();
    });

    it("a database-user role on another database gets both disabled with the reasons", async () => {
        const { create, deleteSelected } = await cardActionsOn(
            "other-db",
            DATABASE_USER_OTHER_DATABASE_ROUTES,
            [LIVE_ROW]
        );
        expect(isDisabled(create)).toBe(true);
        expect(describedReason(create)).toBe(CREATE_IN_DATABASE_REASON);
        expect(isDisabled(deleteSelected)).toBe(true);
        expect(describedReason(deleteSelected)).toBe(DELETE_REASON);
    });

    it("a database-user role on its own database may create and delete the selection", async () => {
        const { create, deleteSelected } = await cardActionsOn("own-db", DATABASE_USER_ROUTES, [
            LIVE_ROW,
        ]);
        expect(isDisabled(create)).toBe(false);
        expect(describedReason(create)).toBe("");
        expect(isDisabled(deleteSelected)).toBe(false);
        fireEvent.click(create);
        fireEvent.click(deleteSelected);
        expect(mockOnCreateAsset).toHaveBeenCalledTimes(1);
        expect(mockOnDeleteSelected).toHaveBeenCalledTimes(1);
    });

    it("a selection with an archived asset needs the permanent delete the role lacks", async () => {
        const { deleteSelected } = await cardActionsOn("own-db", DATABASE_USER_ROUTES, [
            LIVE_ROW,
            ARCHIVED_ROW,
        ]);
        expect(isDisabled(deleteSelected)).toBe(true);
        expect(describedReason(deleteSelected)).toBe(PERMANENT_DELETE_REASON);
    });

    it("disables both, saying the check is running, while the listing loads", async () => {
        const { create, deleteSelected } = await cardActionsOn("own-db", null, [LIVE_ROW]);
        expect(isDisabled(create)).toBe(true);
        expect(describedReason(create)).toBe(PERMISSIONS_LOADING_REASON);
        expect(isDisabled(deleteSelected)).toBe(true);
        expect(describedReason(deleteSelected)).toBe(PERMISSIONS_LOADING_REASON);
    });

    it("keeps Delete Selected disabled with no reason when nothing is selected", async () => {
        const { deleteSelected } = await cardActionsOn("own-db", DATABASE_USER_ROUTES, []);
        expect(isDisabled(deleteSelected)).toBe(true);
        expect(describedReason(deleteSelected)).toBe("");
    });
});

describe("card view actions without reasons", () => {
    it("enables Create Asset when it is given no reason", () => {
        render(
            <CardView
                items={[]}
                selectedItems={[]}
                onSelectionChange={jest.fn()}
                loading={false}
                cardSize="medium"
                showThumbnails={false}
                recordType="asset"
                currentPageIndex={1}
                pagesCount={1}
                onPageChange={jest.fn()}
                onCreateAsset={mockOnCreateAsset}
            />
        );
        const create = screen.getByRole("button", { name: `Create ${Synonyms.Asset}` });
        expect(isDisabled(create)).toBe(false);
    });
});
