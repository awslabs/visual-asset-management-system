/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import CompactCount from "../../usageMetrics/CompactCount";
import React from "react";
import ListDefinition from "./types/ListDefinition";
import { Link, StatusIndicator } from "@cloudscape-design/components";
import Box from "@cloudscape-design/components/box";
import ColumnDefinition from "./types/ColumnDefinition";
import Synonyms from "../../../synonyms";
import { SpokenValue } from "../../usageMetrics/ScreenReaderText";
import {
    USAGE_COLUMN_LABELS,
    USAGE_LABELS,
    USAGE_TEXT,
} from "../../../common/constants/usageMetricsLabels";
import {
    EM_DASH,
    USAGE_UNAVAILABLE_LABEL,
    formatMetricDate,
} from "../../usageMetrics/usageMetricsView";
import { PathValue } from "../../../features/buckets/components/BucketTable";
import { resolveAssetLocation } from "../../../features/buckets/bucketRegistrations";

/**
 * Creates a DatabaseListDefinition with optional callbacks and map thumbnail support.
 * @param {Object} options
 * @param {Function} options.onMetadataClick - Callback when metadata link is clicked (receives databaseId)
 * @param {boolean} options.showMapThumbnails - Whether to show the map thumbnail column
 * @param {React.ComponentType} options.MapThumbnailComponent - Component to render map thumbnails
 * @param {string} options.mapStyleUrl - Map style URL for thumbnails
 * @param {boolean | Function} options.showCompliance - Whether to show the compliance page link,
 *   beneath the database name; a function decides it per row (receives the row)
 * @param {boolean | Function} options.showMetadata - Whether to show the metadata link column (the
 *   default); a function decides each row's link, and the column is shown when any row has one
 * @param {"assets" | "compliance" | "none" | Function} options.nameLinkTarget - Page the database
 *   name links to: the database's assets (the default), its compliance page, or no link; a
 *   function decides it per row
 * @param {Array} options.items - The rows, read when showMetadata is a function
 * @param {boolean} options.showUsageMetrics - Add the usage columns (downloads, uploads, favorites
 *   shown by default; viewer downloads and the last-activity dates offered in the column
 *   preferences). A row without `metrics` shows a dash, never zero.
 */
// Bucket names, prefixes and extension lists are long single tokens; wrapping alone cannot break
// them, so the table would still be wider than a laptop-width page.
const BreakAnywhere = (props: any) => (
    <span style={{ overflowWrap: "anywhere" }}>{props.children}</span>
);

/** A database row's resolved new-asset location, or null (see `resolveAssetLocation`). */
const assetLocationOf = (item: any): string | null =>
    resolveAssetLocation(item?.baseAssetsPrefix, item?.bucketLayout, item?.databaseId);

// A database name up to this length stays on one line; a longer one breaks at its separators.
const NAME_KEPT_WHOLE = 20;

// Segments up to this length stay whole; a longer one may break anywhere, so no single value can
// make the column wider than this many characters.
const MAX_UNBROKEN_SEGMENT = 16;

/**
 * A long value breaks after its separators (`-`, `.`, `_`) and spaces instead of at any character. With
 * `overflowWrap: anywhere` on the whole name the column's narrowest width is one character, so the
 * table gave it the least room and a 60-character name stacked up in eight-character lines. Here the
 * narrowest width is the longest segment (bounded by MAX_UNBROKEN_SEGMENT), and the name wraps at
 * its separators. Used for the bucket name and the description (where a file name such as
 * `seed_compare_smoke.py` broke mid-word). Anything other than plain text keeps break-anywhere.
 */
export const BreakAtSeparators = ({
    children,
    keepWholeUpTo = 0,
}: {
    children?: React.ReactNode;
    /** A value of at most this many characters never wraps (a short name such as demo-training). */
    keepWholeUpTo?: number;
}) => {
    if (typeof children !== "string") return <BreakAnywhere>{children}</BreakAnywhere>;
    if (children.length <= keepWholeUpTo) {
        return (
            <span style={{ whiteSpace: "nowrap" }} data-testid="kept-whole">
                {children}
            </span>
        );
    }
    const parts = children.split(/(?<=[-._\s])/);
    return (
        <span style={{ overflowWrap: "break-word" }} data-testid="break-at-separators">
            {parts.map((part, index) => (
                <React.Fragment key={index}>
                    {part.length > MAX_UNBROKEN_SEGMENT ? (
                        <span style={{ overflowWrap: "anywhere" }}>{part}</span>
                    ) : (
                        part
                    )}
                    {index < parts.length - 1 && <wbr />}
                </React.Fragment>
            ))}
        </span>
    );
};

