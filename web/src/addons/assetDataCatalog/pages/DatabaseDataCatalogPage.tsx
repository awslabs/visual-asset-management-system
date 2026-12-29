/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Button from "@cloudscape-design/components/button";
import Grid from "@cloudscape-design/components/grid";
import Link from "@cloudscape-design/components/link";
import Multiselect from "@cloudscape-design/components/multiselect";
import FormField from "@cloudscape-design/components/form-field";
import SegmentedControl from "@cloudscape-design/components/segmented-control";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import TextContent from "@cloudscape-design/components/text-content";
import Synonyms from "../../../synonyms";
import { usePageTitle } from "../../../hooks/usePageTitle";
import { useAssetPageAccess } from "../../../hooks/useAssetPageAccess";
import { useAllowedRoutes } from "../../../features/orchestration/permissions/useAllowedRoutes";
import {
    getDatabaseDataCatalogSchema,
    type DataCatalogApiFailure,
    type DataCatalogSchemaTable,
} from "../api/assetDataCatalogAPIService";
import DataCatalogPanel from "../DataCatalogPanel";
import DatabaseOverview, { HOW_COUNTED_ID } from "../DatabaseOverview";
import {
    ASSET_FILTER_MAX,
    countSentence,
    splitAssetFilter,
    withAssetFilter,
} from "../includedAssets";
import { useAssetNames } from "../useAssetNames";
import { useIncludedAssets } from "../useIncludedAssets";
import {
    DATABASE_PAGE_TITLE,
    DATABASE_NOT_ALLOWED_MESSAGE,
    databaseQueryScopeText,
    DATABASE_QUERY_DENIED_MESSAGE,
    DATA_CATALOG_API_ROUTES,
    DATA_CATALOG_CAPABILITY_ID,
} from "../constants";
import { LOGICAL_TABLES_TRUNCATED_TEXT } from "../assetCoverage";
import { routeDisabledReason } from "../../../features/orchestration/permissions/routeDisabledReason";
import { fetchDatabase } from "../../../services/APIService";

type DatabaseView = "overview" | "tables" | "query";

