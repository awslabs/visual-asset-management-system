/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
import SegmentedControl from "@cloudscape-design/components/segmented-control";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator, {
    type StatusIndicatorProps,
} from "@cloudscape-design/components/status-indicator";
import type { AssetTabProps } from "../addonAssetTabs";
import Synonyms from "../../synonyms";
import {
    useBucketDisconnected,
    BUCKET_DISCONNECTED_REASON,
} from "../../context/BucketDisconnectedContext";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import { useToast } from "../../features/orchestration/components/ToastProvider";
import { useWebRouteAllowed } from "../../hooks/useWebRouteAllowed";
import {
    getAssetDataCatalogStatus,
    reprocessAssetDataCatalog,
    type DataCatalogApiFailure,
    type DataCatalogAssetStatus,
    type DataCatalogSchemaTable,
} from "./api/assetDataCatalogAPIService";
import DataCatalogPanel from "./DataCatalogPanel";
import TopicHealthPanel from "./TopicHealthPanel";
import Ros2JobsPanel from "./Ros2JobsPanel";
import PlaybackHost from "./playback/PlaybackHost";
import RefreshFailedLine from "./RefreshFailedLine";
import { getCachedAssetStatus, setCachedAssetStatus } from "./dataCatalogStatusCache";
import {
    DATABASE_DATA_CATALOG_WEB_ROUTE,
    DATA_CATALOG_API_ROUTES,
    DATA_CATALOG_POLL_WINDOW_MS,
    FAILURE_REASON_TEXT,
    REPROCESS_DENIED_MESSAGE,
    NOT_SET_TEXT,
    REPROCESS_OUTCOME_UNKNOWN_MESSAGE,
    SETTING_UP_TEXT,
    UNKNOWN_FAILURE_REASON_TEXT,
    databasePageHref,
    isRos2HealthStatsFeatureEnabled,
    isRos2JobsFeatureEnabled,
    nextPollDelayMs,
    noTableNoLiveFilesText,
    noTableRootFilesText,
    noTableSkippedFilesText,
} from "./constants";

const FILE_INDEX = "file_index";

type CatalogView = "overview" | "tables" | "query" | "topics" | "ros2Jobs" | "playback";

const ALREADY_BUILDING_REASON = `A reprocess is already running for this ${Synonyms.asset}.`;

/** The schema source in words; an unknown value is shown as the API sent it. */
const SCHEMA_SOURCE_TEXT: Record<string, string> = {
    user: "Declared in .vams-catalog/schema.json",
    inferred: "Inferred from the files",
};
const ALREADY_QUEUED_MESSAGE = `A reprocess is already queued for this ${Synonyms.asset}.`;

const STATUS_TEXT: Record<string, { type: StatusIndicatorProps.Type; text: string }> = {
    notEnabled: { type: "stopped", text: "Not enabled" },
    // Not a status the API sends: the capability is set and the first run has not started (see settingUp).
    settingUp: { type: "pending", text: "Setting up" },
    deregistered: { type: "stopped", text: "Removed" },
    building: { type: "in-progress", text: "Building" },
    ready: { type: "success", text: "Ready" },
    failed: { type: "error", text: "Failed" },
};

/** The text a failed Reprocess shows: the API's own sentence, or the permission sentence for a plain 403. */
function reprocessFailureText(failure: DataCatalogApiFailure): string {
    if (failure.unanswered) return REPROCESS_OUTCOME_UNKNOWN_MESSAGE;
    if (failure.status === 403 && !failure.blocked) return REPROCESS_DENIED_MESSAGE;
    return failure.message;
}

