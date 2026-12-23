/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ButtonDropdown from "@cloudscape-design/components/button-dropdown";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Grid from "@cloudscape-design/components/grid";
import Header from "@cloudscape-design/components/header";
import Pagination from "@cloudscape-design/components/pagination";
import Select, { SelectProps } from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table, { TableProps } from "@cloudscape-design/components/table";
import TextContent from "@cloudscape-design/components/text-content";
import TextFilter from "@cloudscape-design/components/text-filter";
import { fetchBucketRegistrations, updateBucketRegistration } from "../services/APIService";
import { useFeaturesEnabled } from "../context/RuntimeConfigContext";
import { useAllowedRoutes } from "../features/orchestration/permissions/useAllowedRoutes";
import { usePageTitle } from "../hooks/usePageTitle";
import ListToolbar from "../components/list/ListToolbar";
import { byText, PAGE_SORTING_NOTE, useSortedItems } from "../components/list/tableSorting";
import { useLatestRequest } from "../components/compliance/listingFilters";
import {
    loadFailureMessage,
    pageReachable,
    tokenPagerCounts,
} from "../components/compliance/listingStates";
import Synonyms from "../synonyms";
import {
    BUCKET_LISTING_PAGE_SIZE,
    BUCKET_MANAGEMENT_TITLE,
    BucketActionId,
    BucketRegistration,
    CONFIGURATION_ROW_TEXT,
    featuresAllow,
    filterBucketRows,
    historyLine,
    isConfigurationRow,
    kmsKeyId,
    READ_ONLY_TEXT,
    REGISTER_ACTION,
    routeReason,
    RouteGate,
    rowActionStates,
    SOURCE_RUNTIME,
    SOURCE_STATIC,
    sourceLabel,
    statusDisplay,
    STATUS_FILTER_VALUES,
} from "../components/buckets/bucketRegistrations";
import {
    AccessPolicyModal,
    DeleteBucketModal,
    DisableBucketModal,
    EditBucketModal,
    locationText,
    ValidateBucketModal,
} from "../components/buckets/BucketModals";
import RegisterBucketWizard from "../components/buckets/RegisterBucketWizard";

type Dialog = {
    kind: "edit" | "delete" | "disable" | "validate" | "policy";
    bucket: BucketRegistration;
};

const ANY_SOURCE: SelectProps.Option = { value: "", label: "Any source" };
const SOURCE_OPTIONS: SelectProps.Option[] = [
    ANY_SOURCE,
    { value: SOURCE_STATIC, label: "Deployment configuration" },
    { value: SOURCE_RUNTIME, label: "Added at run time" },
];
const ANY_STATUS: SelectProps.Option = { value: "", label: "Any status" };
const STATUS_OPTIONS: SelectProps.Option[] = [
    ANY_STATUS,
    ...STATUS_FILTER_VALUES.map((value) => ({ value, label: statusDisplay(value).label })),
];

const breakAnywhere: React.CSSProperties = { overflowWrap: "anywhere" };

/**
 * Bucket Management: every bucket registration the role may read, from the deployment
 * configuration and added at run time, with the run-time registration actions. The list shows on
 * every deployment; without the RUNTIMEBUCKETS switch it is read-only and says so. Each action is
 * offered from the switch, the API's route listing and the row's state as the API answered it, and
 * the API decides each call: its refusal is shown as it answers.
 */
