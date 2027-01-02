/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createPlayheadClock, formatEpochNs } from "../../../visualizerPlugin/core/playheadClock";
import { LAS_PLAIN_BASE64 } from "./lasFixtures.testdata";

const mockGetRos2Job = jest.fn();
jest.mock("../api/assetDataCatalogAPIService", () => ({
    getRos2Job: (...args: unknown[]) => mockGetRos2Job(...args),
}));
const mockFetchPresigned = jest.fn();
jest.mock("../../../visualizerPlugin/core/presignedFetch", () => ({
    fetchPresignedFile: (...args: unknown[]) => mockFetchPresigned(...args),
}));

import CameraPane, { NO_FRAME_TEXT } from "./CameraPane";
import PointCloudPane, { NO_CLOUD_TEXT } from "./PointCloudPane";
import { LAS_REFUSAL_TEXT } from "./lasReader";

const SECOND = 1_000_000_000n;
const T = 1_766_000_000n * SECOND;
const DIR = "front_camera_image_raw-476921bc";
const frameName = (time: bigint, n: number) =>
    `${DIR}/frame_${String(time).padStart(19, "0")}_${String(n).padStart(6, "0")}.png`;
const FRAMES = [
    frameName(T + 1n * SECOND, 1),
    frameName(T + 2n * SECOND, 2),
    frameName(T + 4n * SECOND, 3),
];

/** The job route answers one page of outputs; two pages here so the paging is real. */
const answerOutputs = (keys: string[]) => {
    mockGetRos2Job.mockImplementation(
        async (_db: string, _asset: string, _job: string, page?: { outputsStart?: number }) => {
            const start = page?.outputsStart ?? 0;
            const size = 2;
            const slice = keys.slice(start, start + size).map((key) => ({ key, bytes: 10 }));
            const next = start + size < keys.length ? start + size : undefined;
            return [
                true,
                { outputs: slice, ...(next !== undefined ? { outputsNextStart: next } : {}) },
            ];
        }
    );
};
// A PNG header declaring a 4 x 4 picture: the camera pane checks the declared size before it decodes.
const TINY_PNG = new Uint8Array([
    0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13, 0x49, 0x48, 0x44, 0x52, 0, 0, 0, 4,
    0, 0, 0, 4,
]);
const bytesResponse = (bytes: ArrayBuffer | Uint8Array) => {
    const copy = bytes instanceof Uint8Array ? bytes.slice().buffer : bytes;
    return {
        headers: { get: () => String((copy as ArrayBuffer).byteLength) },
        arrayBuffer: async () => copy,
    };
};

beforeAll(() => {
    (URL as any).createObjectURL = jest.fn((blob: Blob) => `blob:${blob.size}:${Math.random()}`);
    (URL as any).revokeObjectURL = jest.fn();
});
beforeEach(() => {
    mockGetRos2Job.mockReset();
    mockFetchPresigned.mockReset();
    (URL.createObjectURL as jest.Mock).mockClear();
    (URL.revokeObjectURL as jest.Mock).mockClear();
});

const makeClock = () => createPlayheadClock({ initialRange: { start: T, end: T + 10n * SECOND } });