const DatabaseDataCatalogPage: React.FC = () => {
    const { databaseId = "" } = useParams<{ databaseId: string }>();
    usePageTitle(databaseId, DATABASE_PAGE_TITLE);
    const { loading, failed, can } = useAllowedRoutes({ databaseId });
    const { canOpenDatabaseAssets } = useAssetPageAccess({ databaseId });

    const [tables, setTables] = useState<DataCatalogSchemaTable[] | null>(null);
    const [catalogedAssetCount, setCatalogedAssetCount] = useState<number | null>(null);
    const [catalogedAssetCountTruncated, setTruncated] = useState(false);
    const [tablesTruncated, setTablesTruncated] = useState(false);
    const [picked, setPicked] = useState<DatabaseView | null>(null);
    const [selectedAssets, setSelectedAssets] = useState<string[]>([]);
    const panelOpened = useRef(false);
    const [scrollToHow, setScrollToHow] = useState(0);
    const included = useIncludedAssets(databaseId);
    const { names, request: requestNames } = useAssetNames(databaseId);
    const [failure, setFailure] = useState<DataCatalogApiFailure | null>(null);
    const [reading, setReading] = useState(false);
    // Whether the database's own record (as the API returned it) allows the capability: null until read, and
    // left null when the record cannot be read, so the page never claims more than the API said.
    const [databaseAllows, setDatabaseAllows] = useState<boolean | null>(null);

    useEffect(() => {
        let cancelled = false;
        if (!databaseId) return undefined;
        fetchDatabase({ databaseId }).then((record: any) => {
            if (cancelled || !record || !Array.isArray(record.allowedAssetCapabilities)) return;
            setDatabaseAllows(record.allowedAssetCapabilities.includes(DATA_CATALOG_CAPABILITY_ID));
        });
        return () => {
            cancelled = true;
        };
    }, [databaseId]);

    // Nothing is read while the listing loads; a listing that cannot be read lets the API answer.
    const decided = !loading;
    const noAccess = decided && !failed && !can("GET", DATA_CATALOG_API_ROUTES.databaseSchema);

    const load = useCallback(async () => {
        setReading(true);
        setFailure(null);
        const [ok, body] = await getDatabaseDataCatalogSchema(databaseId);
        setReading(false);
        if (ok) {
            setTables(body.tables);
            setCatalogedAssetCount(body.catalogedAssetCount);
            setTruncated(body.catalogedAssetCountTruncated === true);
            setTablesTruncated(body.logicalTablesTruncated === true);
        } else {
            setFailure(body);
        }
    }, [databaseId]);

    useEffect(() => {
        if (!decided || noAccess || !databaseId) return;
        load();
    }, [decided, noAccess, databaseId, load]);

    // "How is this counted?" scrolls once Overview has rendered; the timer goes with the page.
    useEffect(() => {
        if (scrollToHow === 0) return undefined;
        const timer = setTimeout(
            () => document.getElementById(HOW_COUNTED_ID)?.scrollIntoView?.({ block: "start" }),
            0
        );
        return () => clearTimeout(timer);
    }, [scrollToHow]);

    const count = catalogedAssetCount ?? 0;
    // Query when there is something to search; Overview explains an empty database.
    const view: DatabaseView = picked ?? (count > 0 ? "query" : "overview");
    if (view !== "overview") panelOpened.current = true;
    const loadReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.databaseQueries),
        DATABASE_QUERY_DENIED_MESSAGE
    );
    const tooManySelected = selectedAssets.length > ASSET_FILTER_MAX;
    const showHowCounted = () => {
        setPicked("overview");
        setScrollToHow((n) => n + 1);
    };

    const assetFilter = (
        <FormField
            label={`${Synonyms.Assets} to search`}
            description={`All ${Synonyms.assets} are searched unless you pick some here. A pick adds the condition asset_id is one of them.`}
            errorText={
                tooManySelected
                    ? `Pick at most ${ASSET_FILTER_MAX} ${Synonyms.assets}, or clear the pick to search all of them.`
                    : undefined
            }
        >
            {included.phase === "ready" ? (
                <Multiselect
                    selectedOptions={selectedAssets.map((id) => ({
                        value: id,
                        label: names[id]?.name ?? id,
                    }))}
                    onChange={({ detail }) =>
                        setSelectedAssets(detail.selectedOptions.map((o) => o.value as string))
                    }
                    options={included.assets.map((asset) => ({
                        value: asset.assetId,
                        label: names[asset.assetId]?.name ?? asset.assetId,
                        description: names[asset.assetId]?.name ? asset.assetId : undefined,
                    }))}
                    filteringType="auto"
                    placeholder={`All ${Synonyms.assets}`}
                    selectedAriaLabel="Selected"
                    deselectAriaLabel={(option) => `Remove ${option.label}`}
                    tokenLimit={3}
                    data-testid="data-catalog-asset-filter"
                />
            ) : (
                <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                    <Box
                        color="text-body-secondary"
                        data-testid="data-catalog-asset-filter-summary"
                    >
                        {selectedAssets.length > 0
                            ? `Searching ${selectedAssets.length} picked ${
                                  selectedAssets.length === 1 ? Synonyms.asset : Synonyms.assets
                              }.`
                            : `Searching all ${Synonyms.assets}.`}
                    </Box>
                    {selectedAssets.length > 0 && (
                        <Button variant="inline-link" onClick={() => setSelectedAssets([])}>
                            Clear the pick
                        </Button>
                    )}
                    <Button
                        onClick={included.load}
                        loading={included.phase === "loading"}
                        disabled={loadReason !== undefined}
                        disabledReason={loadReason}
                    >
                        {`Load the ${Synonyms.assets} to pick from`}
                    </Button>
                </SpaceBetween>
            )}
        </FormField>
    );

    const failureText = failure
        ? failure.status === 403 && !failure.blocked
            ? DATABASE_QUERY_DENIED_MESSAGE
            : failure.message
        : null;

    return (
        <div data-testid="data-catalog-database-page">
            <Box padding={{ top: "m", horizontal: "l" }}>
                <SpaceBetween size="m">
                    <BreadcrumbGroup
                        ariaLabel="Breadcrumbs"
                        items={
                            canOpenDatabaseAssets
                                ? [
                                      { text: Synonyms.Databases, href: "#/databases" },
                                      {
                                          text: databaseId,
                                          href: `#/databases/${databaseId}/assets/`,
                                      },
                                      { text: DATABASE_PAGE_TITLE, href: "" },
                                  ]
                                : [
                                      { text: Synonyms.Databases, href: "#/databases" },
                                      { text: `${databaseId} ${DATABASE_PAGE_TITLE}`, href: "" },
                                  ]
                        }
                    />
                    <Grid gridDefinition={[{ colspan: 12 }]}>
                        <TextContent>
                            <h1>{DATABASE_PAGE_TITLE}</h1>
                            <p>
                                {`Search the files of every ${Synonyms.asset} in this ${Synonyms.database} that has a Data Catalog. Results include only ${Synonyms.assets} you may read.`}
                            </p>
                        </TextContent>
                    </Grid>
                    {noAccess ? (
                        <Alert
                            type="info"
                            statusIconAriaLabel="Info"
                            data-testid="data-catalog-no-access"
                        >
                            {DATABASE_QUERY_DENIED_MESSAGE}
                        </Alert>
                    ) : (
                        <>
                            {databaseAllows === false && (
                                <Alert
                                    type="info"
                                    statusIconAriaLabel="Info"
                                    header={`This ${Synonyms.database} does not allow Data Catalog`}
                                    data-testid="data-catalog-database-not-allowed"
                                >
                                    {DATABASE_NOT_ALLOWED_MESSAGE}
                                </Alert>
                            )}
                            {failureText && (
                                <Alert
                                    type="error"
                                    statusIconAriaLabel="Error"
                                    action={
                                        failure?.unanswered ? (
                                            <Button onClick={load}>Retry</Button>
                                        ) : undefined
                                    }
                                >
                                    {failureText}
                                </Alert>
                            )}
                            {reading && !tables && (
                                <StatusIndicator type="loading">Loading</StatusIndicator>
                            )}
                            {tables && (
                                <SpaceBetween size="s">
                                    <SpaceBetween
                                        direction="horizontal"
                                        size="xs"
                                        alignItems="center"
                                    >
                                        <Box
                                            color="text-body-secondary"
                                            data-testid="data-catalog-count"
                                        >
                                            {countSentence(
                                                count,
                                                catalogedAssetCountTruncated,
                                                Synonyms.asset,
                                                Synonyms.assets,
                                                Synonyms.database
                                            )}
                                        </Box>
                                        <Link
                                            onFollow={(event) => {
                                                event.preventDefault();
                                                showHowCounted();
                                            }}
                                            href="#"
                                        >
                                            How is this counted?
                                        </Link>
                                    </SpaceBetween>
                                    <SegmentedControl
                                        selectedId={view}
                                        onChange={({ detail }) =>
                                            setPicked(detail.selectedId as DatabaseView)
                                        }
                                        label="Data Catalog view"
                                        options={[
                                            { id: "overview", text: "Overview" },
                                            { id: "tables", text: "Tables" },
                                            { id: "query", text: "Query" },
                                        ]}
                                    />
                                    {view === "overview" && (
                                        <DatabaseOverview
                                            databaseId={databaseId}
                                            count={count}
                                            truncated={catalogedAssetCountTruncated}
                                            phase={included.phase}
                                            assets={included.assets}
                                            error={included.error}
                                            formatsMissing={included.formatsMissing}
                                            tableFilesPartial={included.tableFilesPartial}
                                            onLoad={included.load}
                                            onCancel={included.cancel}
                                            loadDisabledReason={loadReason}
                                            names={names}
                                            requestNames={requestNames}
                                        />
                                    )}
                                    {/* Tables and Query mount when first shown, then stay mounted (hidden on Overview), so the form and results survive a switch. */}
                                    {panelOpened.current && (
                                        <div hidden={view === "overview"}>
                                            {view === "query" && (
                                                <Box
                                                    color="text-body-secondary"
                                                    data-testid="data-catalog-query-scope"
                                                >
                                                    {databaseQueryScopeText(
                                                        tables.some((t) => t.table !== "file_index")
                                                    )}
                                                </Box>
                                            )}
                                            {tablesTruncated && view !== "overview" && (
                                                <Box
                                                    color="text-body-secondary"
                                                    data-testid="data-catalog-tables-truncated"
                                                >
                                                    {LOGICAL_TABLES_TRUNCATED_TEXT}
                                                </Box>
                                            )}
                                            <DataCatalogPanel
                                                scope={{ kind: "database", databaseId }}
                                                tables={tables}
                                                view={view === "tables" ? "tables" : "query"}
                                                // "Query this table" in the Tables view opens Query.
                                                onViewChange={(next) => setPicked(next)}
                                                queryHeader={assetFilter}
                                                transformRequest={(request) =>
                                                    withAssetFilter(request, selectedAssets)
                                                }
                                                onRestoreRequest={(request) => {
                                                    const split = splitAssetFilter(request);
                                                    setSelectedAssets(split.assetIds);
                                                    return split.request;
                                                }}
                                                runBlockedReason={
                                                    tooManySelected
                                                        ? `Pick at most ${ASSET_FILTER_MAX} ${Synonyms.assets}.`
                                                        : undefined
                                                }
                                                assetNames={names}
                                                requestAssetNames={requestNames}
                                            />
                                        </div>
                                    )}
                                </SpaceBetween>
                            )}
                        </>
                    )}
                </SpaceBetween>
            </Box>
        </div>
    );
};

export default DatabaseDataCatalogPage;