export default function BucketManagement() {
    usePageTitle(BUCKET_MANAGEMENT_TITLE);
    const enabledFeatures = useFeaturesEnabled();
    // The API's route decisions (fail closed while loading or after a failed check).
    const routes: RouteGate = useAllowedRoutes();
    const registerShown = featuresAllow(REGISTER_ACTION, enabledFeatures);
    const registerReason = routeReason(REGISTER_ACTION, routes);
    const readOnly = !registerShown;

    const [registering, setRegistering] = useState(false);
    const [dialog, setDialog] = useState<Dialog | null>(null);
    const [flashes, setFlashes] = useState<FlashbarProps.MessageDefinition[]>([]);

    const [rows, setRows] = useState<BucketRegistration[]>([]);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [tokens, setTokens] = useState<Record<number, string | undefined>>({});
    const [hasMore, setHasMore] = useState(false);
    const [currentPageIndex, setCurrentPageIndex] = useState(1);
    const [loadedPages, setLoadedPages] = useState(1);
    const [filterText, setFilterText] = useState("");
    const [source, setSource] = useState<SelectProps.Option>(ANY_SOURCE);
    const [status, setStatus] = useState<SelectProps.Option>(ANY_STATUS);
    const beginLoad = useLatestRequest();

    const flash = useCallback(
        (type: FlashbarProps.Type, content: string) =>
            setFlashes([
                {
                    id: `${Date.now()}`,
                    type,
                    content,
                    dismissible: true,
                    dismissLabel: "Dismiss message",
                    onDismiss: () => setFlashes([]),
                },
            ]),
        []
    );

    const loadPage = useCallback(
        async (pageNumber: number, startingToken: string | undefined) => {
            const isCurrent = beginLoad();
            setLoading(true);
            setLoadError(null);
            const result = await fetchBucketRegistrations({
                pageSize: BUCKET_LISTING_PAGE_SIZE,
                startingToken,
            });
            if (!isCurrent()) return;
            if (result[0] !== true) {
                setRows([]);
                setHasMore(false);
                setLoadError(result[1]);
            } else {
                const items: BucketRegistration[] = Array.isArray(result[1]?.Items)
                    ? result[1].Items
                    : [];
                setRows(items);
                const nextToken: string | undefined = result[1]?.NextToken || undefined;
                setLoadedPages((previous) => Math.max(previous, pageNumber + 1));
                if (nextToken) {
                    setTokens((previous) => ({ ...previous, [pageNumber + 1]: nextToken }));
                }
                setHasMore(!!nextToken);
            }
            setLoading(false);
        },
        [beginLoad]
    );

    // A reload restarts the walk: tokens of an earlier listing address rows that may have moved.
    const reload = useCallback(() => {
        setTokens({});
        setCurrentPageIndex(1);
        setLoadedPages(1);
        setHasMore(false);
        void loadPage(0, undefined);
    }, [loadPage]);

    useEffect(() => {
        reload();
    }, [reload]);

    const filtered = useMemo(
        () =>
            filterBucketRows(rows, {
                text: filterText,
                source: (source.value as string) || null,
                status: (status.value as string) || null,
            }),
        [rows, filterText, source, status]
    );
    const filtersActive = !!filterText || !!source.value || !!status.value;
    const clearFilters = () => {
        setFilterText("");
        setSource(ANY_SOURCE);
        setStatus(ANY_STATUS);
    };
    const { items: sortedItems, sortingProps } = useSortedItems(filtered);
    const isPaging = hasMore || currentPageIndex > 1;

    const done = (message: string) => {
        setDialog(null);
        flash("success", message);
        reload();
    };

    const enable = async (bucket: BucketRegistration) => {
        const result = await updateBucketRegistration({
            bucketId: bucket.bucketId,
            status: "active",
        });
        if (result[0] !== true) {
            flash("error", result[1]);
            return;
        }
        flash("success", result[1]?.message || `${locationText(bucket)} is enabled.`);
        reload();
    };

    const onAction = (id: BucketActionId, bucket: BucketRegistration) => {
        if (id === "enable") {
            void enable(bucket);
        } else if (id === "edit") {
            setDialog({ kind: "edit", bucket });
        } else {
            setDialog({ kind: id, bucket });
        }
    };

    const columnDefinitions: TableProps.ColumnDefinition<BucketRegistration>[] = [
        {
            id: "bucket",
            header: "Bucket",
            sortingField: "bucketName",
            sortingComparator: byText((row) => row.bucketName),
            cell: (row) => (
                <SpaceBetween size="xxxs">
                    <span style={breakAnywhere}>{row.bucketName}</span>
                    {row.duplicateOfBucketId && (
                        <Box
                            variant="small"
                            color="text-body-secondary"
                            data-testid="bucket-duplicate"
                        >
                            <span style={breakAnywhere}>
                                {`Same location as ${row.duplicateOfBucketId}`}
                            </span>
                        </Box>
                    )}
                </SpaceBetween>
            ),
        },
        {
            id: "prefix",
            header: "Prefix",
            sortingField: "baseAssetsPrefix",
            sortingComparator: byText((row) => row.baseAssetsPrefix),
            cell: (row) => <span style={breakAnywhere}>{row.baseAssetsPrefix || "/"}</span>,
        },
        {
            id: "region",
            header: "Region",
            sortingField: "bucketRegion",
            sortingComparator: byText((row) => row.bucketRegion),
            cell: (row) => row.bucketRegion || "-",
        },
        {
            id: "source",
            header: "Source",
            sortingField: "source",
            sortingComparator: byText((row) => sourceLabel(row)),
            cell: (row) => sourceLabel(row),
        },
        {
            id: "status",
            header: "Status",
            sortingField: "status",
            sortingComparator: byText((row) => statusDisplay(row.status).label),
            cell: (row) => {
                const display = statusDisplay(row.status);
                return (
                    <StatusIndicator type={display.type} wrapText={false}>
                        {display.label}
                    </StatusIndicator>
                );
            },
        },
        {
            id: "layout",
            header: "Layout",
            sortingField: "assetLayout",
            sortingComparator: byText((row) => row.assetLayout),
            cell: (row) => <span style={breakAnywhere}>{row.assetLayout || "-"}</span>,
        },
        {
            id: "fallbackDatabase",
            header: `Fallback ${Synonyms.database}`,
            sortingField: "defaultSyncDatabaseId",
            sortingComparator: byText((row) => row.defaultSyncDatabaseId),
            cell: (row) => <span style={breakAnywhere}>{row.defaultSyncDatabaseId || "-"}</span>,
        },
        {
            id: "default",
            header: "VAMS default",
            cell: (row) => (row.isDefault ? "Yes" : "-"),
        },
        {
            id: "accelerated",
            header: "Accelerated",
            cell: (row) => (row.isAccelerated ? "Yes" : "-"),
        },
        {
            id: "kmsKey",
            header: "KMS key",
            cell: (row) =>
                row.bucketKmsKeyArn ? (
                    <span style={breakAnywhere} title={row.bucketKmsKeyArn}>
                        {kmsKeyId(row.bucketKmsKeyArn)}
                    </span>
                ) : (
                    "-"
                ),
        },
        {
            id: "history",
            header: "History",
            cell: (row) => historyLine(row) || "-",
        },
    ];
    if (!readOnly) {
        columnDefinitions.push({
            id: "actions",
            header: "Actions",
            cell: (row) => {
                if (isConfigurationRow(row)) {
                    return (
                        <Box variant="small" color="text-body-secondary">
                            {CONFIGURATION_ROW_TEXT}
                        </Box>
                    );
                }
                const states = rowActionStates(row, enabledFeatures, routes);
                if (states.length === 0) return "-";
                return (
                    <ButtonDropdown
                        variant="icon"
                        ariaLabel={`Actions for ${locationText(row)}`}
                        expandToViewport
                        items={states.map(({ action, disabledReason }) => ({
                            id: action.id,
                            text: action.label,
                            disabled: !!disabledReason,
                            disabledReason,
                        }))}
                        onItemClick={({ detail }) => onAction(detail.id as BucketActionId, row)}
                    />
                );
            },
        });
    }

    const header = (
        <Header
            counter={
                filtersActive
                    ? `(${filtered.length}/${rows.length}${hasMore ? "+" : ""})`
                    : `(${rows.length}${hasMore ? "+" : ""})`
            }
            description={
                `The Amazon S3 buckets and prefixes VAMS keeps ${Synonyms.assets} in.` +
                (isPaging
                    ? ` The search and filters cover the page shown. ${PAGE_SORTING_NOTE}`
                    : "")
            }
            actions={
                registerShown ? (
                    <Button
                        variant="primary"
                        disabled={!!registerReason}
                        disabledReason={registerReason}
                        onClick={() => setRegistering(true)}
                        data-testid="register-bucket-button"
                    >
                        {REGISTER_ACTION.label}
                    </Button>
                ) : undefined
            }
        >
            Buckets
        </Header>
    );

    const empty = loadError ? (
        <Box textAlign="center" color="inherit" padding="s">
            <b>The buckets could not be loaded</b>
        </Box>
    ) : filtersActive ? (
        <Box textAlign="center" color="inherit">
            <b>No matches</b>
            <Box padding={{ bottom: "s" }} variant="p" color="inherit">
                No bucket on this page matches the filters.
            </Box>
            <Button onClick={clearFilters}>Clear filters</Button>
        </Box>
    ) : (
        <Box textAlign="center" color="inherit">
            <b>No buckets</b>
            <Box padding={{ bottom: "s" }} variant="p" color="inherit">
                No bucket registration is visible to your role.
            </Box>
        </Box>
    );

    return (
        <Box padding={{ top: "m", horizontal: "l" }}>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <div>
                    <TextContent>
                        <h1>{BUCKET_MANAGEMENT_TITLE}</h1>
                    </TextContent>
                </div>
            </Grid>
            <Grid gridDefinition={[{ colspan: 12 }]}>
                <SpaceBetween size="m">
                    {flashes.length > 0 && <Flashbar items={flashes} />}
                    {readOnly && (
                        <Alert
                            type="info"
                            statusIconAriaLabel="Info"
                            data-testid="bucket-read-only"
                        >
                            {READ_ONLY_TEXT}
                        </Alert>
                    )}
                    {registering ? (
                        <RegisterBucketWizard
                            routes={routes}
                            onCancel={(registered) => {
                                setRegistering(false);
                                if (registered) {
                                    flash(
                                        "info",
                                        `${locationText(
                                            registered
                                        )} is registered as pending. Validate and enable it from the list.`
                                    );
                                }
                                reload();
                            }}
                            onFinished={(message) => {
                                setRegistering(false);
                                flash("success", message);
                                reload();
                            }}
                        />
                    ) : (
                        <>
                            {loadError && (
                                <Alert
                                    type="error"
                                    statusIconAriaLabel="Error"
                                    data-testid="bucket-load-error"
                                    action={<Button onClick={reload}>Retry</Button>}
                                >
                                    {loadFailureMessage("the buckets", loadError)}
                                </Alert>
                            )}
                            <Table<BucketRegistration>
                                variant="container"
                                data-testid="bucket-table"
                                loading={loading}
                                loadingText="Loading buckets"
                                items={sortedItems as BucketRegistration[]}
                                trackBy="bucketId"
                                wrapLines
                                columnDefinitions={columnDefinitions}
                                {...sortingProps}
                                header={header}
                                empty={empty}
                                filter={
                                    <ListToolbar
                                        search={
                                            <TextFilter
                                                filteringText={filterText}
                                                filteringPlaceholder="Find buckets"
                                                filteringAriaLabel="Find buckets"
                                                onChange={({ detail }) =>
                                                    setFilterText(detail.filteringText)
                                                }
                                            />
                                        }
                                        onRefresh={reload}
                                        refreshing={loading}
                                        refreshLabel="Refresh buckets"
                                        filters={
                                            <>
                                                <Select
                                                    selectedOption={source}
                                                    options={SOURCE_OPTIONS}
                                                    onChange={({ detail }) =>
                                                        setSource(detail.selectedOption)
                                                    }
                                                    ariaLabel="Filter by source"
                                                    data-testid="bucket-source-filter"
                                                />
                                                <Select
                                                    selectedOption={status}
                                                    options={STATUS_OPTIONS}
                                                    onChange={({ detail }) =>
                                                        setStatus(detail.selectedOption)
                                                    }
                                                    ariaLabel="Filter by status"
                                                    data-testid="bucket-status-filter"
                                                />
                                            </>
                                        }
                                    />
                                }
                                pagination={
                                    <Pagination
                                        currentPageIndex={currentPageIndex}
                                        {...tokenPagerCounts(tokens, loadedPages)}
                                        disabled={loading}
                                        onChange={({ detail }) => {
                                            const index = detail.currentPageIndex;
                                            if (!pageReachable(tokens, index)) return;
                                            setCurrentPageIndex(index);
                                            void loadPage(index - 1, tokens[index - 1]);
                                        }}
                                        ariaLabels={{
                                            nextPageLabel: "Next page of buckets",
                                            previousPageLabel: "Previous page of buckets",
                                            pageLabel: (page) => `Page ${page} of buckets`,
                                        }}
                                    />
                                }
                            />
                        </>
                    )}
                </SpaceBetween>
            </Grid>
            {dialog?.kind === "edit" && (
                <EditBucketModal
                    bucket={dialog.bucket}
                    onDismiss={() => setDialog(null)}
                    onDone={done}
                />
            )}
            {dialog?.kind === "delete" && (
                <DeleteBucketModal
                    bucket={dialog.bucket}
                    onDismiss={() => setDialog(null)}
                    onDone={done}
                />
            )}
            {dialog?.kind === "disable" && (
                <DisableBucketModal
                    bucket={dialog.bucket}
                    onDismiss={() => setDialog(null)}
                    onDone={done}
                />
            )}
            {dialog?.kind === "policy" && (
                <AccessPolicyModal bucket={dialog.bucket} onDismiss={() => setDialog(null)} />
            )}
            {dialog?.kind === "validate" && (
                <ValidateBucketModal
                    bucket={dialog.bucket}
                    onDismiss={() => {
                        setDialog(null);
                        reload();
                    }}
                    runDisabledReason={
                        rowActionStates(dialog.bucket, enabledFeatures, routes).find(
                            (state) => state.action.id === "validate"
                        )?.disabledReason
                    }
                />
            )}
            <div style={{ paddingBottom: "20px" }} />
        </Box>
    );
}
