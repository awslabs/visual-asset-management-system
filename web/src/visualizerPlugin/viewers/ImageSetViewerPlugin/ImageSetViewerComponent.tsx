/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Modal from "@cloudscape-design/components/modal";
import { getPresignedFileUrl } from "../../core/presignedFetch";
import { FileInfo, ViewerPluginProps } from "../../core/types";
import { datasetEntryKey, useDatasetUrls } from "../../core/useDatasetUrls";

export const IMAGE_UNAVAILABLE_MESSAGE = "Image unavailable";

/** Files whose links are minted together in dataset mode: one request per block that came near. */
export const IMAGE_LINK_BLOCK = 25;

/** Images this far past the viewport edge count as near it. */
const NEAR_MARGIN = "400px";

/** What a tile gets back when it asks for its image's URL. */
interface Resolved {
    url?: string;
    /** The reason the image cannot be shown, worded by the API or the link cache. */
    reason?: string;
}

/**
 * How a tile gets its URL. `failedUrl` is set when the browser could not load the last one: the
 * resolver then asks for a re-minted URL.
 */
type Resolver = (file: FileInfo, failedUrl?: string) => Promise<Resolved>;

const tileStyle: React.CSSProperties = {
    width: "160px",
    height: "160px",
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    overflow: "hidden",
    border: "1px solid var(--vams-border-color, #888)",
    borderRadius: "4px",
    padding: 0,
    background: "transparent",
    color: "var(--vams-text-primary)",
};

/**
 * Whether the element is in or near the viewport: true each time it comes back and false when it
 * leaves (true at once where the browser has no observer).
 */
function useNear(ref: React.RefObject<HTMLElement>): boolean {
    const [near, setNear] = useState(typeof IntersectionObserver === "undefined");
    useEffect(() => {
        const element = ref.current;
        if (!element || typeof IntersectionObserver === "undefined") return undefined;
        const observer = new IntersectionObserver(
            (entries) => {
                const last = entries[entries.length - 1];
                if (last) setNear(last.isIntersecting);
            },
            { rootMargin: NEAR_MARGIN }
        );
        observer.observe(element);
        return () => observer.disconnect();
    }, [ref]);
    return near;
}

interface TileProps {
    file: FileInfo;
    resolve: Resolver;
    onOpen: (file: FileInfo, src: string) => void;
}

/**
 * One image. It asks for its URL when it first comes near the viewport and draws the image only
 * while near, so a tile that scrolls away releases its image. When the browser cannot load the
 * image it asks once for a re-minted URL; a second failure shows "Image unavailable".
 */
const Tile: React.FC<TileProps> = ({ file, resolve, onOpen }) => {
    const holder = useRef<HTMLDivElement>(null);
    const near = useNear(holder);
    const [src, setSrc] = useState<string | undefined>(undefined);
    const [message, setMessage] = useState<string | undefined>(undefined);
    const retried = useRef(false);
    const asked = useRef(false);
    const resolveRef = useRef(resolve);
    resolveRef.current = resolve;

    useEffect(() => {
        if (!near || asked.current) return undefined;
        asked.current = true;
        let active = true;
        resolveRef.current(file).then((result) => {
            if (!active) return;
            if (result.url) setSrc(result.url);
            else setMessage(result.reason ?? IMAGE_UNAVAILABLE_MESSAGE);
        });
        return () => {
            active = false;
        };
    }, [near, file]);

    // Back in view after being away: the stored link is tried again, with one re-mint if it expired.
    useEffect(() => {
        if (near) retried.current = false;
    }, [near]);

    const onError = useCallback(async () => {
        if (retried.current || !src) {
            setMessage(IMAGE_UNAVAILABLE_MESSAGE);
            setSrc(undefined);
            return;
        }
        retried.current = true;
        const failed = src;
        const result = await resolveRef.current(file, failed);
        if (!result.url || result.url === failed) {
            setMessage(result.reason ?? IMAGE_UNAVAILABLE_MESSAGE);
            setSrc(undefined);
            return;
        }
        setSrc(result.url);
    }, [file, src]);

    return (
        <div ref={holder} style={{ display: "inline-block", margin: "4px" }}>
            <div style={tileStyle}>
                {message ? (
                    <span style={{ padding: "8px", fontSize: "12px" }}>{message}</span>
                ) : src && near ? (
                    <button
                        type="button"
                        aria-label={`Open ${file.filename}`}
                        onClick={() => onOpen(file, src)}
                        style={{ ...tileStyle, border: "none", cursor: "zoom-in" }}
                    >
                        <img
                            src={src}
                            alt={`${file.filename} preview`}
                            onError={onError}
                            style={{ maxWidth: "100%", maxHeight: "100%", objectFit: "contain" }}
                        />
                    </button>
                ) : (
                    <span style={{ fontSize: "12px" }}>{src ? "" : "Loading..."}</span>
                )}
            </div>
            <div
                style={{
                    maxWidth: "160px",
                    fontSize: "12px",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                }}
                title={file.filename}
            >
                {file.filename}
            </div>
        </div>
    );
};

