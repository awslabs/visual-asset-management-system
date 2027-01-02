/*
 * Copyright 2022 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import ListDefinition from "./types/ListDefinition";
import { Link, StatusIndicator } from "@cloudscape-design/components";
import Box from "@cloudscape-design/components/box";
import SpaceBetween from "@cloudscape-design/components/space-between";
import ColumnDefinition from "./types/ColumnDefinition";
import Synonyms from "../../../synonyms";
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
 * @param {Function} options.extraLinks - Links add-ons add beneath the name, next to Compliance; a
 *   function that receives the row and returns entries with `id`, `label` and `href(databaseId)`
 * @param {Array} options.items - The rows, read when showMetadata is a function
 * @param {Array} options.capabilityRegistry - The registry from /secure-config; the allowed
 *   capabilities column is shown only when it holds an entry
 */
// Bucket names, prefixes and extension lists are long single tokens; wrapping alone cannot break
// them, so the table would still be wider than a laptop-width page.
const BreakAnywhere = (props: any) => (
    <span style={{ overflowWrap: "anywhere" }}>{props.children}</span>
);

/** A database row's resolved new-asset location, or null (see `resolveAssetLocation`). */
const assetLocationOf = (item: any): string | null =>
    resolveAssetLocation(item?.baseAssetsPrefix, item?.bucketLayout, item?.databaseId);

export const createDatabaseListDefinition = (options: any = {}) => {
    const {
        onMetadataClick,
        showMapThumbnails,
        MapThumbnailComponent,
        mapStyleUrl,
        showCompliance,
        showMetadata = true,
        nameLinkTarget = "assets",
        extraLinks,
        items = [],
        capabilityRegistry = [],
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
                let name;
                if (linkTarget === "compliance") {
                    name = (
                        <Link href={`#/databases/${item.databaseId}/compliance`}>
                            {props.children}
                        </Link>
                    );
                } else if (linkTarget === "none") {
                    name = <>{props.children}</>;
                } else {
                    name = (
                        <Link href={`#/databases/${item.databaseId}/assets/`}>
                            {props.children}
                        </Link>
                    );
                }
                const complianceShown = Boolean(perRow(showCompliance, item));
                const added: any[] = typeof extraLinks === "function" ? extraLinks(item) ?? [] : [];
                if (!complianceShown && added.length === 0) {
                    return name;
                }
                // The compliance page link sits beneath the name rather than in a column of its
                // own, so it adds no width to a list that already has many columns.
                return (
                    <>
                        {name}
                        <Box variant="small" display="block">
                            <SpaceBetween direction="horizontal" size="xs">
                                {complianceShown && (
                                    <Link
                                        variant="secondary"
                                        fontSize="body-s"
                                        href={`#/databases/${item.databaseId}/compliance`}
                                    >
                                        Compliance
                                    </Link>
                                )}
                                {added.map((link: any) => (
                                    <Link
                                        key={link.id}
                                        variant="secondary"
                                        fontSize="body-s"
                                        href={link.href(item.databaseId)}
                                    >
                                        <span style={{ whiteSpace: "nowrap" }}>{link.label}</span>
                                    </Link>
                                ))}
                            </SpaceBetween>
                        </Box>
                    </>
                );
            },
            sortingField: "databaseId",
        }),
        new ColumnDefinition({
            id: "description",
            header: "Description",
            cellWrapper: (props: any) => (
                <span style={{ whiteSpace: "normal", wordBreak: "break-word" }}>
                    {props.children}
                </span>
            ),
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
            id: "allowedAssetCapabilities",
            header: "Allowed Capabilities",
            // The labels come from the registry the API returned; an id it does not list is shown
            // as stored. No sortingField: the value is a list.
            cellWrapper: (props: any) => {
                const ids: string[] = Array.isArray(props.item?.allowedAssetCapabilities)
                    ? props.item.allowedAssetCapabilities
                    : [];
                const defaults: string[] = Array.isArray(props.item?.defaultAssetCapabilities)
                    ? props.item.defaultAssetCapabilities
                    : [];
                if (ids.length === 0) return <>None</>;
                const label = (id: string) =>
                    capabilityRegistry.find((entry: any) => entry.id === id)?.label || id;
                return (
                    <BreakAnywhere>
                        {ids
                            .map((id) =>
                                defaults.includes(id) ? `${label(id)} (default)` : label(id)
                            )
                            .join(", ")}
                    </BreakAnywhere>
                );
            },
            sortingField: undefined,
        }),
        new ColumnDefinition({
            id: "bucketName",
            header: "Bucket Name",
            // A registration removed from the configuration is marked from the API's bucketStatus
            cellWrapper: (props: any) => (
                <BreakAnywhere>
                    {props.children}
                    {props.item?.bucketStatus === "disconnected" && (
                        <>
                            {" "}
                            <StatusIndicator type="warning">Disconnected</StatusIndicator>
                        </>
                    )}
                </BreakAnywhere>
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
        ...(showMetadataColumn ? ["metadata"] : []),
        "restrictMetadataOutsideSchemas",
        "restrictFileUploadsToExtensions",
        ...(capabilityRegistry.length > 0 ? ["allowedAssetCapabilities"] : []),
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
        // start hidden. The Allowed Capabilities column is offered with the registry and starts hidden
        // too. The column preferences show them.
        hiddenColumns: [
            "restrictMetadataOutsideSchemas",
            "restrictFileUploadsToExtensions",
            "baseAssetsPrefix",
            "bucketLayout",
            ...(capabilityRegistry.length > 0 ? ["allowedAssetCapabilities"] : []),
        ],
    });
};

export const DatabaseListDefinition = createDatabaseListDefinition();
