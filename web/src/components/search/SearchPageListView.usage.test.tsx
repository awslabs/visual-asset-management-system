/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The search table with usage columns (#3103): the star from the hit's `isFavorite`, the counters
 * from `_source` (a missing counter reads "none recorded", never zero), the star toggle, the help
 * text that counts can lag, and file mode with the read-only asset star.
 */
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import SearchPageListView from "./SearchPageListView";
import { INITIAL_STATE } from "./SearchPageTypes";

jest.mock("../../services/APIService", () => ({
    fetchtagTypes: jest.fn(() => Promise.resolve([])),
}));
jest.mock("../filemanager/modals/FileViewerModal", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../../visualizerPlugin/core/viewableExtensions", () => ({
    isViewableFilename: () => false,
    areFilenamesViewableTogether: () => false,
    areFilesComparableTogether: () => false,
}));
jest.mock("../../visualizerPlugin/core/useViewerRegistryReady", () => ({
    useViewerRegistryReady: () => true,
}));
jest.mock("../../visualizerPlugin/core/PluginRegistry", () => ({}));
const mockSetFavorite = jest.fn();
jest.mock("../../services/UsageMetricsService", () => ({
    ...jest.requireActual("../../services/UsageMetricsService"),
    setAssetFavorite: (...args: any[]) => mockSetFavorite(...args),
}));
jest.mock("../../features/orchestration/components/ToastProvider", () => ({
    useToast: () => ({ error: jest.fn() }),
}));

const hits = [
    {
        _id: "a1",
        isFavorite: true,
        _source: {
            str_assetname: "Bracket",
            str_assetid: "a1",
            str_databaseid: "db1",
            num_um_dl_count: 9,
            num_um_fav_count: 2,
        },
    },
    {
        _id: "a2",
        isFavorite: false,
        _source: { str_assetname: "Turbine", str_assetid: "a2", str_databaseid: "db1" },
    },
    {
        _id: "a3",
        isFavorite: null,
        _source: { str_assetname: "Gear", str_assetid: "a3", str_databaseid: "db1" },
    },
];

const stateFor = (visibleContent: string[], recordType = "asset", rows: any[] = hits) => ({
    ...INITIAL_STATE,
    initialResult: true,
    recordType,
    filters: { ...INITIAL_STATE.filters, _rectype: { label: "x", value: recordType } },
    result: { hits: { hits: rows, total: { value: rows.length } } },
    tablePreferences: { pageSize: 10, visibleContent },
});

const mount = (state: any) =>
    render(
        <MemoryRouter>
            <SearchPageListView state={state} dispatch={jest.fn()} onCreateAsset={jest.fn()} />
        </MemoryRouter>
    );

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
});
afterEach(() => jest.restoreAllMocks());

