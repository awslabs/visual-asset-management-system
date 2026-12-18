/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    LABEL_MAX_LENGTH,
    LabelsFormatError,
    isSidecarPossiblyStale,
    parseSidecar,
    parseTileIndex,
    sidecarKeyFor,
    tilesFromAnotherRun,
} from "./labelsContract";
import { makeDetection, makeIndex, makeSidecar } from "./labelsFixtures.testdata";

describe("sidecarKeyFor", () => {
    it("appends the suffix to the whole file name", () => {
        expect(sidecarKeyFor("a1/survey/scan.laz")).toBe("a1/survey/scan.laz.detections.json");
        expect(sidecarKeyFor("/scan.e57")).toBe("/scan.e57.detections.json");
    });
});

describe("parseTileIndex", () => {
    it("reads the fields the pipeline writes", () => {
        const index = parseTileIndex(makeIndex());
        expect(index.pointFormat).toBe("xyzrgb");
        expect(index.origin).toEqual([500000, 4100000, 0]);
        expect(index.tiles.map((tile) => tile.file)).toEqual(["overview.bin", "detail_0000.bin"]);
        expect(index.thinned).toBe(true);
        expect(index.pipelineExecutionId).toBe("exec-1");
    });

    it("accepts an index that holds only the overview", () => {
        const index = parseTileIndex(makeIndex({ tiles: [(makeIndex().tiles as any[])[0]] }));
        expect(index.tiles).toHaveLength(1);
    });

    it("keeps the first of two tile entries that name one file", () => {
        const [overview, detail] = makeIndex().tiles as any[];
        const tiles = [overview, detail, { ...detail, tileId: "again", pointCount: 99 }];
        const parsed = parseTileIndex(makeIndex({ tiles }));
        expect(parsed.tiles.map((tile) => tile.file)).toEqual(["overview.bin", "detail_0000.bin"]);
        expect(parsed.tiles[1].pointCount).toBe(2);
    });

    it("refuses inverted index bounds and leaves out a tile with inverted bounds", () => {
        expect(() =>
            parseTileIndex(makeIndex({ boundsMin: [10, 0, 0], boundsMax: [0, 10, 5] }))
        ).toThrow(LabelsFormatError);
        const [overview, detail] = makeIndex().tiles as any[];
        const inverted = { ...detail, boundsMin: [5, 0, 0], boundsMax: [0, 5, 5] };
        expect(
            parseTileIndex(makeIndex({ tiles: [overview, inverted] })).tiles.map((t) => t.file)
        ).toEqual(["overview.bin"]);
    });

    it("refuses another schema version and an unknown layout", () => {
        expect(() => parseTileIndex(makeIndex({ schemaVersion: 2 }))).toThrow(LabelsFormatError);
        expect(() => parseTileIndex(makeIndex({ pointFormat: "xyzn" }))).toThrow(LabelsFormatError);
        expect(() => parseTileIndex("nope")).toThrow(LabelsFormatError);
        expect(() => parseTileIndex(makeIndex({ origin: [1, 2] }))).toThrow(LabelsFormatError);
    });

    it("leaves out a tile whose file name has a path in it", () => {
        const tiles = [
            { ...(makeIndex().tiles as any[])[0], file: "../../secret.bin" },
            { ...(makeIndex().tiles as any[])[0], file: "a/b.bin" },
            { ...(makeIndex().tiles as any[])[1], file: ".." },
            (makeIndex().tiles as any[])[1],
        ];
        expect(parseTileIndex(makeIndex({ tiles })).tiles.map((tile) => tile.file)).toEqual([
            "detail_0000.bin",
        ]);
    });
});

