/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    extentOf,
    factsFromCloudIndex,
    frameAtOrBefore,
    indexCameraOutputs,
    indexCloudOutputs,
    MAX_INDEXED_FILES,
    topicNamesFromCameraReport,
} from "./playbackIndex";

// Names exactly as `catalogCameraExtract.topic_directory` and `frame_name` write them.
const FRONT = "front_camera_image_raw-476921bc";
const REAR = "rear_camera_image_raw-a76cb35c";
const T = 1766000000123456789n;
const frame = (dir: string, time: bigint, n: number, ext = "png") => ({
    key: `${dir}/frame_${String(time).padStart(19, "0")}_${String(n).padStart(6, "0")}.${ext}`,
    bytes: 100,
});
const outputs = [
    frame(FRONT, T + 2_000_000_000n, 2, "jpg"),
    frame(FRONT, T, 1),
    frame(FRONT, T + 1n, 3),
    frame(REAR, T + 500n, 1),
    { key: `${FRONT}/thumbnail.png`, bytes: 5 },
    { key: "camera-extraction-report.json", bytes: 9 },
];

describe("camera output index", () => {
    it("groups frames by topic folder, sorts by time and ignores the other outputs", () => {
        const index = indexCameraOutputs(outputs);
        expect(index.topics.map((t) => t.directory)).toEqual([FRONT, REAR]);
        expect(index.topics[0].files.map((f) => f.time)).toEqual([T, T + 1n, T + 2_000_000_000n]);
        expect(index.ignored).toBe(2);
        expect(index.truncated).toBe(false);
    });

    it("keeps nanoseconds exact beyond the double range", () => {
        const index = indexCameraOutputs(outputs);
        const hit = frameAtOrBefore(index.topics[0], T + 1n);
        expect(hit?.time).toBe(T + 1n);
        expect(frameAtOrBefore(index.topics[0], T + 1n)?.path).toContain("_000003.png");
        expect(Number(T) === Number(T + 1n)).toBe(true);
    });

    it("finds the frame at or before the playhead, and none before the first", () => {
        const topic = indexCameraOutputs(outputs).topics[0];
        expect(frameAtOrBefore(topic, T - 1n)).toBeNull();
        expect(frameAtOrBefore(topic, T + 1_999_999_999n)?.time).toBe(T + 1n);
        expect(frameAtOrBefore(topic, T + 9_000_000_000n)?.time).toBe(T + 2_000_000_000n);
        expect(frameAtOrBefore(undefined, T)).toBeNull();
    });

    it("names topics from the report and skips hostile report entries", () => {
        const names = topicNamesFromCameraReport({
            topics: [
                { topic: "/front/camera/image_raw", directory: FRONT },
                { topic: 5, directory: REAR },
                null,
                "x",
                { topic: "t".repeat(500), directory: "d" },
            ],
        });
        expect([...names.entries()]).toEqual([[FRONT, "/front/camera/image_raw"]]);
        expect(topicNamesFromCameraReport(null).size).toBe(0);
        expect(topicNamesFromCameraReport({ topics: "no" }).size).toBe(0);
        const index = indexCameraOutputs(outputs, names);
        expect(index.topics[0].topic).toBe("/front/camera/image_raw");
        expect(index.topics[1].topic).toBe(REAR);
    });

    it("ignores names that are not the writer's, including path tricks", () => {
        const index = indexCameraOutputs([
            { key: "../x/frame_0000000000000000001_000001.png", bytes: 1 },
            { key: "../frame_0000000000000000001_000001.png", bytes: 1 },
            { key: "./frame_0000000000000000001_000001.png", bytes: 1 },
            { key: `${FRONT}/frame_1_000001.png`, bytes: 1 },
            { key: `${FRONT}/sub/frame_0000000000000000001_000001.png`, bytes: 1 },
            { key: `${FRONT}/frame_0000000000000000001_000001.gif`, bytes: 1 },
            { key: 7 as unknown as string, bytes: 1 },
        ]);
        expect(index.topics).toEqual([]);
        expect(index.ignored).toBe(7);
    });

    it("stops indexing at the bound and says so", () => {
        const many = Array.from({ length: MAX_INDEXED_FILES + 3 }, (_, i) =>
            frame(FRONT, BigInt(i), i + 1)
        );
        const index = indexCameraOutputs(many);
        expect(index.topics[0].files).toHaveLength(MAX_INDEXED_FILES);
        expect(index.truncated).toBe(true);
        expect(index.ignored).toBe(3);
    });

    it("reports the extent over all topics", () => {
        const index = indexCameraOutputs(outputs);
        expect(extentOf(index.topics)).toEqual({ start: T, end: T + 2_000_000_000n });
        expect(extentOf([])).toBeNull();
    });
});

// The point cloud job's names: `t<index>-<slug>/<ordinal>-<log time ns>.las` and `index.json`.
describe("point cloud output index", () => {
    const cloudOutputs = [
        { key: "t001-lidar-points/000002-1766000001000000000.las", bytes: 10 },
        { key: "t001-lidar-points/000001-1766000000123456789.las", bytes: 10 },
        { key: "t002-radar/000001-1766000000500000000.las", bytes: 10 },
        { key: "index.json", bytes: 3 },
    ];

    it("reads each time from the file name as exact text", () => {
        const index = indexCloudOutputs(cloudOutputs);
        expect(index.topics.map((t) => t.directory)).toEqual(["t001-lidar-points", "t002-radar"]);
        expect(index.topics[0].files.map((f) => f.time)).toEqual([
            1766000000123456789n,
            1766000001000000000n,
        ]);
        expect(index.ignored).toBe(1);
    });

    it("takes topic names and completeness from index.json and refuses a malformed one", () => {
        const facts = factsFromCloudIndex({
            kind: "pointCloud",
            complete: false,
            reason: "maxCloudsPerRun",
            files: [
                {
                    name: "t001-lidar-points/000001-1766000000123456789.las",
                    topic: "/lidar/points",
                },
                { name: "../evil/000001-1.las", topic: "/x" },
                { name: "t002-radar/000001-1.las", topic: 4 },
            ],
        });
        expect([...facts.names.entries()]).toEqual([["t001-lidar-points", "/lidar/points"]]);
        expect(facts.complete).toBe(false);
        expect(facts.reason).toBe("maxCloudsPerRun");
        expect(factsFromCloudIndex("nope").complete).toBe(false);
        expect(factsFromCloudIndex({ files: "no" }).reason).toBe("indexUnreadable");
        expect(factsFromCloudIndex({ files: [], complete: true, reason: "" }).complete).toBe(true);
    });
});
