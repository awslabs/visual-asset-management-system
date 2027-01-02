/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The column types come from the pipeline's own schema inference on the ROS 2 Humble message
 * definitions, and the result rows from the API's own cell conversion (see
 * `testdata/generateTrajectoryFixture.py`), so a time in nanoseconds is text and a non-finite double
 * is the text `NaN`, exactly as a deployment returns them.
 */

import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import { BUCKET_ALIAS, buildExtentRequest, type SeriesLayout } from "./bucketAdapter";
import {
    findPositionSources,
    findTransformSource,
    listTransformTables,
    needsTransformReprocess,
    trajectoryTables,
} from "./trajectoryColumns";
import {
    bucketStartNs,
    buildTrajectory,
    readCoordinate,
    readFrames,
    readPairs,
    thinIndexes,
} from "./trajectoryModel";
import {
    buildFramesRequest,
    buildPairsRequest,
    buildTrajectoryRequest,
    MAX_FRAME_PAIRS,
    chooseTrajectoryBucketMs,
    TRAJECTORY_TARGET_POINTS,
} from "./trajectoryRequest";
import fixture from "./testdata/trajectoryFixture.json";
import transformFixture from "./testdata/transformFixture.json";

const EXTRACTOR = fixture.tables["nav_msgs/msg/Odometry"].slice(0, 6);
const table = (name: keyof typeof fixture.tables, as: string): DataCatalogSchemaTable => ({
    table: as,
    source: "mcap",
    columns: fixture.tables[name].map(([n, type]) => ({ name: n, type })),
});
const odometry = table("nav_msgs/msg/Odometry", "odom");
const pose = table("geometry_msgs/msg/PoseStamped", "pose_topic");
const tf = table("tf2_msgs/msg/TFMessage", "tf");

describe("real column types", () => {
    it("start with the extractor columns", () => {
        expect(EXTRACTOR.map(([n]) => n)).toEqual([
            "relative_key",
            "version_id",
            "log_time_ns",
            "publish_time_ns",
            "sequence",
            "payload_bytes",
        ]);
    });
});

describe("findPositionSources", () => {
    it("reads an odometry table: pose.pose.position, its orientation, the header frame, log_time_ns", () => {
        const [source] = findPositionSources(odometry);
        expect(source.positionPath).toBe("pose.pose.position");
        expect(source.x).toEqual({ column: "pose", field: ["pose", "position", "x"] });
        expect(source.quaternion?.w).toEqual({
            column: "pose",
            field: ["pose", "orientation", "w"],
        });
        expect(source.frame).toEqual({ column: "header", field: ["frame_id"] });
        expect(source.timePath).toBe("log_time_ns");
        expect(source.timeIsTimestamp).toBe(false);
    });

    it("reads a pose table one level shallower", () => {
        const [source] = findPositionSources(pose);
        expect(source.positionPath).toBe("pose.position");
        expect(source.y).toEqual({ column: "pose", field: ["position", "y"] });
    });

    it("finds no source in a tf2 table, file_index, or a table without a time column", () => {
        expect(findPositionSources(tf)).toEqual([]);
        expect(findPositionSources({ table: "file_index", columns: [] })).toEqual([]);
        expect(
            findPositionSources({
                table: "x",
                columns: [{ name: "position", type: "struct<x:double,y:double,z:double>" }],
            })
        ).toEqual([]);
    });

    it("refuses a position struct with a non-numeric member or a missing axis", () => {
        const base = [{ name: "log_time_ns", type: "bigint" }];
        const text = {
            table: "a",
            columns: [...base, { name: "position", type: "struct<x:string,y:double,z:double>" }],
        };
        const flat = {
            table: "b",
            columns: [...base, { name: "position", type: "struct<x:double,y:double>" }],
        };
        expect(findPositionSources(text)).toEqual([]);
        expect(findPositionSources(flat)).toEqual([]);
    });

    it("lists the drawable tables and names the tf tables it cannot draw", () => {
        const tables = [odometry, pose, tf];
        expect(trajectoryTables(tables).map((entry) => entry.table.table)).toEqual([
            "odom",
            "pose_topic",
        ]);
        expect(listTransformTables(tables)).toEqual(["tf"]);
    });
});

