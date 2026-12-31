/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ListDefinition from "./types/ListDefinition";
import CompactCount from "../../usageMetrics/CompactCount";
import { Link } from "@cloudscape-design/components";
import Badge from "@cloudscape-design/components/badge";
import ColumnDefinition from "./types/ColumnDefinition";
import Synonyms from "../../../synonyms";
import { SpokenValue } from "../../usageMetrics/ScreenReaderText";
import FavoriteStarCell from "../../usageMetrics/FavoriteStarCell";
import {
    EM_DASH,
    USAGE_UNAVAILABLE_LABEL,
    formatMetricDate,
} from "../../usageMetrics/usageMetricsView";
import {
    FAVORITE_COLUMN_LABEL,
    NO_FAVORITES_TITLE,
    noFavoritesSubtitle,
    USAGE_COLUMN_LABELS,
    USAGE_LABELS,
    USAGE_TEXT,
} from "../../../common/constants/usageMetricsLabels";

export interface AssetListDefinitionOptions {
    /** Add the star and usage columns (the usage switch is on and the list asked for includeMetrics). */
    showUsageMetrics?: boolean;
    /** The list is the Favorites only view: an empty table says there are no favorites yet. */
    favoritesOnly?: boolean;
    /** Called with the row and the new flag after the API accepted a star change. */
    onFavoriteChanged?: (item: any, isFavorite: boolean) => void;
    /** Called when a star change is answered 404: favorites are off on this deployment. */
    onFavoritesUnavailable?: () => void;
}

// The star and Total Downloads show by default; the other usage columns are in the column preferences.
const USAGE_COLUMN_IDS = [
    "usageDownloads",
    "usageUploads",
    "usageFavorites",
    "usageWorkflowRuns",
    "usageViewerDownloads",
    "usageLastDownload",
];
// With the usage columns the default view starts with Tags and Description hidden (both stay in the column
// preferences), so the star, Type and Total Downloads fit a 1280 px page with the navigation open. Measured
// on the 1280 px screenshots: the table frame is about 900 px wide and the Description column sizes to its
// text (about 520 px), which pushed Type and Total Downloads 260 px past the frame even with Tags hidden;
// the other columns need about 715 px. With the usage switch off no column is hidden, exactly as before.
export const ASSET_LIST_USAGE_HIDDEN_COLUMNS = [
    "tags",
    "description",
    ...USAGE_COLUMN_IDS.slice(1),
];
const USAGE_HIDDEN_COLUMN_IDS = ASSET_LIST_USAGE_HIDDEN_COLUMNS;

/** A usage count; a row whose metrics could not be read shows a dash, never zero. */
const UsageCount = ({ value }: { value: number | null | undefined }) =>
    value === null || value === undefined ? (
        <SpokenValue visible={EM_DASH} spoken={USAGE_UNAVAILABLE_LABEL} />
    ) : (
        <CompactCount value={value} />
    );

const UsageDate = ({ value, item }: { value: string | null | undefined; item: any }) =>
    item?.metrics === null || item?.metrics === undefined ? (
        <SpokenValue visible={EM_DASH} spoken={USAGE_UNAVAILABLE_LABEL} />
    ) : value ? (
        <>{formatMetricDate(value)}</>
    ) : (
        <SpokenValue visible={EM_DASH} spoken={USAGE_TEXT.noneRecorded} />
    );

