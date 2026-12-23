/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    CaptureCameraView,
    contentWriterExecution,
    fileExtension,
    initialViewFromSidecar,
    NEAR_PLANE_RANGE,
    OrbitView,
    orbitFor,
    ViewedFile,
} from "./captureCameraView";
import type { Vec3 } from "./splatOrientation";

// The map the Splat Toolbox export applies to .ply and .sog outputs: (x, y, z) -> (-x, -z, -y).
const PLY_MAP = [
    [-1, 0, 0],
    [0, 0, -1],
    [0, -1, 0],
];

const sidecar = (overrides: Record<string, unknown> = {}) => ({
    schema: "vams.splat.cameras",
    version: 1,
    frame: "model",
    up: [0, 0, 1],
    nearPlane: 0.01,
    files: { ".sog": { matrix: PLY_MAP }, ".ply": { matrix: PLY_MAP } },
    initialView: { camera: 1, target: [1, 2, 3] },
    cameras: [
        { image: "a.png", position: [0, 0, 0], forward: [1, 0, 0], up: [0, 0, 1] },
        { image: "b.png", position: [4, 5, 6], forward: [0, 1, 0], up: [0, 0, 1], fovY: 38.5 },
    ],
    output: { databaseId: "db-1", assetId: "asset-1", executionId: "exec-1" },
    ...overrides,
});

// The file the camera file was written for: its asset, and the execution that wrote the viewed version.
const VIEWED: ViewedFile = { databaseId: "db-1", assetId: "asset-1", executionId: "exec-1" };

describe("fileExtension", () => {
    it("is the lower-case extension of the viewed file, which selects its map", () => {
        expect(fileExtension("/run-1/scene.sog")).toBe(".sog");
        expect(fileExtension("imports/a1/run-1/scene.PLY")).toBe(".ply");
        expect(fileExtension("/run-1/scene.viewer.sog")).toBe(".sog");
    });

    it("is empty for a key without an extension", () => {
        expect(fileExtension("/run.1/scene")).toBe("");
    });
});

describe("initialViewFromSidecar", () => {
    it("maps the initial camera into the stored coordinates of the viewed format", () => {
        const view = initialViewFromSidecar(sidecar(), ".sog", VIEWED) as CaptureCameraView;
        expect(view.position).toEqual([-4, -6, -5]);
        expect(view.target).toEqual([-1, -3, -2]);
        expect(view.fovY).toBe(38.5);
        expect(view.nearPlane).toBe(0.01);
    });

    it("has no view for a format the file does not map", () => {
        expect(initialViewFromSidecar(sidecar(), ".spz", VIEWED)).toBeNull();
    });

    it.each([
        ["another schema", { schema: "something.else" }],
        ["a later version", { version: 2 }],
        ["a camera index out of range", { initialView: { camera: 5, target: [1, 2, 3] } }],
        ["a target that is not three numbers", { initialView: { camera: 1, target: [1, 2] } }],
        ["a matrix with a non-numeric entry", { files: { ".sog": { matrix: [[1, 0, "x"]] } } }],
    ])("rejects %s", (_label, overrides) => {
        expect(initialViewFromSidecar(sidecar(overrides), ".sog", VIEWED)).toBeNull();
    });

    it("rejects a document that is not an object", () => {
        expect(initialViewFromSidecar(null, ".sog", VIEWED)).toBeNull();
        expect(initialViewFromSidecar("cameras", ".sog", VIEWED)).toBeNull();
    });

    it("drops a field of view outside (0, 180)", () => {
        const doc = sidecar();
        (doc.cameras[1] as any).fovY = 200;
        expect(initialViewFromSidecar(doc, ".sog", VIEWED)?.fovY).toBeUndefined();
    });

    it.each([
        // A value far past the trained one would clip away the scene the camera looks at.
        [100, NEAR_PLANE_RANGE.max],
        [0.5, NEAR_PLANE_RANGE.max],
        [1e-9, NEAR_PLANE_RANGE.min],
        [0.01, 0.01],
        [0.05, 0.05],
    ])("keeps a near plane of %p inside the accepted range (%p)", (nearPlane, expected) => {
        expect(initialViewFromSidecar(sidecar({ nearPlane }), ".sog", VIEWED)?.nearPlane).toBe(
            expected
        );
    });

    it.each([0, -1, "0.01", null])("drops a near plane of %p", (nearPlane) => {
        const view = initialViewFromSidecar(
            sidecar({ nearPlane }),
            ".sog",
            VIEWED
        ) as CaptureCameraView;
        expect(view).not.toBeNull();
        expect(view.nearPlane).toBeUndefined();
    });
});

describe("initialViewFromSidecar: only for the file the camera file was written for", () => {
    // The pipeline writes the camera file before the workflow's output step decides whether to land the
    // splat, so a file at its path may be one the run never wrote.
    it("uses a camera file whose output names the viewed file's asset and the execution that wrote it", () => {
        expect(initialViewFromSidecar(sidecar(), ".sog", VIEWED)).not.toBeNull();
    });

    it.each([
        ["another database", { ...VIEWED, databaseId: "db-2" }],
        ["another asset", { ...VIEWED, assetId: "asset-2" }],
        ["a version another execution wrote", { ...VIEWED, executionId: "exec-2" }],
        ["a version no workflow execution wrote", { ...VIEWED, executionId: undefined }],
    ])("frames the bounding box for a file of %s", (_case, viewed) => {
        expect(initialViewFromSidecar(sidecar(), ".sog", viewed)).toBeNull();
    });

    it.each([
        ["no output", { output: undefined }],
        ["an output that is not an object", { output: "asset-1" }],
        ["an output without an execution", { output: { databaseId: "db-1", assetId: "asset-1" } }],
        [
            "an output with an empty execution",
            { output: { databaseId: "db-1", assetId: "asset-1", executionId: "" } },
        ],
    ])("frames the bounding box for a camera file with %s", (_case, overrides) => {
        expect(initialViewFromSidecar(sidecar(overrides), ".sog", VIEWED)).toBeNull();
        expect(
            initialViewFromSidecar(sidecar(overrides), ".sog", { ...VIEWED, executionId: "" })
        ).toBeNull();
    });
});

