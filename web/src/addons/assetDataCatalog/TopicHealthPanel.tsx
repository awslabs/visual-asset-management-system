/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import Synonyms from "../../synonyms";
import { getDataCatalogQueryResults } from "./api/assetDataCatalogAPIService";
import type { DataCatalogQueryRequest } from "./dslTypes";
import {
    formatGap,
    formatRate,
    formatTime,
    parseTopicStats,
    topicNeedsAttention,
    type TopicStat,
} from "./topicStats";
import { useDataCatalogQuery } from "./useDataCatalogQuery";

/** The most bag files one read lists. */
export const TOPIC_HEALTH_FILE_LIMIT = 200;
export const TOPIC_HEALTH_EMPTY_TEXT =
    "No bag with health statistics. A bag catalogued before statistics were on shows them after a reprocess.";

/** The file_index read: the bag files of the scope with their statistics, never the rows of any topic table. */
export const TOPIC_HEALTH_REQUEST: DataCatalogQueryRequest = {
    table: "file_index",
    mode: "rows",
    select: [
        { kind: "column", ref: { column: "relative_key" } },
        { kind: "column", ref: { column: "topic_stats" } },
    ],
    where: {
        kind: "and",
        args: [
            { kind: "in", ref: { column: "format" }, literals: ["db3", "mcap", "bag"] },
            { kind: "null", ref: { column: "topic_stats" }, negate: true },
        ],
    },
    orderBy: [{ ref: { column: "relative_key" }, direction: "asc" }],
    limit: TOPIC_HEALTH_FILE_LIMIT,
};

interface Row extends TopicStat {
    id: string;
    file: string;
}

interface Props {
    databaseId: string;
    assetId: string;
}

/** The per-topic health of the asset's bags, read from file_index with one query. */
export default function TopicHealthPanel({ databaseId, assetId }: Props): JSX.Element {
    const { state, start, refresh } = useDataCatalogQuery(
        { databaseId, assetId },
        { recordHistory: false }
    );
    const [rows, setRows] = useState<Row[] | undefined>();
    const [truncated, setTruncated] = useState(false);
    const [readError, setReadError] = useState<string | undefined>();
    const started = useRef(false);
    const readFor = useRef<string | undefined>();

    useEffect(() => {
        if (started.current) return;
        started.current = true;
        start(TOPIC_HEALTH_REQUEST);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(() => {
        if (state.phase !== "succeeded" || !state.queryId || readFor.current === state.queryId) {
            return;
        }
        readFor.current = state.queryId;
        const controller = new AbortController();
        void (async () => {
            const [ok, page] = await getDataCatalogQueryResults(
                state.queryId as string,
                { pageSize: TOPIC_HEALTH_FILE_LIMIT },
                { signal: controller.signal }
            );
            if (controller.signal.aborted) return;
            if (!ok) {
                setReadError(page.message);
                return;
            }
            const next: Row[] = [];
            let cut = page.truncated === true || !!page.NextToken;
            for (const cells of page.rows) {
                const parsed = parseTopicStats(cells[1]);
                cut = cut || parsed.truncated;
                parsed.topics.forEach((topic, index) =>
                    next.push({
                        ...topic,
                        id: `${String(cells[0])}|${index}`,
                        file: String(cells[0]),
                    })
                );
            }
            setReadError(undefined);
            setTruncated(cut);
            setRows(next);
        })();
        return () => controller.abort();
    }, [state.phase, state.queryId]);

    const failed = state.phase === "failed" || state.phase === "blocked";
    const busy = !failed && state.phase !== "cancelled" && rows === undefined && !readError;
    const attention = useMemo(() => (rows ?? []).filter(topicNeedsAttention).length, [rows]);

    const reload = () => {
        setRows(undefined);
        setReadError(undefined);
        readFor.current = undefined;
        start(TOPIC_HEALTH_REQUEST);
    };

    return (
        <SpaceBetween size="s" data-testid="data-catalog-view-topics">
            <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                <Box variant="h3">Topic health</Box>
                <Button
                    variant="inline-icon"
                    iconName="refresh"
                    ariaLabel="Reload the topic health"
                    onClick={reload}
                    disabled={busy}
                />
                {busy && <StatusIndicator type="loading">Reading the statistics</StatusIndicator>}
            </SpaceBetween>
            {(failed || readError) && (
                <Alert type="error" statusIconAriaLabel="Error">
                    {readError ?? state.error ?? "The topic health could not be read."}
                </Alert>
            )}
            {rows && attention > 0 && (
                <Alert type="warning" statusIconAriaLabel="Warning">
                    {`${attention} topic${
                        attention === 1 ? "" : "s"
                    } with out-of-order messages or clock jumps.`}
                </Alert>
            )}
            {truncated && (
                <Box color="text-body-secondary" fontSize="body-s">
                    {`Not every topic or file is listed (at most ${TOPIC_HEALTH_FILE_LIMIT} files, and each file's statistics are bounded). Query file_index for the rest.`}
                </Box>
            )}
            <Table
                ariaLabels={{ tableLabel: `Topic health of the bags in this ${Synonyms.asset}` }}
                variant="embedded"
                items={rows ?? []}
                loading={busy}
                loadingText="Reading the statistics"
                trackBy="id"
                empty={<Box textAlign="center">{TOPIC_HEALTH_EMPTY_TEXT}</Box>}
                columnDefinitions={[
                    { id: "file", header: "File", cell: (r: Row) => r.file },
                    { id: "topic", header: "Topic", cell: (r: Row) => r.topic },
                    { id: "count", header: "Messages", cell: (r: Row) => r.messageCount },
                    { id: "rate", header: "Rate", cell: (r: Row) => formatRate(r.rateHz) },
                    { id: "gap", header: "Largest gap", cell: (r: Row) => formatGap(r.maxGapNs) },
                    {
                        id: "ooo",
                        header: "Out of order",
                        cell: (r: Row) =>
                            r.outOfOrderCount > 0 ? (
                                <StatusIndicator type="warning">
                                    {r.outOfOrderCount}
                                </StatusIndicator>
                            ) : (
                                0
                            ),
                    },
                    {
                        id: "jumps",
                        header: "Clock jumps",
                        cell: (r: Row) =>
                            r.clockJumpCount > 0 ? (
                                <StatusIndicator type="warning">{r.clockJumpCount}</StatusIndicator>
                            ) : (
                                0
                            ),
                    },
                    {
                        id: "first",
                        header: "First message",
                        cell: (r: Row) => formatTime(r.firstTimeNs),
                    },
                    {
                        id: "last",
                        header: "Last message",
                        cell: (r: Row) => formatTime(r.lastTimeNs),
                    },
                ]}
            />
            {state.phase === "throttled" && <Button onClick={refresh}>Try again</Button>}
        </SpaceBetween>
    );
}
