/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
    isRequestBlocked: () => false,
}));
jest.mock("../../../services/APIService", () => ({
    downloadAsset: jest.fn(),
    isRequestBlocked: () => false,
}));

import { apiClient } from "../../../services/apiClient";
import { downloadAsset } from "../../../services/APIService";
import {
    QUARANTINE_REFUSAL_BODY,
    QUARANTINE_REFUSAL_MESSAGE,
    QUARANTINE_REFUSAL_STATUS,
    QUARANTINE_REFUSED_DOWNLOAD,
} from "../../core/quarantineRefusal.testdata";
import { DATASET_URL_DENIED_MESSAGE } from "../../core/useDatasetUrls";
import VideoViewerComponent from "./VideoViewerComponent";

const post = apiClient.post as jest.Mock;
const download = downloadAsset as jest.Mock;

let generation = 0;
function mint() {
    post.mockImplementation(async (_p: string, opts: any) => {
        generation += 1;
        const n = generation;
        return {
            expiresIn: 60,
            files: opts.body.keys.map((k: any) => ({
                key: k.key,
                success: true,
                downloadUrl: `https://s3.example${k.key}?gen=${n}`,
            })),
        };
    });
}

const clip = {
    filename: "clip.mp4",
    key: "/clip.mp4",
    isDirectory: false,
    assetId: "a1",
    databaseId: "db1",
};

const props = (extra: any = {}): any => ({
    assetId: "a1",
    databaseId: "db1",
    viewerMode: "wide",
    onViewerModeChange: () => undefined,
    ...extra,
});

const dataset = (extra: any = {}) =>
    render(
        <VideoViewerComponent {...props({ datasetMode: true, datasetFiles: [clip], ...extra })} />
    );

const videoEl = () => document.querySelector("video") as HTMLVideoElement;

beforeEach(() => {
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    jest.spyOn(console, "error").mockImplementation(() => undefined);
    post.mockReset();
    download.mockReset();
    generation = 0;
    Object.defineProperty(HTMLMediaElement.prototype, "pause", {
        configurable: true,
        value: jest.fn(),
    });
    mint();
});

afterEach(() => jest.restoreAllMocks());

describe("VideoViewerComponent visualize mode", () => {
    it("mints one URL with downloadAsset", async () => {
        download.mockResolvedValue([true, "https://s3.example/clip.mp4?x=1"]);
        render(<VideoViewerComponent {...props({ assetKey: "/clip.mp4" })} />);
        await waitFor(() => expect(videoEl()).not.toBeNull());
        expect(download).toHaveBeenCalledTimes(1);
        expect(post).not.toHaveBeenCalled();
    });

    it("shows the API's refusal", async () => {
        download.mockResolvedValue(QUARANTINE_REFUSED_DOWNLOAD);
        render(<VideoViewerComponent {...props({ assetKey: "/clip.mp4" })} />);
        expect(await screen.findByText(new RegExp(QUARANTINE_REFUSAL_MESSAGE))).toBeInTheDocument();
    });
});

describe("VideoViewerComponent dataset mode", () => {
    it("resumes at the saved currentTime after an error", async () => {
        dataset();
        await waitFor(() => expect(videoEl()).not.toBeNull());
        expect(videoEl().src).toContain("gen=1");
        videoEl().currentTime = 12.5;
        await act(async () => {
            fireEvent.error(videoEl());
        });
        await waitFor(() => expect(videoEl().src).toContain("gen=2"));
        expect(post).toHaveBeenCalledTimes(2);
        videoEl().currentTime = 0;
        fireEvent.loadedMetadata(videoEl());
        expect(videoEl().currentTime).toBe(12.5);
    });

    it("seeks to startNs - fileStartNs and pauses at endNs", async () => {
        dataset({
            datasetContext: {
                timeRange: { startNs: "1730000005000000000", endNs: "1730000010000000000" },
                fileStartNs: { "/clip.mp4": "1730000000000000000" },
            },
        });
        await waitFor(() => expect(videoEl()).not.toBeNull());
        fireEvent.loadedMetadata(videoEl());
        expect(videoEl().currentTime).toBe(5);
        videoEl().currentTime = 10.01;
        fireEvent.timeUpdate(videoEl());
        expect(HTMLMediaElement.prototype.pause).toHaveBeenCalled();
    });

    it("a file without a start time plays from its beginning", async () => {
        dataset({
            datasetContext: {
                timeRange: { startNs: "1730000005000000000", endNs: "1730000010000000000" },
            },
        });
        await waitFor(() => expect(videoEl()).not.toBeNull());
        videoEl().currentTime = 3;
        fireEvent.loadedMetadata(videoEl());
        expect(videoEl().currentTime).toBe(0);
    });

    it("a second error on the re-minted link shows the failure and the denial reason", async () => {
        dataset();
        await waitFor(() => expect(videoEl()).not.toBeNull());
        await act(async () => {
            fireEvent.error(videoEl());
        });
        await waitFor(() => expect(videoEl().src).toContain("gen=2"));
        await act(async () => {
            fireEvent.error(videoEl());
        });
        expect(await screen.findByText(/Failed to load video file/)).toBeInTheDocument();
        expect(screen.getByText(new RegExp(DATASET_URL_DENIED_MESSAGE))).toBeInTheDocument();
        expect(post).toHaveBeenCalledTimes(2);
    });

    it("shows a refused mint as the API answered", async () => {
        post.mockImplementation(async () => {
            const error: any = new Error("refused");
            error.status = QUARANTINE_REFUSAL_STATUS;
            error.body = QUARANTINE_REFUSAL_BODY;
            throw error;
        });
        dataset();
        expect(await screen.findByText(QUARANTINE_REFUSAL_MESSAGE)).toBeInTheDocument();
        expect(videoEl()).toBeNull();
    });
});
