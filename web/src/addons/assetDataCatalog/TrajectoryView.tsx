/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Checkbox from "@cloudscape-design/components/checkbox";
import FormField from "@cloudscape-design/components/form-field";
import LiveRegion from "@cloudscape-design/components/live-region";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import {
    getTrajectory,
    getTrajectoryVersion,
    isTrajectoryVisible,
    setTrajectory,
    setTrajectoryVisible,
    subscribeTrajectory,
    trajectorySummary,
} from "../../visualizerPlugin/overlays/trajectoryOverlay";
import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import { buildExtentRequest, extentWindow, guessIntegerUnit, type TimeAxis } from "./bucketAdapter";
import { ASSET_QUERY_DENIED_MESSAGE, DATA_CATALOG_API_ROUTES } from "./constants";
import type { DataCatalogScope } from "./DataCatalogPanel";
import {
    findPositionSources,
    needsTransformReprocess,
    TRANSFORM_LIST_TEXT,
    trajectoryTables,
} from "./trajectoryColumns";
import { buildTrajectory, readFrames, readPairs } from "./trajectoryModel";
import {
    buildFramesRequest,
    buildPairsRequest,
    buildTrajectoryRequest,
    frameCondition,
    MAX_FRAME_PAIRS,
    MAX_FRAMES,
    pairCondition,
} from "./trajectoryRequest";
import { RUN_CANCELLED, runAssetQuery } from "./trajectoryRunner";

export const TRAJECTORY_NOT_SET_TEXT =
    "No table of this asset holds a position that can be drawn as a path. An odometry or pose topic of a ROS 2 bag does.";
export const TRAJECTORY_FRAME_TEXT =
    "This table holds more than one frame. A path is never drawn across frames: choose one.";
export const TRAJECTORY_ASSET_ONLY_TEXT =
    "A path is one recording, so it is read from one asset. Open an asset's Data Catalog tab.";

export const TRAJECTORY_PAIR_TEXT =
    "A transform is drawn for one direct edge: choose the fixed frame and the moving frame. Frames are not chained.";
export const noDirectEdgeText = (parent: string, child: string): string =>
    `No transform from ${parent || "(no name)"} to ${
        child || "(no name)"
    } is recorded directly in this table. Only a direct parent-child edge is drawn; a path through other frames is not computed.`;

type Phase = "idle" | "running" | "needsFrame" | "needsPair" | "done" | "failed";
type Pair = { parent: string; child: string; rows: number };

export interface TrajectoryViewProps {
    scope: DataCatalogScope;
    tables: DataCatalogSchemaTable[];
}

const opt = (value: string, label?: string) => ({ value, label: label ?? value });

/**
 * Reads a recorded path from the odometry columns of a catalogued bag, through the authorized query
 * routes, and publishes it to the 3D viewers' trajectory overlay (`visualizerPlugin/overlays`). The
 * query buckets and averages on the server, so a path has at most 5,000 points. A table that holds
 * several frames asks which one; frames are never mixed.
 */
