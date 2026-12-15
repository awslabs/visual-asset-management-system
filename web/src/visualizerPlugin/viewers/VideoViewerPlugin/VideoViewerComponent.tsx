/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { downloadAsset } from "../../../services/APIService";
import { downloadFailureMessage } from "../../core/streamFailure";
import { FileInfo, ViewerPluginProps } from "../../core/types";
import { datasetEntryKey, useDatasetUrls } from "../../core/useDatasetUrls";
import { datasetSeekWindow } from "./datasetSeek";

/** Files whose links are minted together in dataset mode. */
export const DATASET_LINK_BLOCK = 25;
/** HTMLMediaElement MediaError.MEDIA_ERR_DECODE. */
const MEDIA_ERR_DECODE = 3;
const VIDEO_DECODE_MESSAGE = "This browser cannot decode the video.";
const VIDEO_UNPLAYABLE_MESSAGE =
    "The video could not be played. Its link may have expired, or the file may not be playable.";

const centered: React.CSSProperties = {
    display: "flex",
    flexDirection: "column",
    justifyContent: "center",
    alignItems: "center",
    height: "100%",
    fontSize: "16px",
};

/**
 * Dataset mode: the files of `datasetFiles`, one playing at a time with previous and next. Links
 * come from the dataset URL cache, which re-mints them; a file that fails to play is reported as
 * expired once and resumes at its saved time on the fresh link.
 */