describe("search table usage columns", () => {
    it("shows the star from isFavorite and the counters from the hit", () => {
        mount(stateFor(["str_assetname", "um_star", "num_um_dl_count", "num_um_fav_count"]));
        expect(screen.getByRole("columnheader", { name: /^Favorite/ })).toBeInTheDocument();
        expect(screen.getByRole("columnheader", { name: /Total Downloads/ })).toBeInTheDocument();
        expect(
            screen.getByRole("button", { name: "Remove Bracket from your favorites" })
        ).toHaveAttribute("aria-pressed", "true");
        expect(
            screen.getByRole("button", { name: "Add Turbine to your favorites" })
        ).toHaveAttribute("aria-pressed", "false");
        const row = screen.getByText("Bracket").closest("tr") as HTMLElement;
        expect(within(row).getByText("9")).toBeInTheDocument();
        expect(within(row).getByText("2")).toBeInTheDocument();
    });

    it.each([
        ["asset", "str_assetname"],
        ["file", "str_key"],
    ])(
        "shows a large %s count in its short form, full number on hover and for a screen reader",
        (recordType, nameColumn) => {
            mount(
                stateFor([nameColumn, "num_um_dl_count"], recordType, [
                    {
                        _id: "big",
                        _source: {
                            str_assetname: "Big",
                            str_key: "a/big.glb",
                            str_assetid: "a9",
                            str_databaseid: "db1",
                            num_um_dl_count: 2_500_000,
                        },
                    },
                    {
                        _id: "small",
                        _source: {
                            str_assetname: "Small",
                            str_key: "a/small.glb",
                            str_assetid: "a8",
                            str_databaseid: "db1",
                            num_um_dl_count: 7,
                        },
                    },
                ])
            );
            const count = screen.getByTestId("compact-count");
            expect(count).toHaveTextContent("2.5M");
            expect(count).toHaveAttribute("data-full-value", (2_500_000).toLocaleString());
            expect(count).toHaveAttribute("tabindex", "0");
            expect(screen.getByText("7")).toBeInTheDocument();
        }
    );

    it("uses the short form in natural-language results too", () => {
        const state = stateFor(["relevance", "str_assetname", "num_um_dl_count"], "asset", [
            {
                _id: "nlp1",
                _score: 0.8,
                _vector: { distance: 0.2 },
                _source: {
                    str_assetname: "Pump",
                    str_assetid: "a1",
                    str_databaseid: "db1",
                    num_um_dl_count: 12_300,
                },
            },
        ]);
        mount({ ...state, result: { ...state.result, nlp: { truncated: false } } });
        expect(screen.getByTestId("compact-count")).toHaveTextContent("12.3k");
    });

    it("reads a missing counter as none recorded and an unknown star as not known, never zero", () => {
        mount(stateFor(["str_assetname", "um_star", "num_um_dl_count"]));
        const turbine = screen.getByText("Turbine").closest("tr") as HTMLElement;
        expect(within(turbine).getByText("none recorded")).toBeInTheDocument();
        expect(within(turbine).queryByText("0")).toBeNull();
        const gear = screen.getByText("Gear").closest("tr") as HTMLElement;
        expect(
            within(gear).getByText("Your favorite state for Gear is not known")
        ).toBeInTheDocument();
    });

    it("changes the star after the API accepts it, without a new search", async () => {
        mockSetFavorite.mockResolvedValue([true, { isFavorite: true, changed: true }]);
        const state = stateFor(["str_assetname", "um_star"]);
        mount(state);
        await userEvent.click(
            screen.getByRole("button", { name: "Add Turbine to your favorites" })
        );
        expect(mockSetFavorite).toHaveBeenCalledWith({
            databaseId: "db1",
            assetId: "a2",
            favorite: true,
        });
        await waitFor(() =>
            expect(
                screen.getByRole("button", { name: "Remove Turbine from your favorites" })
            ).toHaveAttribute("aria-pressed", "true")
        );
    });

    it("says counts in search can lag, only while a counter column is shown", () => {
        const { unmount } = mount(stateFor(["str_assetname", "num_um_dl_count"]));
        expect(screen.getByText(/can lag the details page by about a minute/)).toBeInTheDocument();
        unmount();
        mount(stateFor(["str_assetname", "um_star"]));
        expect(screen.queryByText(/can lag/)).toBeNull();
    });

    const fileHit = (id: string, isFavorite: boolean | null | undefined, key: string) => ({
        _id: id,
        ...(isFavorite === undefined ? {} : { isFavorite }),
        _source: {
            str_key: key,
            str_assetname: "Bracket",
            str_assetid: "a1",
            str_databaseid: "db1",
            num_um_dl_count: 3,
        },
    });

    it("shows the asset's star on file hits as a read-only 'Favorite Asset' column", () => {
        mount(
            stateFor(["str_key", "um_star", "num_um_dl_count"], "file", [
                fileHit("f1", true, "a/b.glb"),
                fileHit("f2", false, "a/c.glb"),
                fileHit("f3", null, "a/d.glb"),
            ])
        );
        expect(screen.getByRole("columnheader", { name: /Favorite Asset/ })).toBeInTheDocument();
        // No button and no toggle: the favorite is changed from the asset, never from a file row.
        expect(screen.queryByRole("button", { name: /favorites/ })).toBeNull();
        expect(document.querySelector("[aria-pressed]")).toBeNull();
        expect(screen.getAllByTestId("favorite-asset-indicator")).toHaveLength(2);
        expect(screen.getByLabelText("Asset is a favorite: Bracket")).toBeInTheDocument();
        expect(screen.getByLabelText("Asset is not a favorite: Bracket")).toBeInTheDocument();
        // An unreadable star is "not known", never "not a favorite".
        expect(
            screen.getByText("Whether the asset is a favorite is not known: Bracket")
        ).toBeInTheDocument();
        expect(screen.getAllByText("3").length).toBeGreaterThanOrEqual(3);
    });

    it("keeps the asset star toggle on asset hits and adds a Last Upload column when chosen", () => {
        mount(
            stateFor(["str_assetname", "um_star", "date_um_ul_last"], "asset", [
                {
                    _id: "a1",
                    isFavorite: true,
                    _source: {
                        str_assetname: "Bracket",
                        str_assetid: "a1",
                        str_databaseid: "db1",
                        date_um_ul_last: "2026-12-30T10:00:00.000Z",
                    },
                },
                {
                    _id: "a2",
                    isFavorite: false,
                    _source: { str_assetname: "Turbine", str_assetid: "a2", str_databaseid: "db1" },
                },
            ])
        );
        expect(screen.getByRole("columnheader", { name: /Last Upload/ })).toBeInTheDocument();
        expect(screen.queryByRole("columnheader", { name: /Favorite Asset/ })).toBeNull();
        expect(
            screen.getByRole("button", { name: "Remove Bracket from your favorites" })
        ).toBeInTheDocument();
        const turbine = screen.getByText("Turbine").closest("tr") as HTMLElement;
        expect(within(turbine).getByText("none recorded")).toBeInTheDocument();
    });
});