describe("contentWriterExecution", () => {
    const written = (
        versionId: string,
        executionId: string,
        extra: Record<string, unknown> = {}
    ) => ({
        versionId,
        isLatest: false,
        changeSource: "workflowExecution",
        changeWorkflowExecutionId: executionId,
        assetVersionIds: [],
        ...extra,
    });
    const info = (...versions: Record<string, unknown>[]) => ({ versions });

    it("names the execution that wrote the latest version when no version is pinned", () => {
        const answer = info(written("v2", "exec-2", { isLatest: true }), written("v1", "exec-1"));
        expect(contentWriterExecution(answer)).toBe("exec-2");
    });

    it("reads the pinned S3 version", () => {
        const answer = info(written("v2", "exec-2", { isLatest: true }), written("v1", "exec-1"));
        expect(contentWriterExecution(answer, "v1")).toBe("exec-1");
    });

    it("reads the version an asset version records before the S3 version, as the download does", () => {
        const answer = info(
            written("v2", "exec-2", { isLatest: true }),
            written("v1", "exec-1", { assetVersionIds: [{ id: "3", label: "v3" }] })
        );
        expect(contentWriterExecution(answer, "v2", "3")).toBe("exec-1");
        expect(contentWriterExecution(answer, undefined, "4")).toBeUndefined();
    });

    it("follows a primary-type change back to the version whose content it kept", () => {
        const answer = info(
            {
                versionId: "v3",
                isLatest: true,
                changeSource: "fileMetadataUpdate",
                changeAssetFileVersionFrom: "v2",
            },
            {
                versionId: "v2",
                changeSource: "fileMetadataUpdate",
                changeAssetFileVersionFrom: "v1",
            },
            written("v1", "exec-1")
        );
        expect(contentWriterExecution(answer)).toBe("exec-1");
    });

    it.each([
        ["an upload", { changeSource: "upload", changeWorkflowExecutionId: "" }],
        ["a move", { changeSource: "fileMove", changeAssetFileVersionFrom: "v0" }],
        ["a copy", { changeSource: "fileCopy", changeAssetFileVersionFrom: "v0" }],
        ["an unarchive", { changeSource: "fileUnarchive" }],
    ])("names no execution for a version written by %s", (_case, fields) => {
        const answer = info(
            { versionId: "v2", isLatest: true, ...fields },
            written("v0", "exec-1")
        );
        expect(contentWriterExecution(answer)).toBeUndefined();
    });

    it("names no execution for a metadata change whose source version is not listed or loops", () => {
        const update = (versionId: string, from: string, isLatest = false) => ({
            versionId,
            isLatest,
            changeSource: "fileMetadataUpdate",
            changeAssetFileVersionFrom: from,
        });
        expect(contentWriterExecution(info(update("v2", "v1", true)))).toBeUndefined();
        expect(
            contentWriterExecution(info(update("v2", "v1", true), update("v1", "v2")))
        ).toBeUndefined();
    });

    it("names no execution for a pinned version the answer does not list", () => {
        expect(contentWriterExecution(info(written("v1", "exec-1")), "v9")).toBeUndefined();
    });

    it("reads the answer's own fields when it lists no versions", () => {
        const answer = { changeSource: "workflowExecution", changeWorkflowExecutionId: "exec-1" };
        expect(contentWriterExecution(answer)).toBe("exec-1");
    });

    it.each([null, undefined, "info", 7])("names no execution for an answer of %p", (answer) => {
        expect(contentWriterExecution(answer)).toBeUndefined();
    });
});

describe("orbitFor", () => {
    const placed = (target: Vec3, distance: number, yaw: number, pitch: number): Vec3 => [
        target[0] + distance * Math.sin(yaw) * Math.cos(pitch),
        target[1] + distance * Math.sin(pitch),
        target[2] + distance * Math.cos(yaw) * Math.cos(pitch),
    ];

    it.each([
        [[0.78, 0.17, -0.89] as Vec3, [-0.47, -0.15, -0.65] as Vec3],
        [[3, -2, 1] as Vec3, [0, 0, 0] as Vec3],
        [[-1, 4, -6] as Vec3, [2, 1, 0.5] as Vec3],
    ])("places the orbit camera back at %j looking at %j", (position, target) => {
        const orbit = orbitFor(position, target) as OrbitView;
        const back = placed(orbit.target, orbit.distance, orbit.yaw, orbit.pitch);
        back.forEach((value, axis) => expect(value).toBeCloseTo(position[axis], 6));
    });

    it("keeps the pitch inside the orbit controls' limit", () => {
        const orbit = orbitFor([0, 10, 0], [0, 0, 0]) as OrbitView;
        expect(orbit.pitch).toBeLessThan(Math.PI / 2);
    });

    it("has no orbit when the camera sits on its target", () => {
        expect(orbitFor([1, 1, 1], [1, 1, 1])).toBeNull();
    });
});