describe("parseSidecar", () => {
    it("reads boxes with their world coordinates and heading", () => {
        const sidecar = parseSidecar(
            makeSidecar([
                makeDetection("det_0001", "chair", 0.9, {
                    bbox_obb: { center: [1, 2, 3], size: [4, 5, 6], heading: 0.5 },
                }),
            ])
        );
        expect(sidecar.boxes).toEqual([
            {
                id: "det_0001",
                label: "chair",
                labelIndex: 1,
                confidence: 0.9,
                center: [1, 2, 3],
                size: [4, 5, 6],
                heading: 0.5,
                status: "proposed",
            },
        ]);
        expect(sidecar.runConfidence).toBe(0.5);
        expect(sidecar.sourceVersionId).toBe("v1");
        expect(sidecar.executionId).toBe("exec-1");
    });

    it("accepts a sidecar with no detections", () => {
        expect(parseSidecar(makeSidecar([])).boxes).toEqual([]);
    });

    it("has no run confidence when the sidecar does not record one", () => {
        expect(parseSidecar(makeSidecar([], { options: {} })).runConfidence).toBeNull();
    });

    it("leaves out an entry that is not a readable box and names one without an id", () => {
        const sidecar = parseSidecar(
            makeSidecar([
                makeDetection("", "table", 0.7),
                { id: "bad", label: "x" },
                makeDetection("neg", "x", 0.5, {
                    bbox_obb: { center: [0, 0, 0], size: [-1, 1, 1], heading: 0 },
                }),
                makeDetection("nan", "x", 0.5, {
                    bbox_obb: { center: [0, 0, "a"], size: [1, 1, 1], heading: 0 },
                }),
            ])
        );
        expect(sidecar.boxes.map((box) => box.id)).toEqual(["box_1"]);
    });

    it("refuses a document that is not a detections file", () => {
        expect(() => parseSidecar({ kind: "something-else", detections: [] })).toThrow(
            LabelsFormatError
        );
        expect(() => parseSidecar(null)).toThrow(LabelsFormatError);
        expect(() => parseSidecar({ kind: "pointcloud-detections" })).toThrow(LabelsFormatError);
    });
});

describe("staleness", () => {
    it("is stale only when the open version differs from the one the run read", () => {
        expect(isSidecarPossiblyStale({ sourceVersionId: "v1" }, "v2")).toBe(true);
        expect(isSidecarPossiblyStale({ sourceVersionId: "v1" }, "v1")).toBe(false);
        expect(isSidecarPossiblyStale({ sourceVersionId: "v1" }, undefined)).toBe(false);
        expect(isSidecarPossiblyStale({ sourceVersionId: null }, "v2")).toBe(false);
    });

    it("tells tiles of another run from the sidecar's run", () => {
        expect(tilesFromAnotherRun({ pipelineExecutionId: "a" }, { executionId: "b" })).toBe(true);
        expect(tilesFromAnotherRun({ pipelineExecutionId: "a" }, { executionId: "a" })).toBe(false);
        expect(tilesFromAnotherRun({ pipelineExecutionId: null }, { executionId: "b" })).toBe(
            false
        );
    });
});

describe("parseSidecar ids and labels", () => {
    it("gives a repeated box id a name of its own, so the box list keys stay unique", () => {
        const sidecar = parseSidecar(
            makeSidecar([
                makeDetection("a", "chair", 0.9),
                makeDetection("a", "chair", 0.8),
                makeDetection("", "desk", 0.7),
                makeDetection("box_2", "door", 0.6),
            ])
        );
        const ids = sidecar.boxes.map((box) => box.id);
        expect(ids).toEqual(["a", "box_2", "box_3", "box_4"]);
        expect(new Set(ids).size).toBe(ids.length);
    });

    it("keeps one box per repeated id when many repeat", () => {
        const sidecar = parseSidecar(
            makeSidecar(Array.from({ length: 50 }, () => makeDetection("same", "chair", 0.9)))
        );
        expect(new Set(sidecar.boxes.map((box) => box.id)).size).toBe(50);
    });

    it("cuts a class label to the pipeline's own length", () => {
        const long = "x".repeat(LABEL_MAX_LENGTH + 40);
        const sidecar = parseSidecar(makeSidecar([makeDetection("a", long, 0.9)]));
        expect(sidecar.boxes[0].label).toHaveLength(LABEL_MAX_LENGTH);
        // Control: a label inside the limit is kept as it is.
        const kept = parseSidecar(makeSidecar([makeDetection("b", "chair", 0.9)]));
        expect(kept.boxes[0].label).toBe("chair");
    });
});

describe("parseTileIndex empty tiles", () => {
    it("does not list a tile with no points", () => {
        const [overview, detail] = makeIndex().tiles as any[];
        const index = parseTileIndex(
            makeIndex({
                tiles: [overview, { ...detail, file: "empty.bin", pointCount: 0 }, detail],
            })
        );
        expect(index.tiles.map((tile) => tile.file)).toEqual(["overview.bin", "detail_0000.bin"]);
    });
});