describe("requests", () => {
    const [source] = findPositionSources(odometry);
    const axis = { kind: "integer", unit: "ns" } as const;

    it("groups the rows by frame", () => {
        const request = buildFramesRequest(source);
        expect(request?.mode).toBe("aggregate");
        expect(request?.groupBy).toEqual([source.frame]);
        expect(request?.limit).toBe(21);
    });

    it("asks for the average x, y, z and orientation per time bucket, in one frame", () => {
        const { request, layout } = buildTrajectoryRequest({
            source,
            axis,
            fromMs: 0,
            toMs: 100_000,
            frame: "odom",
        });
        const names = request.select?.map((s) => ("as" in s ? s.as : ""));
        expect(names).toEqual([BUCKET_ALIAS, ...Array.from({ length: 7 }, (_, i) => `v${i}_avg`)]);
        expect(layout.values.map((v) => v.path)).toEqual(["x", "y", "z", "qx", "qy", "qz", "qw"]);
        expect(
            JSON.stringify(request.where, (_, v) => (typeof v === "bigint" ? v.toString() : v))
        ).toContain('"literal":"odom"');
        expect(request.limit).toBe(TRAJECTORY_TARGET_POINTS + 1);
    });

    it("chooses a bucket width that keeps the path at or under 5,000 points", () => {
        for (const rangeMs of [1000, 100_000, 3_600_000, 86_400_000, 30 * 86_400_000]) {
            const width = chooseTrajectoryBucketMs(rangeMs, axis);
            expect(Math.ceil(rangeMs / width)).toBeLessThanOrEqual(TRAJECTORY_TARGET_POINTS);
        }
        // 100 s at 5,000 points is the 50 ms step of the ladder.
        expect(chooseTrajectoryBucketMs(100_000, axis)).toBe(50);
        // A range beyond the ladder takes the widest step.
        expect(chooseTrajectoryBucketMs(10 ** 13, axis)).toBe(604_800_000);
    });

    it("reads the time span with the frame condition", () => {
        const extent = buildExtentRequest(source.table, source.timeRef);
        expect(extent.select).toHaveLength(2);
    });
});

describe("bucketStartNs and readCoordinate", () => {
    it("is exact for text above 2^53 and for numbers below it", () => {
        const axis = { kind: "integer", unit: "ns" } as const;
        expect(bucketStartNs("1766000000000000001", axis)).toBe(BigInt("1766000000000000001"));
        expect(bucketStartNs(1500, axis)).toBe(BigInt(1500));
        expect(bucketStartNs(2, { kind: "integer", unit: "s" })).toBe(BigInt(2_000_000_000));
        expect(bucketStartNs("2026-12-23T10:00:00.000Z", { kind: "timestamp" })).toBe(
            BigInt(Date.parse("2026-12-23T10:00:00Z")) * BigInt(1_000_000)
        );
    });

    it("is null for null, junk and fractions of text", () => {
        const axis = { kind: "integer", unit: "ns" } as const;
        for (const bad of [null, undefined, "abc", "1.5", NaN, {}, "123456789012345678901234"]) {
            expect(bucketStartNs(bad, axis)).toBeNull();
        }
    });

    it("reads finite numbers and numeric text only", () => {
        expect(readCoordinate(1.5)).toBe(1.5);
        expect(readCoordinate("-2.5e-3")).toBe(-0.0025);
        for (const bad of [
            NaN,
            "NaN",
            "Infinity",
            "-Infinity",
            null,
            undefined,
            "",
            " ",
            true,
            {},
        ]) {
            expect(readCoordinate(bad)).toBeNull();
        }
    });
});

describe("thinIndexes", () => {
    it("keeps everything at or under the limit and the ends above it", () => {
        expect(thinIndexes(3, 5)).toEqual([0, 1, 2]);
        const kept = thinIndexes(12_345, 5000);
        expect(kept).toHaveLength(5000);
        expect(kept[0]).toBe(0);
        expect(kept[kept.length - 1]).toBe(12_344);
        expect(new Set(kept).size).toBe(kept.length);
    });
});

