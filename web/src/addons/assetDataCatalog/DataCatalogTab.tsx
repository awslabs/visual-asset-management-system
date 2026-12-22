/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Link from "@cloudscape-design/components/link";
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
import RefreshFailedLine from "./RefreshFailedLine";
import { getCachedAssetStatus, setCachedAssetStatus } from "./dataCatalogStatusCache";
import {
    DATABASE_DATA_CATALOG_WEB_ROUTE,
    DATA_CATALOG_API_ROUTES,
    DATA_CATALOG_POLL_WINDOW_MS,
    FAILURE_REASON_TEXT,
    REPROCESS_DENIED_MESSAGE,
    REPROCESS_OUTCOME_UNKNOWN_MESSAGE,
    UNKNOWN_FAILURE_REASON_TEXT,
    databasePageHref,
    nextPollDelayMs,
    noTableRootFilesText,
} from "./constants";

const FILE_INDEX = "file_index";
const ALREADY_BUILDING_REASON = `A reprocess is already running for this ${Synonyms.asset}.`;

/** The schema source in words; an unknown value is shown as the API sent it. */
const SCHEMA_SOURCE_TEXT: Record<string, string> = {
    user: "Declared in catalog/schema.json",
    inferred: "Inferred from the files",
};
const ALREADY_QUEUED_MESSAGE = `A reprocess is already queued for this ${Synonyms.asset}.`;

const STATUS_TEXT: Record<string, { type: StatusIndicatorProps.Type; text: string }> = {
    notEnabled: { type: "stopped", text: "Not enabled" },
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

    // The first read, when the tab predicate left nothing cached.
    useEffect(() => {
        if (status) return;
        setReading(true);
        readStatus().finally(() => {
            if (mounted.current) setReading(false);
        });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    const building = status?.catalogStatus === "building";

    // Poll while building: 1, 2, 4, 8, then 10 s, for up to the poll window.
    useEffect(() => {
        if (!building || !isActive || bucketDisconnected) return;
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
    }, [building, isActive, bucketDisconnected, pollRun, readStatus]);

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

    const indicator = STATUS_TEXT[status.catalogStatus] ?? {
        type: "info" as StatusIndicatorProps.Type,
        text: status.catalogStatus,
    };
    const dataTables = status.tables.filter((t) => t.table !== FILE_INDEX);
    const panelTables: DataCatalogSchemaTable[] = [
        { table: FILE_INDEX, source: "extract", columns: [] },
        ...dataTables.map((t) => ({ table: t.table, source: t.source, columns: [] })),
    ];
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

    return (
        <SpaceBetween size="m">
            <Container
                header={
                    <Header
                        variant="h2"
                        actions={
                            <SpaceBetween direction="horizontal" size="xs">
                                {databasePageAllowed && (
                                    <Link href={databasePageHref(databaseId)}>
                                        {`Query this ${Synonyms.database}`}
                                    </Link>
                                )}
                                {bucketDisconnected ? (
                                    <Box color="text-status-inactive">
                                        {BUCKET_DISCONNECTED_REASON}
                                    </Box>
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
                        Data
                    </Header>
                }
            >
                <SpaceBetween size="s">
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
                        <Link
                            href={`#/executions/${encodeURIComponent(
                                status.lastCatalogExecutionId
                            )}`}
                        >
                            Last catalog run
                        </Link>
                    )}
                    {failureText && (
                        <Alert type="error" statusIconAriaLabel="Error">
                            {failureText}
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
                </SpaceBetween>
            </Container>
            {status.catalogStatus === "ready" && dataTables.length === 0 && (
                <Container>
                    <SpaceBetween size="xxs">
                        <Box variant="h3">No data tables</Box>
                        <Box color="text-body-secondary">
                            {`This ${Synonyms.asset} has no file that Asset Data Catalog reads as a table. The file_index table below lists its files and can be queried.`}
                        </Box>
                        {status.noTableReason === "dataFilesAtAssetRoot" && (
                            <Box color="text-body-secondary">
                                {noTableRootFilesText(status.rootDataFileCount, Synonyms.asset)}
                            </Box>
                        )}
                    </SpaceBetween>
                </Container>
            )}
            {status.catalogStatus === "ready" && (
                <DataCatalogPanel
                    scope={{
                        kind: "asset",
                        databaseId,
                        assetId,
                        catalogStatus: status.catalogStatus,
                        isDistributable,
                    }}
                    tables={panelTables}
                />
            )}
            {(status.catalogStatus === "notEnabled" || status.catalogStatus === "deregistered") && (
                <Box color="text-body-secondary">
                    {`This ${Synonyms.asset} is not set for Data Catalog.`}
                </Box>
            )}
        </SpaceBetween>
    );
};

export default DataCatalogTab;