describe("camera pane", () => {
    it("lists every page of outputs, then shows the frame at or before the playhead", async () => {
        answerOutputs([...FRAMES, `${DIR}/thumbnail.png`]);
        mockFetchPresigned.mockResolvedValue(bytesResponse(TINY_PNG));
        const clock = makeClock();
        const onExtent = jest.fn();
        render(
            <CameraPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="job1"
                onExtent={onExtent}
            />
        );
        // Before the first frame: the empty line, and nothing is fetched.
        await screen.findByTestId("playback-camera-empty");
        expect(screen.getByTestId("playback-camera-empty").textContent).toBe(NO_FRAME_TEXT);
        expect(mockFetchPresigned).not.toHaveBeenCalled();
        expect(mockGetRos2Job).toHaveBeenCalledTimes(2);
        expect(onExtent).toHaveBeenLastCalledWith({ start: T + 1n * SECOND, end: T + 4n * SECOND });

        act(() => clock.seek(T + 3n * SECOND));
        const image = await screen.findByTestId("playback-camera-image");
        expect(image.getAttribute("alt")).toBe(
            `Camera frame of ${DIR} at ${formatEpochNs(T + 2n * SECOND)}`
        );
        expect(mockFetchPresigned).toHaveBeenCalledTimes(1);
        expect(mockFetchPresigned.mock.calls[0][0].key).toBe(
            `/.vams-catalog/ros2/job1/${FRAMES[1]}`
        );
        expect(screen.getByTestId("playback-camera-time").textContent).toContain("Frame time");
    });

    it("says so when the playhead moves back before the first frame", async () => {
        answerOutputs(FRAMES);
        mockFetchPresigned.mockResolvedValue(bytesResponse(TINY_PNG));
        const clock = makeClock();
        render(
            <CameraPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="job1"
                onExtent={jest.fn()}
            />
        );
        await screen.findByTestId("playback-camera-empty");
        act(() => clock.seek(T + 5n * SECOND));
        await screen.findByTestId("playback-camera-image");
        act(() => clock.seek(T));
        await screen.findByTestId("playback-camera-empty");
    });

    it("shows a failed frame as text in its own pane", async () => {
        answerOutputs(FRAMES);
        mockFetchPresigned.mockRejectedValue(
            new Error("You do not have permission to view this file.")
        );
        const clock = makeClock();
        render(
            <CameraPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="job1"
                onExtent={jest.fn()}
            />
        );
        await screen.findByTestId("playback-camera-empty");
        act(() => clock.seek(T + 3n * SECOND));
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toBe("You do not have permission to view this file.");
    });

    it("shows the API's refusal when the job cannot be listed, and no job as a plain line", async () => {
        mockGetRos2Job.mockResolvedValue([false, { message: "Job not found", blocked: false }]);
        const first = render(
            <CameraPane
                clock={makeClock()}
                databaseId="db"
                assetId="a1"
                jobId="gone"
                onExtent={jest.fn()}
            />
        );
        expect((await screen.findByRole("alert")).textContent).toBe("Job not found");
        first.unmount();
        render(
            <CameraPane clock={makeClock()} databaseId="db" assetId="a1" onExtent={jest.fn()} />
        );
        expect(screen.getByText(/No finished job of this kind/)).toBeTruthy();
    });

    it("keeps at most 12 frames and releases the rest", async () => {
        const many = Array.from({ length: 16 }, (_, i) =>
            frameName(T + BigInt(i + 1) * SECOND, i + 1)
        );
        answerOutputs(many);
        mockFetchPresigned.mockImplementation(async () => bytesResponse(TINY_PNG));
        jest.useFakeTimers();
        try {
            const clock = createPlayheadClock({
                initialRange: { start: T, end: T + 20n * SECOND },
            });
            render(
                <CameraPane
                    clock={clock}
                    databaseId="db"
                    assetId="a1"
                    jobId="job1"
                    onExtent={jest.fn()}
                />
            );
            await act(async () => {
                await Promise.resolve();
            });
            for (let i = 1; i <= 16; i++) {
                await act(async () => {
                    clock.seek(T + BigInt(i) * SECOND + 1n);
                    jest.advanceTimersByTime(300);
                    await Promise.resolve();
                    await Promise.resolve();
                });
            }
            expect((URL.createObjectURL as jest.Mock).mock.calls.length).toBe(16);
            expect((URL.revokeObjectURL as jest.Mock).mock.calls.length).toBe(4);
        } finally {
            jest.useRealTimers();
        }
    });

    it("starts at most one frame load per interval while the playhead jumps", async () => {
        answerOutputs(FRAMES);
        mockFetchPresigned.mockResolvedValue(bytesResponse(TINY_PNG));
        jest.useFakeTimers();
        try {
            const clock = makeClock();
            render(
                <CameraPane
                    clock={clock}
                    databaseId="db"
                    assetId="a1"
                    jobId="job1"
                    onExtent={jest.fn()}
                />
            );
            await act(async () => {
                await Promise.resolve();
            });
            await act(async () => {
                clock.seek(T + 1n * SECOND + 1n);
                clock.seek(T + 2n * SECOND + 1n);
                clock.seek(T + 4n * SECOND + 1n);
                await Promise.resolve();
            });
            expect(mockFetchPresigned).toHaveBeenCalledTimes(1);
            await act(async () => {
                jest.advanceTimersByTime(300);
                await Promise.resolve();
            });
            const keys = mockFetchPresigned.mock.calls.map((c) => c[0].key);
            expect(keys[keys.length - 1]).toBe(`/.vams-catalog/ros2/job1/${FRAMES[2]}`);
            expect(keys.length).toBeLessThanOrEqual(2);
        } finally {
            jest.useRealTimers();
        }
    });
});