describe("buildTrajectory on rows shaped by the real writers", () => {
    const [source] = findPositionSources(odometry);
    const { layout } = buildTrajectoryRequest({
        source,
        axis: { kind: "integer", unit: "ns" },
        fromMs: 0,
        toMs: 100_000,
        frame: "odom",
    });
    const options = {
        id: "d/a/odom",
        label: "odom",
        frameId: "odom",
        bucketNs: BigInt(fixture.bucketNs),
    };
    const result = fixture.pathResult as { columns: { name: string }[]; rows: unknown[][] };

    it("builds a path from the fixture, dropping the NaN and the NULL bucket", () => {
        const built = buildTrajectory(result, layout, options);
        expect(built.dropped).toBe(2);
        expect(built.path?.timesNs).toHaveLength(998);
        expect(built.path?.frameId).toBe("odom");
        expect(built.path?.upAxis).toBe("z");
        expect(built.path?.timesNs[0]).toBe(BigInt(fixture.startNs));
        // 10 m circle: every point is about 10 m from the origin
        const xyz = built.path!.xyz;
        for (let i = 0; i < 998; i += 97) {
            expect(Math.hypot(xyz[3 * i], xyz[3 * i + 1])).toBeCloseTo(10, 1);
        }
        // The two dropped buckets are single missing points, not gaps (300 ms is within the rule's 10 medians).
        expect(built.path?.breaks).toEqual([]);
        expect(built.path?.quat).toHaveLength(998 * 4);
    });

    it("breaks the line where a long stretch is missing", () => {
        const rows = result.rows.filter((_, i) => i < 300 || i >= 700);
        const built = buildTrajectory({ ...result, rows }, layout, options);
        expect(built.path?.breaks).toEqual([300 - 2]); // two earlier rows were dropped (NaN, NULL)
    });

    it("keeps the first of two rows with one start, and sorts rows that arrive out of order", () => {
        const [a, b, c] = result.rows.slice(30, 33);
        const built = buildTrajectory({ ...result, rows: [c, a, a, b] }, layout, options);
        expect(Array.from(built.path!.timesNs)).toEqual(
            [a, b, c].map((r) => BigInt(r[0] as string))
        );
    });

    it("thins above the contract limit and says how many points were left out", () => {
        const base = BigInt(fixture.startNs);
        const rows = Array.from({ length: 6000 }, (_, i) => [
            (base + BigInt(i) * BigInt(1_000_000)).toString(),
            i,
            0,
            0,
            0,
            0,
            0,
            1,
        ]);
        const built = buildTrajectory({ ...result, rows }, layout, options);
        expect(built.path?.timesNs).toHaveLength(5000);
        expect(built.thinned).toBe(1000);
    });

    it("refuses an empty result and a result with no finite position, with different reasons", () => {
        expect(buildTrajectory({ ...result, rows: [] }, layout, options).reason).toMatch(/no rows/);
        const bad = [["1766000000000000000", "NaN", "NaN", "NaN", 0, 0, 0, 1]];
        expect(buildTrajectory({ ...result, rows: bad }, layout, options).reason).toMatch(/finite/);
    });

    it("refuses a result that lacks the columns that were asked for", () => {
        const built = buildTrajectory({ columns: [{ name: "other" }], rows: [] }, layout, options);
        expect(built.path).toBeUndefined();
        expect(built.reason).toMatch(/position columns/);
    });

    it("makes a path without orientations when the table has none, and keeps NaN orientation as unknown", () => {
        const noQuat: SeriesLayout = { ...layout, values: layout.values.slice(0, 3) };
        const built = buildTrajectory(result, noQuat, options);
        expect(built.path?.quat).toBeUndefined();
        const rows = [["1766000000000000000", 1, 2, 3, "NaN", 0, 0, 1]];
        const withNan = buildTrajectory({ ...result, rows }, layout, options);
        expect(Number.isNaN(withNan.path!.quat![0])).toBe(true);
    });

    it("carries the cut flag of a truncated query", () => {
        expect(buildTrajectory(result, layout, { ...options, truncated: true }).truncated).toBe(
            true
        );
    });

    it("scales with coordinates in metres as recorded: a far map frame stays exact in 64 bits", () => {
        const rows = [
            ["1766000000000000000", 500_000.123, 4_500_000.456, 12.5, 0, 0, 0, 1],
            ["1766000000100000000", 500_001.123, 4_500_000.456, 12.5, 0, 0, 0, 1],
        ];
        const built = buildTrajectory({ ...result, rows }, layout, options);
        expect(built.path?.xyz[0]).toBe(500_000.123);
    });
});