const DataCatalogTab: React.FC<AssetTabProps> = ({
    databaseId,
    assetId,
    isActive,
    isDistributable,
}) => {
    const bucketDisconnected = useBucketDisconnected();
    const { notify } = useToast();
    const { loading, failed, can } = useAllowedRoutes({ databaseId, assetId });
    const databasePageAllowed = useWebRouteAllowed(DATABASE_DATA_CATALOG_WEB_ROUTE);

    const [status, setStatus] = useState<DataCatalogAssetStatus | undefined>(() =>
        getCachedAssetStatus(databaseId, assetId)
    );
    const [firstReadFailure, setFirstReadFailure] = useState<DataCatalogApiFailure | null>(null);
    const [refreshFailure, setRefreshFailure] = useState<DataCatalogApiFailure | null>(null);
    const [actionMessage, setActionMessage] = useState<string | null>(null);
    const [reprocessing, setReprocessing] = useState(false);
    const [pollExpired, setPollExpired] = useState(false);
    // Bumped to restart polling (a Reprocess, a manual Refresh).
    const [pollRun, setPollRun] = useState(0);
    const [reading, setReading] = useState(false);
    const mounted = useRef(true);
    // Set when a reprocess is queued: the last build seen then, so an answer that still describes
    // that build (the launcher has not marked the asset building yet) is not shown as the result.
    const awaitingRun = useRef<{ completedAt?: string | null; generation?: number | null } | null>(
        null
    );
    const readController = useRef<AbortController | null>(null);
    // The view the user picked; until then the default follows the status.
    const [pickedView, setPickedView] = useState<CatalogView | null>(null);
    // Set once Tables or Query was shown: the panel (and its schema read) mounts only then.
    const panelOpened = useRef(false);
    // Set once Topics was shown: its one read starts then, not with the tab.
    const topicsOpened = useRef(false);
    const topicsOffered = isRos2HealthStatsFeatureEnabled();
    // Set once ROS 2 jobs was shown: its list read starts then, not with the tab.
    const ros2JobsOpened = useRef(false);
    const ros2JobsOffered = isRos2JobsFeatureEnabled();
    // Set once Playback was shown: its panes mount then and stay (hidden) so the playhead is kept.
    const playbackOpened = useRef(false);

    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
            readController.current?.abort();
        };
    }, []);

    /** One read of the status route; true when it answered. */
    const readStatus = useCallback(async (): Promise<boolean> => {
        readController.current?.abort();
        const controller = new AbortController();
        readController.current = controller;
        const [ok, body] = await getAssetDataCatalogStatus(databaseId, assetId, {
            signal: controller.signal,
        });
        if (controller.signal.aborted || !mounted.current) return false;
        if (ok) {
            const before = awaitingRun.current;
            if (before) {
                if (body.catalogStatus === "building") {
                    awaitingRun.current = null;
                } else if (
                    body.lastCatalogCompletedAt === before.completedAt &&
                    body.generation === before.generation
                ) {
                    // Still the build that predates the request: the new run has not started.
                    setStatus({ ...body, catalogStatus: "building", failureReason: null });
                    setFirstReadFailure(null);
                    setRefreshFailure(null);
                    return true;
                } else {
                    awaitingRun.current = null;
                }
            }
            setCachedAssetStatus(databaseId, assetId, body);
            setStatus(body);
            setFirstReadFailure(null);
            setRefreshFailure(null);
            return true;
        }
        setRefreshFailure(body);
        setFirstReadFailure((previous) => previous ?? body);
        return false;
    }, [databaseId, assetId]);

    // The first read, when the tab predicate left nothing cached. A cached answer that says the catalog is still
    // being set up is not trusted for long: the poll below reads it again within a second.
    useEffect(() => {
        if (status) return;
        setReading(true);
        readStatus().finally(() => {
            if (mounted.current) setReading(false);
        });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    // The API reports the capability but the catalog has no record yet: the first run has not started.
    // A deregistered catalog whose capability was added again is the same: a new first run is due.
    const settingUp =
        status?.capabilityEnabled === true &&
        (status.catalogStatus === "notEnabled" || status.catalogStatus === "deregistered");
    const building = status?.catalogStatus === "building";
    // Poll while building and while setting up, so the views open without a manual refresh.
    const polling = building || settingUp;

    // The tables the panel is handed: the same array while their names are the same, so a
    // re-render or a status poll gives the panel nothing new to react to.
    const panelTablesKey = (status?.tables ?? [])
        .filter((t) => t.table !== FILE_INDEX)
        .map((t) => `${t.table}:${t.source}`)
        .join("|");
    const stablePanelTables = useMemo<DataCatalogSchemaTable[]>(
        () => [
            { table: FILE_INDEX, source: "extract", columns: [] },
            ...(status?.tables ?? [])
                .filter((t) => t.table !== FILE_INDEX)
                .map((t) => ({ table: t.table, source: t.source, columns: [] })),
        ],
        // panelTablesKey stands for the table names and sources.
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [panelTablesKey]
    );

    // Poll while building: 1, 2, 4, 8, then 10 s, for up to the poll window.
    useEffect(() => {
        if (!polling || !isActive || bucketDisconnected) return;
        let cancelled = false;
        let timer: ReturnType<typeof setTimeout> | undefined;
        let attempt = 0;
        let elapsed = 0;
        setPollExpired(false);
        const schedule = () => {
            const delay = nextPollDelayMs(attempt);
            if (elapsed + delay > DATA_CATALOG_POLL_WINDOW_MS) {
                if (!cancelled) setPollExpired(true);
                return;
            }
            timer = setTimeout(async () => {
                elapsed += delay;
                attempt += 1;
                await readStatus();
                if (!cancelled) schedule();
            }, delay);
        };
        schedule();
        return () => {
            cancelled = true;
            if (timer) clearTimeout(timer);
            readController.current?.abort();
        };
    }, [polling, isActive, bucketDisconnected, pollRun, readStatus]);

    const onRefresh = async () => {
        awaitingRun.current = null;
        setReading(true);
        await readStatus();
        if (!mounted.current) return;
        setReading(false);
        setPollRun((n) => n + 1);
    };

    const onReprocess = async () => {
        setReprocessing(true);
        setActionMessage(null);
        const [ok, body] = await reprocessAssetDataCatalog(databaseId, assetId);
        if (!mounted.current) return;
        setReprocessing(false);
        if (ok) {
            if (status) {
                awaitingRun.current = {
                    completedAt: status.lastCatalogCompletedAt,
                    generation: status.generation,
                };
            }
            if (body.status === "alreadyQueued") notify("info", ALREADY_QUEUED_MESSAGE);
            else notify("success", `A reprocess was queued for this ${Synonyms.asset}.`);
            setStatus((previous) =>
                previous
                    ? { ...previous, catalogStatus: "building", failureReason: null }
                    : previous
            );
            setPollRun((n) => n + 1);
            return;
        }
        const text = reprocessFailureText(body);
        setActionMessage(text);
        notify("error", text, { duration: 0 });
        // A start that got no reply may have reached the API: read the status once.
        if (body.unanswered) await readStatus();
    };

    if (!status) {
        if (reading) {
            return (
                <Box padding={{ vertical: "l" }}>
                    <StatusIndicator type="loading">Loading Data Catalog status</StatusIndicator>
                </Box>
            );
        }
        return (
            <Container header={<Header variant="h2">Data Catalog</Header>}>
                <SpaceBetween size="s">
                    <Alert type="error" statusIconAriaLabel="Error">
                        {firstReadFailure?.message ?? "The Data Catalog status could not be read."}
                    </Alert>
                    <Button onClick={onRefresh} iconName="refresh">
                        Refresh
                    </Button>
                </SpaceBetween>
            </Container>
        );
    }

    const indicator = STATUS_TEXT[settingUp ? "settingUp" : status.catalogStatus] ?? {
        type: "info" as StatusIndicatorProps.Type,
        text: status.catalogStatus,
    };
    const dataTables = status.tables.filter((t) => t.table !== FILE_INDEX);
    const failureText =
        status.catalogStatus === "failed"
            ? (status.failureReason && FAILURE_REASON_TEXT[status.failureReason]) ||
              UNKNOWN_FAILURE_REASON_TEXT
            : null;
    const reprocessReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.reprocess),
        REPROCESS_DENIED_MESSAGE
    );
    const reprocessDisabledReason =
        reprocessReason ?? (building ? ALREADY_BUILDING_REASON : undefined);

    // Set: the API reports the capability (a server decision), or the catalog has a record of its own.
    const isSet =
        status.capabilityEnabled === true ||
        (status.catalogStatus !== "notEnabled" && status.catalogStatus !== "deregistered");
    // Tables and Query read the catalog, so they open once it is ready.
    const queryable = status.catalogStatus === "ready";
    const viewsReason = !isSet
        ? `Tables and Query are not available: this ${Synonyms.asset} is not set for Data Catalog.`
        : settingUp
        ? SETTING_UP_TEXT
        : status.catalogStatus === "building"
        ? "Tables and Query open when the catalog has been built."
        : status.catalogStatus === "failed"
        ? "Tables and Query are not available while the catalog build has failed. Reprocess from Overview."
        : undefined;
    // Query when there is something to query; Overview when the catalog needs attention or has no
    // data tables (file_index stays queryable from the Query view).
    const defaultView: CatalogView =
        status.catalogStatus === "ready" && dataTables.length > 0 ? "query" : "overview";
    const requested = pickedView ?? defaultView;
    // ROS 2 jobs read the asset's bags, not the catalog tables, so they open once the asset is set: as soon as the
    // API reports the capability, before the first catalog run (the job routes check the capability themselves).
    const view: CatalogView =
        requested === "ros2Jobs" || requested === "playback"
            ? isSet
                ? requested
                : "overview"
            : !queryable
            ? "overview"
            : requested;
    if (view === "topics") topicsOpened.current = true;
    else if (view === "ros2Jobs") ros2JobsOpened.current = true;
    else if (view === "playback") playbackOpened.current = true;
    else if (view !== "overview") panelOpened.current = true;

    const statusLine = (
        <SpaceBetween direction="horizontal" size="xs" alignItems="center">
            <Box variant="awsui-key-label" display="inline">
                Status
            </Box>
            <StatusIndicator type={indicator.type} wrapText={false}>
                {indicator.text}
            </StatusIndicator>
            <Box color="text-body-secondary" display="inline">
                {status.lastCatalogCompletedAt
                    ? `built ${new Date(status.lastCatalogCompletedAt).toLocaleString()}`
                    : "not built yet"}
            </Box>
            <Button
                variant="inline-icon"
                iconName="refresh"
                ariaLabel="Refresh the Data Catalog status"
                onClick={onRefresh}
                loading={reading}
            />
        </SpaceBetween>
    );

    const overview = (
        <SpaceBetween size="s" data-testid="data-catalog-view-overview">
            <Header
                variant="h3"
                actions={
                    <SpaceBetween direction="horizontal" size="xs">
                        {databasePageAllowed && (
                            <Button href={databasePageHref(databaseId)}>
                                {`Search files across this ${Synonyms.database}`}
                            </Button>
                        )}
                        {bucketDisconnected ? (
                            <Box color="text-status-inactive">{BUCKET_DISCONNECTED_REASON}</Box>
                        ) : (
                            <Button
                                onClick={onReprocess}
                                loading={reprocessing}
                                disabled={reprocessDisabledReason !== undefined}
                                disabledReason={reprocessDisabledReason}
                            >
                                Reprocess
                            </Button>
                        )}
                    </SpaceBetween>
                }
            >
                Overview
            </Header>
            <ColumnLayout columns={4} variant="text-grid">
                <div>
                    <Box variant="awsui-key-label">Status</Box>
                    <StatusIndicator type={indicator.type} wrapText={false}>
                        {indicator.text}
                    </StatusIndicator>
                </div>
                <div>
                    <Box variant="awsui-key-label">Generation</Box>
                    <div>{status.generation ?? "-"}</div>
                </div>
                <div>
                    <Box variant="awsui-key-label">Last built</Box>
                    <div>
                        {status.lastCatalogCompletedAt
                            ? new Date(status.lastCatalogCompletedAt).toLocaleString()
                            : "-"}
                    </div>
                </div>
                <div>
                    <Box variant="awsui-key-label">Schema source</Box>
                    <div>
                        {status.schemaSource
                            ? SCHEMA_SOURCE_TEXT[status.schemaSource] ?? status.schemaSource
                            : "-"}
                    </div>
                </div>
            </ColumnLayout>
            {status.lastCatalogExecutionId && (
                <Link href={`#/executions/${encodeURIComponent(status.lastCatalogExecutionId)}`}>
                    Last catalog run
                </Link>
            )}
            {failureText && (
                <Alert type="error" statusIconAriaLabel="Error">
                    {failureText}
                    {status.failureDetail && (
                        <Box variant="p" data-testid="data-catalog-failure-detail">
                            {/* Plain text from the status route; React escapes it, so a hostile key name is only text. */}
                            {status.failureDetail}
                        </Box>
                    )}
                </Alert>
            )}
            {actionMessage && (
                <Alert type="error" statusIconAriaLabel="Error">
                    {actionMessage}
                </Alert>
            )}
            {refreshFailure && <RefreshFailedLine message={refreshFailure.message} />}
            {building && pollExpired && (
                <SpaceBetween size="xs" direction="horizontal">
                    <Box>The catalog is still building.</Box>
                    <Button onClick={onRefresh} iconName="refresh" loading={reading}>
                        Refresh
                    </Button>
                </SpaceBetween>
            )}
            {status.catalogStatus === "ready" && dataTables.length === 0 && (
                <SpaceBetween size="xxs">
                    <Box variant="h3">No data tables</Box>
                    <Box color="text-body-secondary">
                        {`This ${Synonyms.asset} has no file that Asset Data Catalog reads as a table. The file_index table lists its files and can be queried.`}
                    </Box>
                    {status.noTableReason === "dataFilesAtAssetRoot" && (
                        <Box color="text-body-secondary">
                            {noTableRootFilesText(status.rootDataFileCount, Synonyms.asset)}
                        </Box>
                    )}
                    {status.noTableReason === "dataFilesSkipped" && (
                        <Box color="text-body-secondary">
                            {noTableSkippedFilesText(status.folderDataFileCount, Synonyms.asset)}
                        </Box>
                    )}
                    {status.noTableReason === "noLiveFiles" && (
                        <Box color="text-body-secondary">
                            {noTableNoLiveFilesText(Synonyms.asset)}
                        </Box>
                    )}
                    <div>
                        <Button onClick={() => setPickedView("query")}>Go to Query</Button>
                    </div>
                </SpaceBetween>
            )}
            {!isSet && <Box color="text-body-secondary">{NOT_SET_TEXT}</Box>}
        </SpaceBetween>
    );

    return (
        <SpaceBetween size="m">
            <Container header={<Header variant="h2">Data Catalog</Header>}>
                <SpaceBetween size="m">
                    <SpaceBetween direction="horizontal" size="l" alignItems="center">
                        <SegmentedControl
                            selectedId={view}
                            onChange={({ detail }) =>
                                setPickedView(detail.selectedId as CatalogView)
                            }
                            label="Data Catalog view"
                            options={[
                                { id: "overview", text: "Overview" },
                                { id: "tables", text: "Tables", disabled: !queryable },
                                { id: "query", text: "Query", disabled: !queryable },
                                ...(topicsOffered
                                    ? [{ id: "topics", text: "Topics", disabled: !queryable }]
                                    : []),
                                ...(ros2JobsOffered
                                    ? [
                                          { id: "ros2Jobs", text: "ROS 2 jobs", disabled: !isSet },
                                          {
                                              id: "playback",
                                              text: "Playback",
                                              disabled: !isSet,
                                          },
                                      ]
                                    : []),
                            ]}
                        />
                        {view !== "overview" && statusLine}
                    </SpaceBetween>
                    {viewsReason && (
                        <Box color="text-body-secondary" fontSize="body-s">
                            {viewsReason}
                        </Box>
                    )}
                    {view === "overview" && overview}
                    {/* Once opened the panel stays mounted (hidden while the catalog is not ready), so a reprocess does not drop the query form and results. */}
                    {topicsOpened.current && (
                        <div hidden={view !== "topics"}>
                            <TopicHealthPanel databaseId={databaseId} assetId={assetId} />
                        </div>
                    )}
                    {ros2JobsOpened.current && (
                        <div hidden={view !== "ros2Jobs"}>
                            <Ros2JobsPanel
                                databaseId={databaseId}
                                assetId={assetId}
                                isActive={isActive && view === "ros2Jobs"}
                            />
                        </div>
                    )}
                    {playbackOpened.current && (
                        <div hidden={view !== "playback"} data-testid="data-catalog-playback">
                            <PlaybackHost
                                databaseId={databaseId}
                                assetId={assetId}
                                catalogStatus={status.catalogStatus}
                                isDistributable={isDistributable}
                                isActive={isActive && view === "playback"}
                            />
                        </div>
                    )}
                    {panelOpened.current && (
                        <div
                            hidden={
                                view === "overview" ||
                                view === "topics" ||
                                view === "ros2Jobs" ||
                                view === "playback"
                            }
                        >
                            <DataCatalogPanel
                                scope={{
                                    kind: "asset",
                                    databaseId,
                                    assetId,
                                    catalogStatus: status.catalogStatus,
                                    isDistributable,
                                }}
                                tables={stablePanelTables}
                                schemaVersion={status.generation}
                                view={view === "tables" ? "tables" : "query"}
                                onViewChange={(next) => setPickedView(next)}
                            />
                        </div>
                    )}
                </SpaceBetween>
            </Container>
        </SpaceBetween>
    );
};

export default DataCatalogTab;