/**
 * A block of dataset tiles sharing one link cache. The cache mints the block's links in one bulk
 * request when the first of its tiles comes near the viewport, so a set of 1,500 images makes at
 * most 1,500 / IMAGE_LINK_BLOCK requests, and none for a block that never comes near.
 */
const DatasetBlock: React.FC<{ files: FileInfo[]; onOpen: TileProps["onOpen"] }> = ({
    files,
    onOpen,
}) => {
    const urls = useDatasetUrls(files);
    const urlsRef = useRef(urls);
    urlsRef.current = urls;
    const resolve = useCallback<Resolver>(async (f, failedUrl) => {
        const cache = urlsRef.current;
        if (failedUrl !== undefined) await cache.reportExpired(f, failedUrl);
        const url = await cache.getUrl(f);
        if (url) return { url };
        const status = cache.status(f);
        return { reason: status.state === "unavailable" ? status.reason : undefined };
    }, []);
    return (
        <>
            {files.map((file) => (
                <Tile key={datasetEntryKey(file)} file={file} resolve={resolve} onOpen={onOpen} />
            ))}
        </>
    );
};

/** A visualize-mode tile: the authorized download route signs each image. */
const SignedTile: React.FC<{
    file: FileInfo;
    host: { databaseId: string; assetId: string; assetVersionId?: string };
    onOpen: TileProps["onOpen"];
}> = ({ file, host, onOpen }) => {
    const controllerRef = useRef<AbortController | null>(null);
    if (controllerRef.current === null) controllerRef.current = new AbortController();
    useEffect(() => {
        const controller = controllerRef.current;
        return () => controller?.abort();
    }, []);
    const resolve = useCallback<Resolver>(
        async (f, failedUrl) => {
            try {
                const url = await getPresignedFileUrl(
                    {
                        databaseId: f.databaseId ?? host.databaseId,
                        assetId: f.assetId ?? host.assetId,
                        // The key the host gave, with no slash trimmed or collapsed.
                        key: f.key,
                        versionId: f.versionId,
                        assetVersionId: host.assetVersionId,
                        signal: controllerRef.current?.signal,
                    },
                    "Failed to load image",
                    { fresh: failedUrl !== undefined }
                );
                return { url };
            } catch (e) {
                return { reason: e instanceof Error ? e.message : IMAGE_UNAVAILABLE_MESSAGE };
            }
        },
        [host.databaseId, host.assetId, host.assetVersionId]
    );
    return <Tile file={file} resolve={resolve} onOpen={onOpen} />;
};

const ImageSetViewerComponent: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    versionId,
    assetVersionId,
    multiFiles,
    datasetMode,
    datasetFiles,
}) => {
    const [open, setOpen] = useState<{ file: FileInfo; src: string } | null>(null);
    const files: FileInfo[] = useMemo(() => {
        if (datasetMode) return datasetFiles ?? [];
        if (multiFiles && multiFiles.length > 0) return multiFiles;
        if (!assetKey) return [];
        const name = assetKey.split("/").filter(Boolean).pop() ?? assetKey;
        return [{ filename: name, key: assetKey, isDirectory: false, versionId }];
    }, [datasetMode, datasetFiles, multiFiles, assetKey, versionId]);
    const blocks = useMemo(() => {
        const out: FileInfo[][] = [];
        for (let i = 0; i < files.length; i += IMAGE_LINK_BLOCK) {
            out.push(files.slice(i, i + IMAGE_LINK_BLOCK));
        }
        return out;
    }, [files]);
    const host = useMemo(
        () => ({ databaseId, assetId, assetVersionId }),
        [databaseId, assetId, assetVersionId]
    );
    const onOpen = useCallback((file: FileInfo, src: string) => setOpen({ file, src }), []);

    if (files.length === 0) return <div style={{ padding: "12px 16px" }}>No images</div>;
    return (
        <div style={{ width: "100%", height: "100%", overflow: "auto", padding: "8px" }}>
            {datasetMode
                ? blocks.map((block) => (
                      <DatasetBlock key={datasetEntryKey(block[0])} files={block} onOpen={onOpen} />
                  ))
                : files.map((file) => (
                      <SignedTile
                          key={datasetEntryKey(file)}
                          file={file}
                          host={host}
                          onOpen={onOpen}
                      />
                  ))}
            <Modal
                visible={open !== null}
                onDismiss={() => setOpen(null)}
                size="max"
                header={open?.file.filename ?? ""}
                closeAriaLabel="Close"
            >
                {open && (
                    <img
                        src={open.src}
                        alt={`${open.file.filename}`}
                        style={{
                            maxWidth: "100%",
                            maxHeight: "75vh",
                            display: "block",
                            margin: "0 auto",
                        }}
                    />
                )}
            </Modal>
        </div>
    );
};

export default ImageSetViewerComponent;