export default function TrajectoryView({ scope, tables }: TrajectoryViewProps): JSX.Element {
    const assetId = scope.kind === "asset" ? scope.assetId : undefined;
    const { loading, failed, can } = useAllowedRoutes({ databaseId: scope.databaseId, assetId });
    const candidates = useMemo(() => trajectoryTables(tables), [tables]);
    const reprocessNote = useMemo(() => needsTransformReprocess(tables), [tables]);
    const [tableName, setTableName] = useState(candidates[0]?.table.table ?? "");
    const [phase, setPhase] = useState<Phase>("idle");
    const [message, setMessage] = useState("");
    const [frames, setFrames] = useState<{ name: string; rows: number }[]>([]);
    const [frame, setFrame] = useState("");
    const [pairs, setPairs] = useState<Pair[]>([]);
    const [fixedFrame, setFixedFrame] = useState("");
    const [movingFrame, setMovingFrame] = useState("");
    const [notes, setNotes] = useState<string[]>([]);
    const controller = useRef<AbortController | null>(null);

    // The published path is shared page state; this view follows it.
    useSyncExternalStore(subscribeTrajectory, getTrajectoryVersion);
    const published = getTrajectory();
    const visible = isTrajectoryVisible();

    useEffect(() => () => controller.current?.abort(), []);
    useEffect(() => {
        if (!candidates.some((entry) => entry.table.table === tableName)) {
            setTableName(candidates[0]?.table.table ?? "");
        }
    }, [candidates, tableName]);

    const permissionReason = routeDisabledReason(
        loading,
        failed,
        can("POST", DATA_CATALOG_API_ROUTES.assetQueries),
        ASSET_QUERY_DENIED_MESSAGE
    );

    if (scope.kind !== "asset") {
        return <Box color="text-status-inactive">{TRAJECTORY_ASSET_ONLY_TEXT}</Box>;
    }
    const entry = candidates.find((candidate) => candidate.table.table === tableName);
    const allSources = entry ? findPositionSources(entry.table) : [];

    const fail = (text: string) => {
        setPhase("failed");
        setMessage(text);
    };

    const load = async (chosenFrame?: string, chosenPair?: { parent: string; child: string }) => {
        if (!entry) return;
        controller.current?.abort();
        const own = new AbortController();
        controller.current = own;
        const source = entry.source;
        setPhase("running");
        setMessage("Reading the frames");
        setNotes([]);
        let useFrame = chosenFrame ?? "";
        let usePair = chosenPair;
        const pairsRequest = source.kind === "transform" ? buildPairsRequest(source) : undefined;
        if (pairsRequest && !usePair) {
            const found = await runAssetQuery(
                scope.databaseId,
                scope.assetId,
                pairsRequest,
                own.signal
            );
            if (own.signal.aborted) return;
            if (!found.ok) return fail(found.message);
            const read = readPairs(found.value);
            if (read.length > MAX_FRAME_PAIRS) {
                return fail(
                    `This table holds more than ${MAX_FRAME_PAIRS} frame pairs, so it is not one recording.`
                );
            }
            if (read.length === 0) return fail("The table has no rows.");
            if (read.length > 1) {
                setPairs(read);
                setFixedFrame(read[0].parent);
                setMovingFrame(read[0].child);
                setPhase("needsPair");
                setMessage(TRAJECTORY_PAIR_TEXT);
                return;
            }
            usePair = { parent: read[0].parent, child: read[0].child };
        }
        if (usePair) useFrame = usePair.parent;
        const framesRequest = source.kind === "pose" ? buildFramesRequest(source) : undefined;
        if (framesRequest && !useFrame) {
            const found = await runAssetQuery(
                scope.databaseId,
                scope.assetId,
                framesRequest,
                own.signal
            );
            if (own.signal.aborted) return;
            if (!found.ok) return fail(found.message);
            const read = readFrames(found.value);
            if (read.length > MAX_FRAMES) {
                return fail(
                    `This table holds more than ${MAX_FRAMES} frames, so it is not one recording.`
                );
            }
            if (read.length === 0) return fail("The table has no rows.");
            if (read.length > 1) {
                setFrames(read);
                setFrame(read[0].name);
                setPhase("needsFrame");
                setMessage(TRAJECTORY_FRAME_TEXT);
                return;
            }
            useFrame = read[0].name;
        }
        setFrames([]);
        setPairs([]);
        setMessage("Reading the time span");
        const axis: TimeAxis = source.timeIsTimestamp
            ? { kind: "timestamp" }
            : { kind: "integer", unit: guessIntegerUnit(source.timePath) };
        const extentRequest = buildExtentRequest(
            source.table,
            source.timeRef,
            usePair
                ? pairCondition(source, usePair.parent, usePair.child)
                : useFrame
                ? frameCondition(source, useFrame)
                : undefined
        );
        const extent = await runAssetQuery(
            scope.databaseId,
            scope.assetId,
            extentRequest,
            own.signal
        );
        if (own.signal.aborted) return;
        if (!extent.ok) return fail(extent.message);
        const window = extentWindow(extent.value, axis);
        if (!window) return fail("The table has no time span to draw.");
        setMessage("Reading the path");
        const { request, layout, widthMs } = buildTrajectoryRequest({
            source,
            axis,
            fromMs: window.from,
            toMs: window.to,
            frame: useFrame || undefined,
            pair: usePair,
        });
        const rows = await runAssetQuery(scope.databaseId, scope.assetId, request, own.signal);
        if (own.signal.aborted) return;
        if (!rows.ok) return fail(rows.message);
        const built = buildTrajectory(rows.value, layout, {
            id: `${scope.databaseId}/${scope.assetId}/${source.table}${
                usePair ? `/${usePair.parent}/${usePair.child}` : ""
            }`,
            label: usePair ? `${source.table} (${usePair.child || "(no name)"})` : source.table,
            frameId: useFrame,
            bucketNs: BigInt(Math.max(1, Math.round(widthMs))) * BigInt(1_000_000),
            truncated: rows.value.truncated || rows.value.warnings.includes("truncated:rows"),
        });
        if (!built.path) return fail(built.reason ?? "No path could be built.");
        const accepted = setTrajectory(built.path);
        if (!accepted.ok) return fail(accepted.reason);
        const lines: string[] = [];
        if (built.dropped > 0) {
            lines.push(`${built.dropped} time buckets had no finite position and were left out.`);
        }
        if (built.thinned > 0)
            lines.push(`${built.thinned} points were left out to stay within the limit.`);
        if (built.truncated)
            lines.push("The query returned its row limit: the path may end early.");
        setNotes(lines);
        setPhase("done");
        setMessage("");
    };

    const busy = phase === "running";
    const parents = Array.from(new Set(pairs.map((p) => p.parent)));
    const children = Array.from(new Set(pairs.map((p) => p.child)));
    const chosenPair = pairs.find((p) => p.parent === fixedFrame && p.child === movingFrame);
    const runDisabled = !entry || busy || permissionReason !== undefined;

    return (
        <SpaceBetween size="s">
            <Box variant="h3">Trajectory</Box>
            <Box color="text-body-secondary">
                A recorded path from the position columns of a table, averaged into at most 5,000
                time buckets by the query. The path is drawn over the scene in the 3D viewer
                (Three.js scene viewer), in the frame it was recorded in, with coordinates in
                metres.
            </Box>
            {reprocessNote && (
                <Alert type="info" data-testid="trajectory-transform-note">
                    {TRANSFORM_LIST_TEXT}
                </Alert>
            )}
            {candidates.length === 0 ? (
                <Box color="text-status-inactive" data-testid="trajectory-not-set">
                    {TRAJECTORY_NOT_SET_TEXT}
                </Box>
            ) : (
                <SpaceBetween size="s">
                    <FormField label="Table">
                        <Select
                            selectedOption={tableName ? opt(tableName) : null}
                            onChange={({ detail }) => {
                                setTableName(detail.selectedOption.value ?? "");
                                setPhase("idle");
                                setMessage("");
                            }}
                            options={candidates.map((candidate) => opt(candidate.table.table))}
                            disabled={busy}
                            ariaLabel="Trajectory table"
                            data-testid="trajectory-table"
                        />
                    </FormField>
                    {allSources.length > 0 && entry && (
                        <Box color="text-body-secondary" data-testid="trajectory-source">
                            Position: {entry.source.positionPath}
                            {entry.source.quaternion ? " with orientation" : ""}; time:{" "}
                            {entry.source.timePath}
                            {entry.source.kind === "transform"
                                ? "; frames from each transform (one direct edge)"
                                : entry.source.frame
                                ? "; frame from the header"
                                : "; frame not recorded"}
                        </Box>
                    )}
                    {phase === "needsFrame" && (
                        <FormField label="Frame" description={TRAJECTORY_FRAME_TEXT}>
                            <Select
                                selectedOption={opt(
                                    frame,
                                    `${frame || "(no name)"} (${
                                        frames.find((f) => f.name === frame)?.rows ?? 0
                                    } rows)`
                                )}
                                onChange={({ detail }) =>
                                    setFrame(detail.selectedOption.value ?? "")
                                }
                                options={frames.map((f) =>
                                    opt(f.name, `${f.name || "(no name)"} (${f.rows} rows)`)
                                )}
                                ariaLabel="Frame"
                                data-testid="trajectory-frame"
                            />
                        </FormField>
                    )}
                    {phase === "needsPair" && (
                        <SpaceBetween size="s">
                            <Box>{TRAJECTORY_PAIR_TEXT}</Box>
                            <SpaceBetween size="s" direction="horizontal">
                                <FormField label="Fixed frame">
                                    <Select
                                        selectedOption={opt(fixedFrame, fixedFrame || "(no name)")}
                                        onChange={({ detail }) =>
                                            setFixedFrame(detail.selectedOption.value ?? "")
                                        }
                                        options={parents.map((name) =>
                                            opt(name, name || "(no name)")
                                        )}
                                        ariaLabel="Fixed frame"
                                        data-testid="trajectory-fixed-frame"
                                    />
                                </FormField>
                                <FormField label="Moving frame">
                                    <Select
                                        selectedOption={opt(
                                            movingFrame,
                                            movingFrame || "(no name)"
                                        )}
                                        onChange={({ detail }) =>
                                            setMovingFrame(detail.selectedOption.value ?? "")
                                        }
                                        options={children.map((name) =>
                                            opt(name, name || "(no name)")
                                        )}
                                        ariaLabel="Moving frame"
                                        data-testid="trajectory-moving-frame"
                                    />
                                </FormField>
                            </SpaceBetween>
                            {chosenPair ? (
                                <Box color="text-body-secondary">
                                    {chosenPair.rows} transforms of {movingFrame || "(no name)"} in{" "}
                                    {fixedFrame || "(no name)"}.
                                </Box>
                            ) : (
                                <Box color="text-status-warning" data-testid="trajectory-no-edge">
                                    {noDirectEdgeText(fixedFrame, movingFrame)}
                                </Box>
                            )}
                        </SpaceBetween>
                    )}
                    <SpaceBetween size="xs" direction="horizontal" alignItems="center">
                        {phase === "needsPair" ? (
                            <Button
                                variant="primary"
                                onClick={() =>
                                    void load(undefined, { parent: fixedFrame, child: movingFrame })
                                }
                                disabled={!chosenPair}
                                disabledReason={
                                    chosenPair
                                        ? undefined
                                        : noDirectEdgeText(fixedFrame, movingFrame)
                                }
                                data-testid="trajectory-load-pair"
                            >
                                Load this edge
                            </Button>
                        ) : phase === "needsFrame" ? (
                            <Button
                                variant="primary"
                                onClick={() => void load(frame)}
                                data-testid="trajectory-load-frame"
                            >
                                Load this frame
                            </Button>
                        ) : (
                            <Button
                                variant="primary"
                                onClick={() => void load()}
                                disabled={runDisabled}
                                disabledReason={permissionReason}
                                data-testid="trajectory-load"
                            >
                                Load path
                            </Button>
                        )}
                        {busy && (
                            <Button
                                onClick={() => {
                                    controller.current?.abort();
                                    setPhase("idle");
                                    setMessage(RUN_CANCELLED);
                                }}
                            >
                                Cancel
                            </Button>
                        )}
                        {published && (
                            <Button
                                onClick={() => {
                                    setTrajectory(null);
                                    setPhase("idle");
                                }}
                                data-testid="trajectory-remove"
                            >
                                Remove path
                            </Button>
                        )}
                    </SpaceBetween>
                    <LiveRegion assertive={phase === "failed"}>
                        {busy && <StatusIndicator type="in-progress">{message}</StatusIndicator>}
                        {phase === "failed" && (
                            <Box color="text-status-error" data-testid="trajectory-error">
                                {message}
                            </Box>
                        )}
                        {(phase === "needsFrame" || phase === "needsPair") && (
                            <span>{message}</span>
                        )}
                    </LiveRegion>
                </SpaceBetween>
            )}
            {published && (
                <SpaceBetween size="xs">
                    <Box data-testid="trajectory-summary">{trajectorySummary(published)}</Box>
                    {notes.length > 0 && (
                        <LiveRegion>
                            {notes.map((note) => (
                                <StatusIndicator key={note} type="warning">
                                    {note}
                                </StatusIndicator>
                            ))}
                        </LiveRegion>
                    )}
                    <Checkbox
                        checked={visible}
                        onChange={({ detail }) => setTrajectoryVisible(detail.checked)}
                        data-testid="trajectory-visible"
                    >
                        Draw the path in the 3D viewer
                    </Checkbox>
                    <Box color="text-body-secondary">
                        Open a scene in the 3D viewer: the path is drawn there, and its time cursor
                        moves the marker along it.
                    </Box>
                </SpaceBetween>
            )}
        </SpaceBetween>
    );
}
