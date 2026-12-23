/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect } from "react";
import { useCollection } from "@cloudscape-design/collection-hooks";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Cards from "@cloudscape-design/components/cards";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import Pagination from "@cloudscape-design/components/pagination";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import TextFilter from "@cloudscape-design/components/text-filter";
import { paginationLabels } from "../../common/helpers/labels";
import Synonyms from "../../synonyms";
import { assetDataCatalogTabHref } from "./constants";
import { INCLUDED_ASSETS_ROW_LIMIT, listedSentence, type IncludedAsset } from "./includedAssets";
import type { AssetNameEntry } from "./useAssetNames";
import type { IncludedAssetsPhase } from "./useIncludedAssets";
import { useContentWidth } from "./useContentWidth";

export const HOW_COUNTED_ID = "data-catalog-how-counted";
/**
 * Layout of the Assets included list by the width its container really has (not the viewport, so
 * an open side navigation counts): below `INCLUDED_CARDS_BELOW_PX` one card per asset with every
 * field stacked, so nothing needs a sideways scroll; up to `INCLUDED_ID_COLUMN_FROM_PX` a table
 * without the id column (each name carries the id as its title); above it the full table.
 */
export const INCLUDED_CARDS_BELOW_PX = 600;
export const INCLUDED_ID_COLUMN_FROM_PX = 900;

export type IncludedLayout = "cards" | "compact" | "table";

/** The layout for a measured content width; an unmeasured width gets the full table. */
export function includedLayout(width: number | undefined): IncludedLayout {
    if (width === undefined) return "table";
    if (width < INCLUDED_CARDS_BELOW_PX) return "cards";
    if (width < INCLUDED_ID_COLUMN_FROM_PX) return "compact";
    return "table";
}

/**
 * The "Files that form data tables" cell. When the per-file read stopped at its row limit, an
 * asset's count is a lower bound: a zero is "Not counted" (its files may be past the limit), any
 * other count reads "at least".
 */
export function tableFilesText(
    item: IncludedAsset,
    formatsMissing: boolean,
    partial: boolean
): string {
    if (formatsMissing) return "-";
    if (item.tableFileCount === 0) return partial ? "Not counted" : "None";
    const count = `${partial ? "at least " : ""}${item.tableFileCount}`;
    return item.tableFormats.length > 0 ? `${count} (${item.tableFormats.join(", ")})` : count;
}
const PAGE_SIZE = 10;

/** What a database query reads, in words (shown on Overview). */
export const FILE_INDEX_EXPLANATION =
    "The file index holds one row per file: its asset, path, name, format, size, modified time, the data tables it feeds and its record and time range. " +
    `A query on this page searches those rows. It does not read the data tables inside the files; query those one ${Synonyms.asset} at a time, on the ${Synonyms.asset}'s Data Catalog tab.`;

const formatTime = (value?: string): string => {
    if (!value) return "-";
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
};

/**
 * Overview of the database page: what a database query searches, how the count is made, and the
 * list of assets included (read on demand from the file index).
 */