const USAGE_COLUMN_IDS = [
    "usageDownloads",
    "usageUploads",
    "usageFavorites",
    "usageViewerDownloads",
    "usageLastDownload",
    "usageLastViewed",
    "usageLastUpload",
];
// Only Downloads is on by default; the rest are in the column preferences.
const USAGE_HIDDEN_COLUMN_IDS = USAGE_COLUMN_IDS.slice(1);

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

export const createDatabaseListDefinition = (options: any = {}) => {
    const {
        onMetadataClick,
        showMapThumbnails,
        MapThumbnailComponent,
        mapStyleUrl,
        showCompliance,
        showMetadata = true,
        nameLinkTarget = "assets",
        items = [],
        showUsageMetrics = false,
    } = options;
    const perRow = (value: any, item: any) => (typeof value === "function" ? value(item) : value);
    const showMetadataColumn =
        typeof showMetadata === "function"
            ? items.some((item: any) => showMetadata(item))
            : showMetadata;

    const columnDefinitions = [
        new ColumnDefinition({
            id: "databaseId",
            header: "Name",
            cellWrapper: (props: any) => {
                const { item } = props;
                const linkTarget = perRow(nameLinkTarget, item);
                // A name of up to NAME_KEPT_WHOLE characters (demo-training) stays on one line; a
                // longer one breaks only at its separators, never mid-word.
                let name;
                if (linkTarget === "compliance") {
                    name = (
                        <Link href={`#/databases/${item.databaseId}/compliance`}>
                            <BreakAtSeparators keepWholeUpTo={NAME_KEPT_WHOLE}>
                                {props.children}
                            </BreakAtSeparators>
                        </Link>
                    );
                } else if (linkTarget === "none") {
                    name = (
                        <BreakAtSeparators keepWholeUpTo={NAME_KEPT_WHOLE}>
                            {props.children}
                        </BreakAtSeparators>
                    );
                } else {
                    name = (
                        <Link href={`#/databases/${item.databaseId}/assets/`}>
                            <BreakAtSeparators keepWholeUpTo={NAME_KEPT_WHOLE}>
                                {props.children}
                            </BreakAtSeparators>
                        </Link>
                    );
                }
                if (!perRow(showCompliance, item)) {
                    return name;
                }
                // The compliance page link sits beneath the name rather than in a column of its
                // own, so it adds no width to a list that already has many columns.
                return (
                    <>
                        {name}
                        <Box variant="small" display="block">
                            <Link
                                variant="secondary"
                                fontSize="body-s"
                                href={`#/databases/${item.databaseId}/compliance`}
                            >
                                Compliance
                            </Link>
                        </Box>
                    </>
                );
            },
            sortingField: "databaseId",
        }),
        new ColumnDefinition({
            id: "description",
            header: "Description",
            cellWrapper: (props: any) => <BreakAtSeparators>{props.children}</BreakAtSeparators>,
            sortingField: "description",
        }),
        new ColumnDefinition({
            id: "assetCount",
            header: `Total ${Synonyms.Asset} Count`,
            cellWrapper: (props: any) => <>{props.children}</>,
            sortingField: "assetCount",
        }),
        new ColumnDefinition({
            id: "metadata",
            header: "Metadata",
            cellWrapper: (props: any) => {
                const { item } = props;
                if (!perRow(showMetadata, item)) return null;
                return (
                    <Link
                        onFollow={(e) => {
                            e.preventDefault();
                            if (onMetadataClick) {
                                onMetadataClick(item.databaseId);
                            }
                        }}
                    >
                        Metadata
                    </Link>
                );
            },
            sortingField: undefined,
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
        const dateColumn = (id: string, header: string) =>
            new ColumnDefinition({
                id,
                header,
                cellWrapper: (props: any) => (
                    <UsageDate value={props.item?.[id]} item={props.item} />
                ),
                sortingField: id,
            });
        // After the asset count, before the metadata link.
        columnDefinitions.splice(
            3,
            0,
            countColumn("usageDownloads", USAGE_COLUMN_LABELS.downloads),
            countColumn("usageUploads", USAGE_COLUMN_LABELS.uploads),
            countColumn("usageFavorites", USAGE_COLUMN_LABELS.favorites),
            countColumn("usageViewerDownloads", USAGE_COLUMN_LABELS.viewerDownloads),
            dateColumn("usageLastDownload", USAGE_LABELS.lastDownload),
            // The last time a viewer pulled one of the database's files.
            dateColumn("usageLastViewed", USAGE_LABELS.lastViewed),
            dateColumn("usageLastUpload", USAGE_LABELS.lastUpload)
        );
    }

    // Add map thumbnail column when enabled
    if (showMapThumbnails && MapThumbnailComponent && mapStyleUrl) {
        columnDefinitions.splice(
            0,
            0,
            new ColumnDefinition({
                id: "mapThumbnail",
                header: "Map",
                cellWrapper: (props: any) => {
                    const { item } = props;
                    return (
                        <MapThumbnailComponent
                            databaseId={item.databaseId}
                            mapStyleUrl={mapStyleUrl}
                            width={200}
                            height={150}
                        />
                    );
                },
                sortingField: undefined,
            })
        );
    }

    columnDefinitions.push(
        new ColumnDefinition({
            id: "restrictMetadataOutsideSchemas",
            header: "Restrict Metadata Outside Schemas",
            cellWrapper: (props: any) => {
                const value = props.item?.restrictMetadataOutsideSchemas;
                return <>{value ? "True" : "False"}</>;
            },
            sortingField: "restrictMetadataOutsideSchemas",
        }),
        new ColumnDefinition({
            id: "restrictFileUploadsToExtensions",
            header: "Restrict File Upload Extensions",
            cellWrapper: (props: any) => {
                const value = props.item?.restrictFileUploadsToExtensions;
                return (
                    <BreakAnywhere>
                        {value && value.trim() !== "" ? value : "No Restrictions"}
                    </BreakAnywhere>
                );
            },
            sortingField: "restrictFileUploadsToExtensions",
        }),
        new ColumnDefinition({
            id: "bucketName",
            header: "Bucket Name",
            // A registration removed from the configuration is marked from the API's bucketStatus
            cellWrapper: (props: any) => (
                <>
                    <BreakAtSeparators>{props.children}</BreakAtSeparators>
                    {props.item?.bucketStatus === "disconnected" && (
                        <>
                            {" "}
                            <StatusIndicator type="warning">Disconnected</StatusIndicator>
                        </>
                    )}
                </>
            ),
            sortingField: "bucketName",
        }),
        // Where a new asset of the database is written: the registration's prefix and layout resolved
        // for this database (`resolveAssetLocation`), `{assetId}` kept as the placeholder. Nothing when
        // the API answers no layout (no bucket, or a server before 2.8.0). The text filter and sorting
        // read the resolved value.
        new ColumnDefinition({
            id: "assetLocation",
            header: `${Synonyms.Asset} Location`,
            value: assetLocationOf,
            cellWrapper: (props: any) => {
                const location = assetLocationOf(props.item);
                return location ? <PathValue value={location} /> : null;
            },
            sortingField: "assetLocation",
        }),
        new ColumnDefinition({
            id: "baseAssetsPrefix",
            header: "Base Bucket Prefix",
            cellWrapper: BreakAnywhere,
            sortingField: "baseAssetsPrefix",
        }),
        // The folder layout of the database's bucket registration, as the API answers it (`bucketLayout`;
        // null when the database has no bucket), shown as Bucket Management shows a layout: monospace,
        // breaking after a `/` only.
        new ColumnDefinition({
            id: "bucketLayout",
            header: "Bucket Layout",
            cellWrapper: (props: any) =>
                props.item?.bucketLayout ? <PathValue value={props.item.bucketLayout} /> : null,
            sortingField: "bucketLayout",
        })
    );

    const visibleColumns = [
        ...(showMapThumbnails && MapThumbnailComponent && mapStyleUrl ? ["mapThumbnail"] : []),
        "databaseId",
        "description",
        "assetCount",
        ...(showUsageMetrics ? USAGE_COLUMN_IDS : []),
        ...(showMetadataColumn ? ["metadata"] : []),
        "restrictMetadataOutsideSchemas",
        "restrictFileUploadsToExtensions",
        "bucketName",
        "assetLocation",
        "baseAssetsPrefix",
        "bucketLayout",
    ];

    return new ListDefinition({
        singularNameTitleCase: Synonyms.Database,
        pluralName: Synonyms.databases,
        pluralNameTitleCase: Synonyms.Databases,
        visibleColumns,
        filterColumns: [
            { name: "bucketName", placeholder: "Bucket Name" },
            { name: "restrictMetadataOutsideSchemas", placeholder: "Restrict Metadata" },
            { name: "restrictFileUploadsToExtensions", placeholder: "Restrict File Uploads" },
        ],
        elementId: "databaseId",
        deleteRoute: "database/{databaseId}",
        columnDefinitions,
        wrapLines: true,
        // Seven columns fit a 1280 px page beside the navigation (the table wraps its cells and the long
        // tokens break); nine are about 150 px too wide there. Six start shown: the bucket name and the
        // resolved asset location say where a database's files live; the prefix and the layout the
        // location is made of, and the two upload restrictions (settings of the database's edit form),
        // start hidden. With the usage columns on, the usage columns past the first one and the
        // Metadata link column start hidden as well, so the default view is still six columns. The
        // column preferences show every hidden column.
        hiddenColumns: [
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
            "baseAssetsPrefix",
            "bucketLayout",
            ...(showUsageMetrics ? [...USAGE_HIDDEN_COLUMN_IDS, "metadata"] : []),
        ],
    });
};

export const DatabaseListDefinition = createDatabaseListDefinition();