describe("point cloud pane", () => {
    const CLOUD_DIR = "t001-lidar-points";
    const cloudName = (time: bigint, n: number) =>
        `${CLOUD_DIR}/${String(n).padStart(6, "0")}-${time}.las`;
    const lasBytes = () => {
        const buffer = Buffer.from(LAS_PLAIN_BASE64, "base64");
        return new Uint8Array(buffer);
    };
    let context: { clearRect: jest.Mock; fillRect: jest.Mock; fillStyle: string };

    beforeEach(() => {
        context = { clearRect: jest.fn(), fillRect: jest.fn(), fillStyle: "" };
        jest.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
            () => context as unknown as CanvasRenderingContext2D
        );
    });
    afterEach(() => jest.restoreAllMocks());

    it("draws the cloud at or before the playhead from a LAS file the job wrote", async () => {
        answerOutputs([cloudName(T + 1n * SECOND, 1), cloudName(T + 5n * SECOND, 2)]);
        mockFetchPresigned.mockResolvedValue(bytesResponse(lasBytes()));
        const clock = makeClock();
        render(
            <PointCloudPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="c1"
                onExtent={jest.fn()}
            />
        );
        await screen.findByTestId("playback-cloud-empty");
        expect(screen.getByTestId("playback-cloud-empty").textContent).toBe(NO_CLOUD_TEXT);
        act(() => clock.seek(T + 2n * SECOND));
        const canvas = await screen.findByTestId("playback-cloud-canvas");
        expect(canvas.getAttribute("aria-label")).toMatch(/4 points/);
        expect(canvas.getAttribute("tabindex")).toBe("0");
        expect(mockFetchPresigned.mock.calls[0][0].key).toBe(
            `/.vams-catalog/ros2/c1/${cloudName(T + 1n * SECOND, 1)}`
        );
        await waitFor(() => expect(context.fillRect).toHaveBeenCalled());
        expect(context.fillRect.mock.calls.length).toBeLessThanOrEqual(4);
    });

    it("redraws when a key turns the cloud", async () => {
        answerOutputs([cloudName(T + 1n * SECOND, 1)]);
        mockFetchPresigned.mockResolvedValue(bytesResponse(lasBytes()));
        const clock = makeClock();
        render(
            <PointCloudPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="c1"
                onExtent={jest.fn()}
            />
        );
        await screen.findByTestId("playback-cloud-empty");
        act(() => clock.seek(T + 2n * SECOND));
        const canvas = await screen.findByTestId("playback-cloud-canvas");
        await waitFor(() => expect(context.fillRect).toHaveBeenCalled());
        const before = context.fillRect.mock.calls
            .map((c) => `${c[0].toFixed(2)},${c[1].toFixed(2)}`)
            .join("|");
        fireEvent.keyDown(canvas, { key: "ArrowRight" });
        await waitFor(() => {
            const after = context.fillRect.mock.calls
                .slice(-4)
                .map((c) => `${c[0].toFixed(2)},${c[1].toFixed(2)}`)
                .join("|");
            expect(after).not.toBe(before);
        });
    });

    const drawnPoints = () =>
        context.fillRect.mock.calls
            .slice(-4)
            .map((c: number[]) => `${c[0].toFixed(2)},${c[1].toFixed(2)}`)
            .join("|");

    it("turns the cloud with buttons and with a pointer drag, and shows a height legend", async () => {
        // jsdom has no PointerEvent: a mouse event carries the coordinates the pane reads.
        (window as any).PointerEvent = (window as any).PointerEvent ?? MouseEvent;
        answerOutputs([cloudName(T + 1n * SECOND, 1)]);
        mockFetchPresigned.mockResolvedValue(bytesResponse(lasBytes()));
        const clock = makeClock();
        render(
            <PointCloudPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="c1"
                onExtent={jest.fn()}
            />
        );
        await screen.findByTestId("playback-cloud-empty");
        act(() => clock.seek(T + 2n * SECOND));
        const canvas = await screen.findByTestId("playback-cloud-canvas");
        await waitFor(() => expect(context.fillRect).toHaveBeenCalled());
        expect(screen.getByTestId("playback-cloud-legend").textContent).toMatch(/low.*high/);
        expect(canvas.getAttribute("role")).toBe("group");

        let before = drawnPoints();
        fireEvent.click(screen.getByLabelText("Turn the cloud right"));
        await waitFor(() => expect(drawnPoints()).not.toBe(before));

        before = drawnPoints();
        fireEvent.pointerDown(canvas, { clientX: 100, clientY: 100, pointerId: 1 });
        fireEvent.pointerMove(canvas, { clientX: 160, clientY: 100, pointerId: 1 });
        fireEvent.pointerUp(canvas, { pointerId: 1 });
        await waitFor(() => expect(drawnPoints()).not.toBe(before));

        before = drawnPoints();
        fireEvent.pointerMove(canvas, { clientX: 220, clientY: 100, pointerId: 1 }); // no drag in progress
        expect(drawnPoints()).toBe(before);

        fireEvent.click(screen.getByTestId("playback-cloud-reset"));
        fireEvent.click(screen.getByLabelText("Zoom in"));
        fireEvent.wheel(canvas, { deltaY: -100 });
    });

    it("refuses a hostile file with a sentence and draws nothing", async () => {
        answerOutputs([cloudName(T + 1n * SECOND, 1)]);
        const hostile = lasBytes();
        new DataView(hostile.buffer).setUint32(107, 0xffffffff, true);
        mockFetchPresigned.mockResolvedValue(bytesResponse(hostile));
        const clock = makeClock();
        render(
            <PointCloudPane
                clock={clock}
                databaseId="db"
                assetId="a1"
                jobId="c1"
                onExtent={jest.fn()}
            />
        );
        await screen.findByTestId("playback-cloud-empty");
        act(() => clock.seek(T + 2n * SECOND));
        expect((await screen.findByRole("alert")).textContent).toBe(LAS_REFUSAL_TEXT.truncatedData);
        expect(screen.queryByTestId("playback-cloud-canvas")).toBeNull();
    });
});
