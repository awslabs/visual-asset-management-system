/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Sidecar } from "./labelsContract";
import {
    BUDGET_NOTICE,
    NOT_VERSIONED_NOTICE,
    OTHER_RUN_NOTICE,
    POINTS_NOT_AVAILABLE_NOTICE,
    STALE_SIDECAR_NOTICE,
    TileState,
    pointsSummary,
    viewerNotices,
} from "./labelsNotices";

const box = (id: string) => ({
    id,
    label: "chair",
    labelIndex: 1,
    confidence: 0.9,
    center: [0, 0, 0] as [number, number, number],
    size: [1, 1, 1] as [number, number, number],
    heading: 0,
    status: "proposed",
});

const sidecar = (overrides: Partial<Sidecar> = {}): Sidecar => ({
    boxes: [box("a")],
    runConfidence: 0.5,
    sourceVersionId: "v1",
    executionId: "exec-1",
    ...overrides,
});

const ready = (overrides: Partial<Extract<TileState, { kind: "ready" }>> = {}): TileState => ({
    kind: "ready",
    loadedPoints: 100,
    totalPoints: 100,
    thinned: false,
    failedTiles: 0,
    skippedForBudget: 0,
    fromAnotherRun: false,
    sourceVersionId: "v1",
    ...overrides,
});

describe("viewerNotices", () => {
    it("has none for boxes and points that agree", () => {
        expect(viewerNotices({ sidecar: sidecar(), tiles: ready() })).toEqual([]);
    });

    it("says points are not available when the file has no tiles", () => {
        expect(viewerNotices({ sidecar: sidecar(), tiles: { kind: "none" } })).toEqual([
            POINTS_NOT_AVAILABLE_NOTICE,
        ]);
    });

    it("names why tiles could not be read and says only the boxes are drawn", () => {
        const [notice] = viewerNotices({
            sidecar: sidecar(),
            tiles: {
                kind: "unavailable",
                message: "You do not have permission to view or download this file.",
            },
        });
        expect(notice).toBe(
            "You do not have permission to view or download this file. Points are not shown, only the boxes are drawn."
        );
    });

    it("says nothing about points while they load", () => {
        expect(viewerNotices({ sidecar: sidecar(), tiles: { kind: "loading" } })).toEqual([]);
    });

    it("warns when the open version is not the one the run read", () => {
        expect(viewerNotices({ sidecar: sidecar(), tiles: ready(), openVersionId: "v2" })).toEqual([
            STALE_SIDECAR_NOTICE,
            NOT_VERSIONED_NOTICE,
        ]);
    });

    it("says nothing when the open version is the one the tiles were made from", () => {
        expect(viewerNotices({ sidecar: sidecar(), tiles: ready(), openVersionId: "v1" })).toEqual(
            []
        );
    });

    it("warns when the tile set does not name the version it was made from", () => {
        expect(
            viewerNotices({
                sidecar: sidecar(),
                tiles: ready({ sourceVersionId: null }),
                openVersionId: "v1",
            })
        ).toEqual([NOT_VERSIONED_NOTICE]);
    });

    it("warns that tiles are not versioned for an asset version too", () => {
        expect(
            viewerNotices({ sidecar: sidecar(), tiles: ready(), assetVersionId: "av1" })
        ).toEqual([NOT_VERSIONED_NOTICE]);
    });

    it("warns about tiles of another run, failed tiles and the budget", () => {
        const notices = viewerNotices({
            sidecar: sidecar(),
            tiles: ready({ fromAnotherRun: true, failedTiles: 2, skippedForBudget: 3 }),
        });
        expect(notices).toEqual([
            OTHER_RUN_NOTICE,
            "2 point tiles could not be loaded.",
            BUDGET_NOTICE,
        ]);
        expect(viewerNotices({ sidecar: sidecar(), tiles: ready({ failedTiles: 1 }) })).toEqual([
            "1 point tile could not be loaded.",
        ]);
    });

    it("says when the run found no boxes, with the threshold when it is known", () => {
        expect(viewerNotices({ sidecar: sidecar({ boxes: [] }), tiles: ready() })).toEqual([
            "The run found no boxes at its confidence threshold of 0.5.",
        ]);
        expect(
            viewerNotices({
                sidecar: sidecar({ boxes: [], runConfidence: null }),
                tiles: ready(),
            })
        ).toEqual(["The run found no boxes."]);
    });
});

describe("the box cap notice", () => {
    it("names the count shown and the count hidden", () => {
        const [notice] = viewerNotices({
            sidecar: sidecar(),
            tiles: ready(),
            hiddenBoxes: 1234,
        });
        expect(notice).toContain("Showing the 2,000 most confident boxes; 1,234 more boxes pass");
        expect(notice).toContain("are hidden");
    });

    it("says nothing when no box is hidden, and speaks of one box in the singular", () => {
        expect(viewerNotices({ sidecar: sidecar(), tiles: ready(), hiddenBoxes: 0 })).toEqual([]);
        expect(viewerNotices({ sidecar: sidecar(), tiles: ready(), hiddenBoxes: 1 })[0]).toContain(
            "1 more box passes"
        );
    });
});

describe("pointsSummary", () => {
    it("states what is on screen", () => {
        expect(pointsSummary({ kind: "loading" })).toBe("Loading points...");
        expect(pointsSummary({ kind: "none" })).toBe("Points: not available");
        expect(pointsSummary({ kind: "unavailable", message: "x" })).toBe("Points: not available");
        expect(pointsSummary(ready({ loadedPoints: 1234567, totalPoints: 1234567 }))).toBe(
            "Points: 1,234,567"
        );
        expect(
            pointsSummary(ready({ loadedPoints: 3000000, totalPoints: 46000000, thinned: true }))
        ).toBe("Points: 3,000,000 of 46,000,000 shown");
    });
});