describe("readFrames", () => {
    it("reads the real frame rows", () => {
        expect(readFrames(fixture.framesResult)).toEqual([{ name: "odom", rows: 2000 }]);
        expect(readFrames({ columns: [], rows: [] })).toEqual([]);
    });
});

describe("the derived transforms table (real pipeline output)", () => {
    const tfTable = transformFixture.table as DataCatalogSchemaTable;
    const source = findTransformSource(tfTable)!;
    const axis = { kind: "integer", unit: "ns" } as const;

    it("is a transform source with the flat translation and rotation columns", () => {
        expect(source.kind).toBe("transform");
        expect(source.x).toEqual({ column: "translation_x" });
        expect(source.quaternion?.w).toEqual({ column: "rotation_w" });
        expect(source.parent).toEqual({ column: "parent_frame_id" });
        expect(source.child).toEqual({ column: "child_frame_id" });
        expect(findPositionSources(tfTable)).toEqual([source]);
        expect(trajectoryTables([tf, tfTable]).map((e) => e.table.table)).toEqual([tfTable.table]);
    });

    it("is not a transform source when a column is missing or has another type", () => {
        const without = {
            ...tfTable,
            columns: tfTable.columns.filter((c) => c.name !== "rotation_w"),
        };
        expect(findTransformSource(without)).toBeUndefined();
        const textX = {
            ...tfTable,
            columns: tfTable.columns.map((c) =>
                c.name === "translation_x" ? { ...c, type: "string" } : c
            ),
        };
        expect(findTransformSource(textX)).toBeUndefined();
    });

    it("asks to reprocess only while the tf list table has no derived table", () => {
        expect(needsTransformReprocess([tf])).toBe(true);
        expect(needsTransformReprocess([tf, tfTable])).toBe(false);
        expect(needsTransformReprocess([odometry])).toBe(false);
    });

    it("groups by the frame pair, and reads one direct edge", () => {
        const pairs = buildPairsRequest(source)!;
        expect(pairs.groupBy).toEqual([source.parent, source.child]);
        expect(pairs.limit).toBe(MAX_FRAME_PAIRS + 1);
        expect(readPairs(transformFixture.pairsResult)).toEqual([
            { parent: "odom", child: "base_link", rows: 2000 },
            { parent: "map", child: "odom", rows: 1 },
        ]);
        const { request } = buildTrajectoryRequest({
            source,
            axis,
            fromMs: 0,
            toMs: 100_000,
            pair: { parent: "odom", child: "base_link" },
        });
        const where = JSON.stringify(request.where, (_, v) =>
            typeof v === "bigint" ? v.toString() : v
        );
        expect(where).toContain('"column":"parent_frame_id"},"op":"eq","literal":"odom"');
        expect(where).toContain('"column":"child_frame_id"},"op":"eq","literal":"base_link"');
    });

    it("builds the child's path in the parent frame from the real bucket rows", () => {
        const { layout } = buildTrajectoryRequest({
            source,
            axis,
            fromMs: 0,
            toMs: 100_000,
            pair: { parent: "odom", child: "base_link" },
        });
        const built = buildTrajectory(transformFixture.pathResult, layout, {
            id: "d/a/tf_transforms/odom/base_link",
            label: "tf_transforms (base_link)",
            frameId: "odom",
            bucketNs: BigInt(transformFixture.bucketNs),
        });
        expect(built.dropped).toBe(0);
        expect(built.path?.timesNs).toHaveLength(1000);
        expect(built.path?.timesNs[0]).toBe(BigInt(transformFixture.startNs));
        const xyz = built.path!.xyz;
        expect(Math.hypot(xyz[0], xyz[1])).toBeCloseTo(10, 1);
        expect(built.path?.frameId).toBe("odom");
        expect(built.path?.quat?.[3]).toBeCloseTo(
            transformFixture.pathResult.rows[0][7] as number,
            9
        );
    });

    it("matches the pipeline's columns and row", () => {
        expect(transformFixture.rowCount).toBe(2001);
        expect(transformFixture.firstRow.parent_frame_id).toBe("odom");
        expect(transformFixture.partArrowTypes.header_stamp_ns).toBe("int64");
    });
});
