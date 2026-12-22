/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { MAX_DRAWN_BOXES } from "./boxMath";
import { Sidecar, isSidecarPossiblyStale } from "./labelsContract";

/** The sentence shown over the scene when the file has no detections file yet. */
export const NOT_LABELED_COPY = {
    header: "This file has not been labeled",
    body: "No detections file was found beside it. Run the Point Cloud Labeling workflow on this file to find objects. The boxes show here once the run finishes.",
} as const;

export const NOTHING_TO_SHOW_COPY = {
    header: "Nothing to draw",
    body: "The run found no boxes and no points are available for this file.",
} as const;

export const POINTS_NOT_AVAILABLE_NOTICE =
    "Points are not available for this run, so only the boxes are drawn.";

export const NOT_VERSIONED_NOTICE =
    "Point tiles are not versioned: the points come from the latest run and may not match the boxes of this version.";

export const STALE_SIDECAR_NOTICE =
    "The boxes describe a different version of the file than the one open. Run the Point Cloud Labeling workflow again to refresh them.";

export const OTHER_RUN_NOTICE =
    "The points and the boxes come from different runs of the workflow. Run it again to bring them together.";

export const BUDGET_NOTICE =
    "Some point tiles were left out to keep the viewer responsive. Zoom to a box to see its surroundings, or open the file in the Potree Viewer for the whole cloud.";

export type TileState =
    | { kind: "loading" }
    /** no tile set for this file */
    | { kind: "none" }
    /** a tile set exists but could not be read; `message` says why */
    | { kind: "unavailable"; message: string }
    | {
          kind: "ready";
          loadedPoints: number;
          totalPoints: number;
          thinned: boolean;
          failedTiles: number;
          skippedForBudget: number;
          fromAnotherRun: boolean;
          /** the file version the tiles were made from, or null when the tile set does not say */
          sourceVersionId: string | null;
      };

export interface NoticeInput {
    sidecar: Sidecar;
    tiles: TileState;
    /** boxes that pass the filters but are not drawn because of the cap */
    hiddenBoxes?: number;
    /** the file version the host opened, when it opened one */
    openVersionId?: string;
    assetVersionId?: string;
}

const formatCount = (count: number) => count.toLocaleString("en-US");

/** The notices to show across the top of the viewer, most important first. */
export function viewerNotices(input: NoticeInput): string[] {
    const { sidecar, tiles } = input;
    const notices: string[] = [];
    if (isSidecarPossiblyStale(sidecar, input.openVersionId)) notices.push(STALE_SIDECAR_NOTICE);
    if (tiles.kind === "none") notices.push(POINTS_NOT_AVAILABLE_NOTICE);
    if (tiles.kind === "unavailable") {
        notices.push(
            `${tiles.message.replace(/\.$/, "")}. Points are not shown, only the boxes are drawn.`
        );
    }
    if (tiles.kind === "ready") {
        if (tiles.fromAnotherRun) notices.push(OTHER_RUN_NOTICE);
        if (tiles.failedTiles > 0) {
            notices.push(
                `${tiles.failedTiles} point ${
                    tiles.failedTiles === 1 ? "tile" : "tiles"
                } could not be loaded.`
            );
        }
        if (tiles.skippedForBudget > 0) notices.push(BUDGET_NOTICE);
    }
    // The file page always names the version it opened, the latest included, so the notice is for a
    // version other than the one the tiles were made from, or one the tile set does not name.
    if (
        tiles.kind === "ready" &&
        (input.assetVersionId ||
            (input.openVersionId && tiles.sourceVersionId !== input.openVersionId))
    ) {
        notices.push(NOT_VERSIONED_NOTICE);
    }
    if (input.hiddenBoxes && input.hiddenBoxes > 0) {
        notices.push(
            `Showing the ${formatCount(MAX_DRAWN_BOXES)} most confident boxes; ${formatCount(
                input.hiddenBoxes
            )} more ${input.hiddenBoxes === 1 ? "box passes" : "boxes pass"} the filters and ${
                input.hiddenBoxes === 1 ? "is" : "are"
            } hidden. Raise the minimum confidence or clear a class to see them.`
        );
    }
    if (sidecar.boxes.length === 0) {
        notices.push(
            sidecar.runConfidence === null
                ? "The run found no boxes."
                : `The run found no boxes at its confidence threshold of ${sidecar.runConfidence}.`
        );
    }
    return notices;
}

/** One line for the info box about the points on screen. */
export function pointsSummary(tiles: TileState): string {
    switch (tiles.kind) {
        case "loading":
            return "Loading points...";
        case "none":
        case "unavailable":
            return "Points: not available";
        case "ready":
            return tiles.thinned || tiles.loadedPoints < tiles.totalPoints
                ? `Points: ${formatCount(tiles.loadedPoints)} of ${formatCount(
                      tiles.totalPoints
                  )} shown`
                : `Points: ${formatCount(tiles.loadedPoints)}`;
    }
}