export default function DatabaseOverview({
    databaseId,
    count,
    truncated,
    phase,
    assets,
    error,
    formatsMissing,
    tableFilesPartial = false,
    onLoad,
    onCancel,
    loadDisabledReason,
    names,
    requestNames,
}: {
    databaseId: string;
    count: number;
    truncated: boolean;
    phase: IncludedAssetsPhase;
    assets: IncludedAsset[];
    error?: string;
    formatsMissing: boolean;
    tableFilesPartial?: boolean;
    onLoad: () => void;
    onCancel: () => void;
    loadDisabledReason?: string;
    names: Record<string, AssetNameEntry>;
    requestNames: (ids: string[]) => void;
}): JSX.Element {
    const { items, filterProps, paginationProps, collectionProps, filteredItemsCount } =
        useCollection(assets, {
            filtering: {
                filteringFunction: (item, text) => {
                    const needle = text.trim().toLowerCase();
                    return (
                        item.assetId.toLowerCase().includes(needle) ||
                        (names[item.assetId]?.name ?? "").toLowerCase().includes(needle)
                    );
                },
                empty: <Box textAlign="center">{`No ${Synonyms.assets} to show.`}</Box>,
                noMatch: <Box textAlign="center">{`No ${Synonyms.asset} matches.`}</Box>,
            },
            pagination: { pageSize: PAGE_SIZE },
            sorting: {},
        });

    // Names are read for the page on screen only.
    const shown = items.map((item) => item.assetId).join("|");
    useEffect(() => {
        requestNames(items.map((item) => item.assetId));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [shown]);

    const withTables = assets.filter((asset) => asset.tableFileCount > 0).length;
    const { ref: listRef, width: listWidth } = useContentWidth();
    const layout = includedLayout(listWidth);

    const listHeader = (
        <Header
            variant="h3"
            counter={phase === "ready" ? `(${assets.length})` : undefined}
            description={
                phase === "ready"
                    ? `${
                          tableFilesPartial ? "At least " : ""
                      }${withTables} with files that form data tables.`
                    : undefined
            }
            actions={
                phase === "loading" ? (
                    <Button onClick={onCancel}>Cancel</Button>
                ) : (
                    <Button
                        onClick={onLoad}
                        iconName={phase === "ready" ? "refresh" : undefined}
                        disabled={loadDisabledReason !== undefined}
                        disabledReason={loadDisabledReason}
                        data-testid="data-catalog-load-assets"
                    >
                        {phase === "ready" ? "Reload" : `Load ${Synonyms.assets}`}
                    </Button>
                )
            }
        >
            {`${Synonyms.Assets} included`}
        </Header>
    );
    const listFilter =
        phase === "ready" ? (
            <TextFilter
                {...filterProps}
                filteringPlaceholder={`Find an ${Synonyms.asset} by name or id`}
                filteringAriaLabel={`Filter the ${Synonyms.assets} included`}
                countText={`${filteredItemsCount ?? 0} matches`}
            />
        ) : undefined;
    const listPagination =
        phase === "ready" ? (
            <Pagination {...paginationProps} ariaLabels={paginationLabels} />
        ) : undefined;
    const listEmpty =
        phase === "idle" ? (
            <Box textAlign="center" color="text-body-secondary">
                {`Load the list to see the ${Synonyms.assets} with indexed files that a query searches. It runs two queries on the file index of this ${Synonyms.database}, and they count toward your query limits.`}
            </Box>
        ) : phase === "failed" ? (
            <Box textAlign="center">
                <StatusIndicator type="error">
                    {error ?? "The list could not be read."}
                </StatusIndicator>
            </Box>
        ) : (
            <Box textAlign="center">{`No ${Synonyms.assets} to show.`}</Box>
        );
    const nameLink = (item: IncludedAsset) => (
        <span title={item.assetId}>
            <Link href={assetDataCatalogTabHref(databaseId, item.assetId)}>
                {names[item.assetId]?.name ?? item.assetId}
            </Link>
        </span>
    );
    const columnDefinitions = [
        {
            id: "name",
            header: `${Synonyms.Asset} name`,
            cell: (item: IncludedAsset) => {
                const entry = names[item.assetId];
                return (
                    <span title={item.assetId}>
                        <Link href={assetDataCatalogTabHref(databaseId, item.assetId)}>
                            {entry?.name ?? item.assetId}
                        </Link>
                    </span>
                );
            },
        },
        {
            id: "assetId",
            header: `${Synonyms.Asset} id`,
            maxWidth: 200,
            cell: (item: IncludedAsset) => (
                <span
                    title={item.assetId}
                    data-testid="data-catalog-included-asset-id"
                    style={{
                        display: "block",
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                    }}
                >
                    {item.assetId}
                </span>
            ),
        },
        {
            id: "files",
            header: "Files",
            cell: (item: IncludedAsset) => item.fileCount,
        },
        {
            id: "tableFiles",
            header: "Files that form data tables",
            cell: (item: IncludedAsset) => tableFilesText(item, formatsMissing, tableFilesPartial),
        },
        {
            id: "cataloged",
            header: "Last catalogued",
            cell: (item: IncludedAsset) => formatTime(item.lastCataloged),
        },
    ];

    return (
        <SpaceBetween size="l" data-testid="data-catalog-database-overview">
            <SpaceBetween size="xs">
                <Box variant="h3">What is searched</Box>
                <Box data-testid="data-catalog-search-scope">
                    {`This page searches the file index of ${
                        truncated ? "at least " : ""
                    }${count} ${
                        count === 1 && !truncated ? Synonyms.asset : Synonyms.assets
                    } in ${databaseId} that ${
                        count === 1 && !truncated ? "has" : "have"
                    } a Data Catalog and that you may read.`}
                </Box>
                <Box color="text-body-secondary">{FILE_INDEX_EXPLANATION}</Box>
                {truncated && (
                    <Alert type="info" statusIconAriaLabel="Info" data-testid="data-catalog-cut">
                        {`More ${Synonyms.assets} exist than the limit this deployment sets for one query, so the count stops there. A rows or files query reads only the ${Synonyms.assets} inside that limit; a summary query, and so the ${Synonyms.Assets} included list below, is refused for this ${Synonyms.database}.`}
                    </Alert>
                )}
            </SpaceBetween>

            <SpaceBetween size="xs">
                <Box variant="h3">
                    <span id={HOW_COUNTED_ID}>How is this counted?</span>
                </Box>
                <ul style={{ margin: 0, paddingLeft: "20px" }}>
                    <li>{`The ${Synonyms.asset} is set for Data Catalog and has been catalogued.`}</li>
                    <li>{`The ${Synonyms.asset} is not archived.`}</li>
                    <li>{`You may read the ${Synonyms.database}, and the ${Synonyms.asset} when your role limits you to some ${Synonyms.assets}.`}</li>
                    <li>
                        {`An ${Synonyms.asset} in quarantine is counted, but a query leaves its files out of the results.`}
                    </li>
                    <li>
                        {`An ${Synonyms.asset} is counted before its files are in the file index: while its first catalog run is still building, or when it has no data file the catalog can read. It then has nothing a query can find.`}
                    </li>
                </ul>
                <Box color="text-body-secondary">
                    {`A file forms a data table when the catalog read it into at least one table (its table_names is not empty): Parquet, CSV, JSON Lines, MCAP, ROS 1 bag and ROS 2 .db3 bag files can. A ${Synonyms.asset} can be catalogued and still have no data table; its files are then in the file index only.`}
                </Box>
            </SpaceBetween>

            <SpaceBetween size="xs">
                {phase === "ready" && (
                    <Box data-testid="data-catalog-listed">
                        {`${listedSentence(
                            count,
                            truncated,
                            assets.length,
                            Synonyms.asset,
                            Synonyms.assets
                        )} A name shows as the id when you may not read the ${
                            Synonyms.asset
                        } itself.`}
                    </Box>
                )}
                <div ref={listRef} data-testid="data-catalog-included" data-layout={layout}>
                    {layout === "cards" ? (
                        <Cards
                            {...collectionProps}
                            trackBy="assetId"
                            items={items}
                            loading={phase === "loading"}
                            loadingText="Reading the file index"
                            header={listHeader}
                            filter={listFilter}
                            pagination={listPagination}
                            empty={listEmpty}
                            cardsPerRow={[{ cards: 1 }]}
                            cardDefinition={{
                                header: nameLink,
                                sections: [
                                    {
                                        id: "assetId",
                                        header: `${Synonyms.Asset} id`,
                                        content: (item: IncludedAsset) => (
                                            <span style={{ overflowWrap: "anywhere" }}>
                                                {item.assetId}
                                            </span>
                                        ),
                                    },
                                    {
                                        id: "files",
                                        header: "Files",
                                        content: (item: IncludedAsset) => item.fileCount,
                                    },
                                    {
                                        id: "tableFiles",
                                        header: "Files that form data tables",
                                        content: (item: IncludedAsset) =>
                                            tableFilesText(item, formatsMissing, tableFilesPartial),
                                    },
                                    {
                                        id: "cataloged",
                                        header: "Last catalogued",
                                        content: (item: IncludedAsset) =>
                                            formatTime(item.lastCataloged),
                                    },
                                ],
                            }}
                        />
                    ) : (
                        <Table
                            {...collectionProps}
                            variant="embedded"
                            wrapLines
                            trackBy="assetId"
                            items={items}
                            columnDisplay={[
                                { id: "name", visible: true },
                                { id: "assetId", visible: layout === "table" },
                                { id: "files", visible: true },
                                { id: "tableFiles", visible: true },
                                { id: "cataloged", visible: true },
                            ]}
                            loading={phase === "loading"}
                            loadingText="Reading the file index"
                            header={listHeader}
                            filter={listFilter}
                            pagination={listPagination}
                            empty={listEmpty}
                            columnDefinitions={columnDefinitions}
                        />
                    )}
                </div>
                {phase === "failed" && error && (
                    <Alert type="error" statusIconAriaLabel="Error">
                        {error}
                    </Alert>
                )}
                {phase === "ready" && formatsMissing && (
                    <Box color="text-body-secondary">
                        The files that form data tables could not be read; the file counts are still
                        correct.
                    </Box>
                )}
                {phase === "ready" && tableFilesPartial && (
                    <Box color="text-body-secondary" data-testid="data-catalog-table-files-partial">
                        {`The data table files were counted over the first ${INCLUDED_ASSETS_ROW_LIMIT.toLocaleString(
                            "en-US"
                        )} files of the index, so those counts are a lower bound.`}
                    </Box>
                )}
            </SpaceBetween>
        </SpaceBetween>
    );
}