export const createAssetListDefinition = (options: AssetListDefinitionOptions = {}) => {
    const {
        showUsageMetrics = false,
        favoritesOnly = false,
        onFavoriteChanged,
        onFavoritesUnavailable,
    } = options;
    const columnDefinitions = [
        new ColumnDefinition({
            id: "assetName",
            header: Synonyms.Asset,
            cellWrapper: (props: any) => {
                const { item } = props;
                return (
                    <>
                        <Link
                            href={`#/databases/${item.databaseId}/assets/${encodeURIComponent(
                                item.assetId
                            )}`}
                        >
                            {props.children}
                        </Link>
                        {item.status === "archived" && (
                            <>
                                {" "}
                                <Badge color="grey">Archived</Badge>
                            </>
                        )}
                    </>
                );
            },
            sortingField: "assetName",
        }),
        new ColumnDefinition({
            id: "databaseId",
            header: Synonyms.Database,
            cellWrapper: (props: any) => {
                const { item } = props;
                return (
                    <Link href={`#/databases/${item.databaseId}/assets/`}>{props.children}</Link>
                );
            },
            sortingField: "databaseId",
        }),
        new ColumnDefinition({
            id: "description",
            header: "Description",
            cellWrapper: (props: any) => <>{props.children}</>,
            sortingField: "description",
        }),
        new ColumnDefinition({
            id: "assetType",
            header: "Type",
            cellWrapper: (props: any) => <>{props.children}</>,
            sortingField: "assetType",
        }),
        new ColumnDefinition({
            id: "tags",
            header: "Tags",
            cellWrapper: (props: any) => <>{props.children}</>,
            sortingField: "tags",
        }),
    ];

    if (showUsageMetrics) {
        const countColumn = (id: string, header: string) =>
            new ColumnDefinition({
                id,
                header,
                cellWrapper: (props: any) => <UsageCount value={props.item?.[id]} />,
                sortingField: id,
            });
        columnDefinitions.splice(
            1,
            0,
            new ColumnDefinition({
                id: "favorite",
                header: FAVORITE_COLUMN_LABEL,
                cellWrapper: (props: any) => {
                    const item = props.item;
                    // An archived asset has no live counters or favorites to change.
                    if (item?.status === "archived") {
                        return <SpokenValue visible={EM_DASH} spoken={USAGE_UNAVAILABLE_LABEL} />;
                    }
                    return (
                        <FavoriteStarCell
                            databaseId={item.databaseId}
                            assetId={item.assetId}
                            assetName={item.assetName}
                            isFavorite={item.isFavorite}
                            onChanged={(flag) => onFavoriteChanged?.(item, flag)}
                            onUnavailable={onFavoritesUnavailable}
                        />
                    );
                },
                sortingField: undefined,
            })
        );
        columnDefinitions.push(
            countColumn("usageDownloads", USAGE_COLUMN_LABELS.downloads),
            countColumn("usageUploads", USAGE_COLUMN_LABELS.uploads),
            countColumn("usageFavorites", USAGE_COLUMN_LABELS.favorites),
            countColumn("usageWorkflowRuns", USAGE_COLUMN_LABELS.workflowRuns),
            countColumn("usageViewerDownloads", USAGE_COLUMN_LABELS.viewerDownloads),
            new ColumnDefinition({
                id: "usageLastDownload",
                header: USAGE_LABELS.lastDownload,
                cellWrapper: (props: any) => (
                    <UsageDate value={props.item?.usageLastDownload} item={props.item} />
                ),
                sortingField: "usageLastDownload",
            })
        );
    }

    return new ListDefinition({
        pluralName: Synonyms.assets,
        pluralNameTitleCase: Synonyms.Assets,
        visibleColumns: [
            "assetName",
            ...(showUsageMetrics ? ["favorite"] : []),
            "databaseId",
            "description",
            "assetType",
            "tags",
            ...(showUsageMetrics ? USAGE_COLUMN_IDS : []),
        ],
        filterColumns: [
            { name: "databaseId", placeholder: Synonyms.Database },
            { name: "assetType", placeholder: "Type" },
        ],
        elementId: "assetId",
        deleteRoute: "database/{databaseId}/assets/{assetId}",
        columnDefinitions,
        ...(showUsageMetrics ? { hiddenColumns: USAGE_HIDDEN_COLUMN_IDS } : {}),
        ...(favoritesOnly
            ? { emptyTitle: NO_FAVORITES_TITLE, emptySubtitle: noFavoritesSubtitle() }
            : {}),
    });
};

export const AssetListDefinition = createAssetListDefinition();
