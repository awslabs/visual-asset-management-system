/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    indexAtOrBefore,
    type EpochNs,
    type PlayheadRange,
} from "../../../visualizerPlugin/core/playheadClock";
import type { Ros2JobOutput } from "../api/assetDataCatalogAPIService";

/**
 * Maps a message time to an output file, from what a ROS 2 job wrote. Every shape here is read
 * from the job's real writers (`ros2Camera.py` and `ros2PointCloud.py`): a camera frame is
 * `<topic directory>/frame_<time ns, 19 digits>_<ordinal, 6 digits>.png|jpg`; a point cloud is
 * `t<index>-<slug>/<ordinal, 6 digits>-<time ns>.las` with an `index.json` naming the topic of
 * each. The time is read from the file NAME as exact text: the index's JSON numbers are
 * nanosecond integers that a JavaScript number cannot hold.
 */

/** The most entries one pane indexes; the rest are counted and said so. */
export const MAX_INDEXED_FILES = 100_000;
/** The job read route's page size and the most pages one listing reads. */
export const OUTPUTS_PAGE_SIZE = 1000;
export const MAX_OUTPUT_PAGES = 100;

export interface TimedFile {
    /** The path under the job's folder. */
    path: string;
    time: EpochNs;
}

export interface TopicFiles {
    /** The folder under the job's folder that holds the topic's files. */
    directory: string;
    /** The topic name when the job's report or index gave it; else the folder name. */
    topic: string;
    /** Ascending by time, then by path. */
    files: TimedFile[];
    /** The times of `files`, in the same order, for the search. */
    times: EpochNs[];
}

export interface FileIndex {
    topics: TopicFiles[];
    /** Outputs that matched no pattern or were left out by the bound. */
    ignored: number;
    truncated: boolean;
}

const CAMERA_FRAME = /^([A-Za-z0-9][A-Za-z0-9._-]{0,79})\/frame_(\d{19})_(\d{6})\.(png|jpg)$/;
const CLOUD_FILE = /^(t\d{3}-[A-Za-z0-9_-]{0,40})\/(\d{6})-(\d{1,19})\.las$/;

const byTime = (a: TimedFile, b: TimedFile): number =>
    a.time < b.time ? -1 : a.time > b.time ? 1 : a.path < b.path ? -1 : a.path > b.path ? 1 : 0;

function group(
    outputs: readonly Ros2JobOutput[],
    pattern: RegExp,
    timeGroup: number,
    names: ReadonlyMap<string, string>
): FileIndex {
    const byDirectory = new Map<string, TimedFile[]>();
    let ignored = 0;
    let kept = 0;
    let truncated = false;
    for (const output of outputs) {
        const match = typeof output?.key === "string" ? pattern.exec(output.key) : null;
        if (!match) {
            ignored += 1;
            continue;
        }
        if (kept >= MAX_INDEXED_FILES) {
            truncated = true;
            ignored += 1;
            continue;
        }
        kept += 1;
        const list = byDirectory.get(match[1]) ?? [];
        list.push({ path: output.key, time: BigInt(match[timeGroup]) });
        byDirectory.set(match[1], list);
    }
    const topics = Array.from(byDirectory.entries())
        .map(([directory, list]) => {
            const files = list.sort(byTime);
            return {
                directory,
                topic: names.get(directory) ?? directory,
                files,
                times: files.map((f) => f.time),
            };
        })
        .sort((a, b) => (a.directory < b.directory ? -1 : a.directory > b.directory ? 1 : 0));
    return { topics, ignored, truncated };
}

/** The camera frames of a job's outputs, one list per topic folder. */
export function indexCameraOutputs(
    outputs: readonly Ros2JobOutput[],
    topicNames: ReadonlyMap<string, string> = new Map()
): FileIndex {
    return group(outputs, CAMERA_FRAME, 2, topicNames);
}

/** The point clouds of a job's outputs, one list per topic folder. */
export function indexCloudOutputs(
    outputs: readonly Ros2JobOutput[],
    topicNames: ReadonlyMap<string, string> = new Map()
): FileIndex {
    return group(outputs, CLOUD_FILE, 3, topicNames);
}

const isRecord = (value: unknown): value is Record<string, unknown> =>
    typeof value === "object" && value !== null && !Array.isArray(value);

const TOPIC_TEXT_LIMIT = 200;
const cleanTopic = (value: unknown): string | undefined =>
    typeof value === "string" && value.length > 0 && value.length <= TOPIC_TEXT_LIMIT
        ? value
        : undefined;

/** Folder to topic name from a camera job's `camera-extraction-report.json`; a bad entry is skipped. */
export function topicNamesFromCameraReport(report: unknown): Map<string, string> {
    const names = new Map<string, string>();
    if (!isRecord(report) || !Array.isArray(report.topics)) return names;
    for (const entry of report.topics.slice(0, 1000)) {
        if (!isRecord(entry)) continue;
        const directory = cleanTopic(entry.directory);
        const topic = cleanTopic(entry.topic);
        if (directory && topic) names.set(directory, topic);
    }
    return names;
}

/** What a point cloud job's `index.json` says beyond the file names. */
export interface CloudIndexFacts {
    names: Map<string, string>;
    complete: boolean;
    reason: string;
}

/** Folder to topic name, and whether the run finished, from a point cloud job's `index.json`. */
export function factsFromCloudIndex(index: unknown): CloudIndexFacts {
    const names = new Map<string, string>();
    if (!isRecord(index) || !Array.isArray(index.files))
        return { names, complete: false, reason: "indexUnreadable" };
    for (const entry of index.files.slice(0, MAX_INDEXED_FILES)) {
        if (!isRecord(entry)) continue;
        const name = typeof entry.name === "string" ? CLOUD_FILE.exec(entry.name) : null;
        const topic = cleanTopic(entry.topic);
        if (name && topic) names.set(name[1], topic);
    }
    return {
        names,
        complete: index.complete === true,
        reason: typeof index.reason === "string" ? index.reason.slice(0, 80) : "",
    };
}

/** The first and last time of all the files, or null when there are none. */
export function extentOf(topics: readonly TopicFiles[]): PlayheadRange | null {
    let start: EpochNs | null = null;
    let end: EpochNs | null = null;
    for (const topic of topics) {
        if (topic.files.length === 0) continue;
        const first = topic.files[0].time;
        const last = topic.files[topic.files.length - 1].time;
        if (start === null || first < start) start = first;
        if (end === null || last > end) end = last;
    }
    return start === null || end === null ? null : { start, end };
}

/** The file nearest at or before the time, or null when every file is later. */
export function frameAtOrBefore(topic: TopicFiles | undefined, time: EpochNs): TimedFile | null {
    if (!topic || topic.files.length === 0) return null;
    const at = indexAtOrBefore(topic.times, time);
    return at < 0 ? null : topic.files[at];
}
