/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import LiveRegion from "@cloudscape-design/components/live-region";
import Select from "@cloudscape-design/components/select";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import type { FileIndex, TopicFiles } from "./playbackIndex";
import type { IndexState } from "./useJobFileIndex";

export const NO_JOB_TEXT = "No finished job of this kind on this asset. Start one in ROS 2 jobs.";
export const LIST_TRUNCATED_TEXT =
    "This job wrote more files than the playback lists; times past the last listed file show no data.";
export const INDEX_TRUNCATED_TEXT =
    "This job has more files than the playback indexes; the later ones are left out.";

/** What a pane shows while its job's files are listed, or when listing failed or found nothing. */
export function IndexStatus({
    state,
    jobId,
    emptyText,
}: {
    state: IndexState;
    jobId?: string;
    emptyText: string;
}): JSX.Element | null {
    if (!jobId) return <Box color="text-body-secondary">{NO_JOB_TEXT}</Box>;
    if (state.phase === "loading" || state.phase === "idle")
        return (
            <LiveRegion>
                <StatusIndicator type="loading">Listing the job&apos;s files</StatusIndicator>
            </LiveRegion>
        );
    if (state.phase === "failed")
        return (
            <StatusIndicator type="error">
                <span role="alert">{state.message}</span>
            </StatusIndicator>
        );
    if (state.index.topics.length === 0) return <Box color="text-body-secondary">{emptyText}</Box>;
    return null;
}

/** Notes about a listing that is not the whole job: shown above the pane's content. */
export function IndexNotes({ state }: { state: IndexState }): JSX.Element | null {
    if (state.phase !== "ready") return null;
    const notes: string[] = [];
    if (state.listTruncated) notes.push(LIST_TRUNCATED_TEXT);
    if (state.index.truncated) notes.push(INDEX_TRUNCATED_TEXT);
    if (state.incompleteReason)
        notes.push(`The job ended early (${state.incompleteReason}); later times have no data.`);
    if (notes.length === 0) return null;
    return (
        <LiveRegion>
            <StatusIndicator type="warning">
                <span data-testid="playback-index-notes">{notes.join(" ")}</span>
            </StatusIndicator>
        </LiveRegion>
    );
}

/** A topic chooser, shown only when the job holds more than one topic. */
export function TopicSelect({
    index,
    selected,
    onSelect,
    label,
}: {
    index: FileIndex;
    selected?: TopicFiles;
    onSelect(directory: string): void;
    label: string;
}): JSX.Element | null {
    if (index.topics.length < 2) return null;
    const options = index.topics.map((t) => ({
        value: t.directory,
        label: t.topic,
        description: `${t.files.length.toLocaleString("en-US")} files`,
    }));
    return (
        <Select
            ariaLabel={label}
            selectedOption={options.find((o) => o.value === selected?.directory) ?? options[0]}
            options={options}
            onChange={({ detail }) => onSelect(detail.selectedOption.value as string)}
        />
    );
}