const DatasetVideoViewer: React.FC<ViewerPluginProps> = ({ datasetFiles, datasetContext }) => {
    const files: FileInfo[] = datasetFiles ?? [];
    const [index, setIndex] = useState(0);
    // Links are minted for the block of files around the opened one, not for the whole dataset:
    // opening one of 1,500 videos signs and audits DATASET_LINK_BLOCK links, and moving to another
    // block mints that block.
    const blockStart = Math.floor(index / DATASET_LINK_BLOCK) * DATASET_LINK_BLOCK;
    const blockFiles = useMemo(
        () => (datasetFiles ?? []).slice(blockStart, blockStart + DATASET_LINK_BLOCK),
        [datasetFiles, blockStart]
    );
    const urls = useDatasetUrls(blockFiles);
    const urlsRef = useRef(urls);
    urlsRef.current = urls;
    const [src, setSrc] = useState<string | undefined>(undefined);
    const [error, setError] = useState<string | null>(null);
    const [loading, setLoading] = useState(true);
    const videoRef = useRef<HTMLVideoElement>(null);
    const pendingSeek = useRef<number | null>(null);
    const srcRef = useRef<string | undefined>(undefined);
    const current: FileInfo | undefined = files[Math.min(index, Math.max(files.length - 1, 0))];
    const currentKey = current ? datasetEntryKey(current) : "";

    useEffect(() => {
        let active = true;
        setSrc(undefined);
        srcRef.current = undefined;
        setError(null);
        setLoading(true);
        pendingSeek.current = null;
        if (!current) {
            setLoading(false);
            return;
        }
        urlsRef.current.getUrl(current).then((url) => {
            if (!active) return;
            const status = urlsRef.current.status(current);
            if (!url || status.state === "unavailable") {
                setError(status.state === "unavailable" ? status.reason : "unavailable");
            } else {
                srcRef.current = url;
                setSrc(url);
            }
            setLoading(false);
        });
        return () => {
            active = false;
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [currentKey, files.length, blockStart]);

    const onMediaError = useCallback(async () => {
        const video = videoRef.current;
        if (!current || !video) return;
        // Only a failure that looks like a dead link, on a link that is due for renewal or past
        // its expiry, asks for a new one. A decode error is a problem with the file, and a link
        // that is not due is not the cause: either shows a file error and mints nothing.
        const code = video.error?.code;
        if (code === MEDIA_ERR_DECODE || !urlsRef.current.isDue(current)) {
            setError(
                `Failed to load video file\n${
                    code === MEDIA_ERR_DECODE ? VIDEO_DECODE_MESSAGE : VIDEO_UNPLAYABLE_MESSAGE
                }`
            );
            return;
        }
        pendingSeek.current = video.currentTime;
        const failed = video.currentSrc || srcRef.current;
        await urlsRef.current.reportExpired(current, failed);
        const url = await urlsRef.current.getUrl(current);
        const status = urlsRef.current.status(current);
        if (!url || url === failed || status.state === "unavailable") {
            // Ambiguous: the link may have been refused, or the file may not be playable.
            setError(`Failed to load video file\n${VIDEO_UNPLAYABLE_MESSAGE}`);
            return;
        }
        srcRef.current = url;
        setSrc(url);
    }, [current]);

    const onLoadedMetadata = useCallback(() => {
        const video = videoRef.current;
        if (!video || !current) return;
        if (pendingSeek.current !== null) {
            video.currentTime = pendingSeek.current;
            pendingSeek.current = null;
            return;
        }
        const window = datasetSeekWindow(datasetContext, current.key);
        video.currentTime = window ? window.startSeconds : 0;
    }, [current, datasetContext]);

    const onTimeUpdate = useCallback(() => {
        const video = videoRef.current;
        if (!video || !current) return;
        const window = datasetSeekWindow(datasetContext, current.key);
        if (window && video.currentTime >= window.endSeconds) video.pause();
    }, [current, datasetContext]);

    if (!current) {
        return <div style={{ ...centered, color: "var(--vams-text-secondary)" }}>No files</div>;
    }

    return (
        <div style={{ ...centered, justifyContent: "flex-start", backgroundColor: "#000" }}>
            <div
                style={{
                    display: "flex",
                    gap: "8px",
                    alignItems: "center",
                    padding: "4px 8px",
                    color: "#fff",
                    width: "100%",
                }}
            >
                <button
                    type="button"
                    aria-label="Previous video"
                    disabled={index <= 0}
                    onClick={() => setIndex((i) => Math.max(0, i - 1))}
                >
                    Previous
                </button>
                <span>
                    {current.filename} ({index + 1} of {files.length})
                </span>
                <button
                    type="button"
                    aria-label="Next video"
                    disabled={index >= files.length - 1}
                    onClick={() => setIndex((i) => Math.min(files.length - 1, i + 1))}
                >
                    Next
                </button>
            </div>
            {loading && <div style={{ ...centered, color: "#fff" }}>Loading video...</div>}
            {!loading && error && (
                <div
                    style={{
                        ...centered,
                        color: "var(--vams-color-error)",
                        whiteSpace: "pre-line",
                    }}
                >
                    {error}
                </div>
            )}
            {!loading && !error && src && (
                <video
                    ref={videoRef}
                    src={src}
                    controls
                    style={{ maxWidth: "100%", maxHeight: "100%", width: "auto", height: "auto" }}
                    onError={onMediaError}
                    onLoadedMetadata={onLoadedMetadata}
                    onTimeUpdate={onTimeUpdate}
                >
                    Your browser does not support the video tag.
                </video>
            )}
        </div>
    );
};

const SingleVideoViewer: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
}) => {
    const [videoUrl, setVideoUrl] = useState<string>("");
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const loadVideo = async () => {
            if (!assetKey) return;

            try {
                setLoading(true);
                setError(null);

                console.log("VideoViewerComponent loading file:", {
                    assetId,
                    databaseId,
                    key: assetKey,
                    assetVersionId: assetVersionId,
                    downloadType: "assetFile",
                });

                const response = await downloadAsset({
                    assetId: assetId,
                    databaseId: databaseId,
                    key: assetKey,
                    versionId: versionId,
                    assetVersionId: assetVersionId as any,
                    downloadType: "assetFile",
                });

                if (response !== false && Array.isArray(response)) {
                    if (response[0] === false) {
                        console.error("Error downloading video file:", response);
                        throw new Error(
                            downloadFailureMessage(response, "Failed to download video file")
                        );
                    } else {
                        // Presigned URL — log the key, not the signed URL.
                        console.log("Successfully loaded video file:", assetKey);
                        setVideoUrl(response[1]);
                    }
                } else {
                    throw new Error("Invalid response format");
                }
            } catch (error) {
                console.error("Error in video download:", error);
                setError(error instanceof Error ? error.message : "Failed to load video");
            } finally {
                setLoading(false);
            }
        };

        loadVideo();
    }, [assetId, assetKey, databaseId, versionId, assetVersionId]);

    if (loading) {
        return (
            <div
                style={{
                    display: "flex",
                    justifyContent: "center",
                    alignItems: "center",
                    height: "100%",
                    fontSize: "16px",
                    color: "var(--vams-text-secondary)",
                }}
            >
                Loading video...
            </div>
        );
    }

    if (error) {
        return (
            <div
                style={{
                    display: "flex",
                    justifyContent: "center",
                    alignItems: "center",
                    height: "100%",
                    fontSize: "16px",
                    color: "var(--vams-color-error)",
                }}
            >
                Error: {error}
            </div>
        );
    }

    return (
        <div
            style={{
                display: "flex",
                justifyContent: "center",
                alignItems: "center",
                height: "100%",
                backgroundColor: "#000",
            }}
        >
            <video
                src={videoUrl}
                controls
                style={{
                    maxWidth: "100%",
                    maxHeight: "100%",
                    width: "auto",
                    height: "auto",
                }}
                onError={() => setError("Failed to load video file")}
            >
                Your browser does not support the video tag.
            </video>
        </div>
    );
};

const VideoViewerComponent: React.FC<ViewerPluginProps> = (props) =>
    props.datasetMode ? <DatasetVideoViewer {...props} /> : <SingleVideoViewer {...props} />;

export default VideoViewerComponent;
