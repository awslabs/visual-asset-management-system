/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";
import { fetchJobJson, listJobOutputs } from "./jobOutputs";
import {
    factsFromCloudIndex,
    indexCameraOutputs,
    indexCloudOutputs,
    topicNamesFromCameraReport,
    type FileIndex,
} from "./playbackIndex";

export type IndexState =
    | { phase: "idle" }
    | { phase: "loading" }
    | { phase: "failed"; message: string }
    | {
          phase: "ready";
          index: FileIndex;
          /** The job's output list was longer than the pages read. */
          listTruncated: boolean;
          /** The cloud run ended early (its index.json says so). */
          incompleteReason?: string;
      };

/**
 * The files of one finished job, indexed by time: its outputs are listed through the job route and
 * the job's own report or index.json names the topics. A request is cancelled when the job changes
 * or the pane closes.
 */
export function useJobFileIndex(
    kind: "camera" | "pointCloud",
    databaseId: string,
    assetId: string,
    jobId: string | undefined
): IndexState {
    const [state, setState] = useState<IndexState>({ phase: "idle" });
    useEffect(() => {
        if (!jobId) {
            setState({ phase: "idle" });
            return undefined;
        }
        const controller = new AbortController();
        setState({ phase: "loading" });
        (async () => {
            try {
                const { outputs, truncated } = await listJobOutputs(
                    databaseId,
                    assetId,
                    jobId,
                    controller.signal
                );
                if (kind === "camera") {
                    const hasReport = outputs.some(
                        (o) => o.key === "camera-extraction-report.json"
                    );
                    const report = hasReport
                        ? await fetchJobJson(
                              databaseId,
                              assetId,
                              jobId,
                              "camera-extraction-report.json",
                              controller.signal
                          )
                        : null;
                    if (controller.signal.aborted) return;
                    setState({
                        phase: "ready",
                        index: indexCameraOutputs(outputs, topicNamesFromCameraReport(report)),
                        listTruncated: truncated,
                    });
                    return;
                }
                const hasIndex = outputs.some((o) => o.key === "index.json");
                const raw = hasIndex
                    ? await fetchJobJson(
                          databaseId,
                          assetId,
                          jobId,
                          "index.json",
                          controller.signal
                      )
                    : null;
                if (controller.signal.aborted) return;
                const facts = factsFromCloudIndex(raw);
                setState({
                    phase: "ready",
                    index: indexCloudOutputs(outputs, facts.names),
                    listTruncated: truncated,
                    incompleteReason:
                        raw !== null && !facts.complete ? facts.reason || "unknown" : undefined,
                });
            } catch (error) {
                if (controller.signal.aborted) return;
                setState({
                    phase: "failed",
                    message:
                        error instanceof Error && error.message
                            ? error.message
                            : "The job's files could not be listed.",
                });
            }
        })();
        return () => controller.abort();
    }, [kind, databaseId, assetId, jobId]);
    return state;
}
