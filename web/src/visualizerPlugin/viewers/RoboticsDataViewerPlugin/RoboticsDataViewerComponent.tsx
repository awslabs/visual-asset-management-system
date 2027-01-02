/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Robotics Data Viewer: frames the Lichtblick web app that web/customInstalls/robotics/ builds into
 * /viewers/robotics/ and opens the selected robotics logs in it (.mcap and ROS 1 .bag by HTTP Range
 * request, ROS 2 .db3 and PX4 .ulg/.ulog downloaded whole).
 *
 * Each file is presigned under its own database and asset, so a selection may span assets and each
 * file is authorized on its own: a denied, archived or missing file is shown as that file's state
 * while the others open. The presigned URLs reach the framed app only in the URL fragment of the
 * iframe `src` (see roboticsDeepLink.ts), and none is ever logged.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Alert from "@cloudscape-design/components/alert";
import Spinner from "@cloudscape-design/components/spinner";
import { downloadAsset } from "../../../services/APIService";
import { downloadStatusMessage } from "../../core/streamFailure";
import { FileInfo, ViewerPluginProps } from "../../core/types";
import { datasetEntryKey, useDatasetUrls } from "../../core/useDatasetUrls";
import { URL_EXPIRED_MESSAGE_TYPE } from "../../../../customInstalls/robotics/overlay/vamsSourceSafety";
import {
    buildDeepLink,
    checkSelection,
    fileNameOf,
    maxWholeFileBytes,
    roboticsBasePath,
    wholeFileOverLimitMessage,
    type RoboticsSource,
} from "./roboticsDeepLink";
import styles from "./RoboticsDataViewer.module.css";

interface SelectedFile {
    key: string;
    assetId: string;
    databaseId: string;
    versionId?: string;
    assetVersionId?: string;
    /** The file's size when the file list carries it (multi-file selections). */
    size?: number;
}

interface FileError {
    name: string;
    message: string;
}

/** One file's download URL, or why it could not be prepared. */
type PreparedFile = { name: string; url: string } | { name: string; error: string };

type Phase = "preparing" | "loading" | "ready" | "failed";

/** What the user is told when a file's download URL could not be prepared: the shared wording for
 *  a refused download (#1211), decided only by the API's status, or the API's message otherwise.
 *  The backend's denial reason is not echoed. */
const describeFailure = (status: unknown, message: unknown): string =>
    downloadStatusMessage(
        typeof status === "number" ? status : undefined,
        typeof message === "string" && message.length > 0
            ? message
            : "The file could not be prepared for viewing."
    );

/** Shown after a dataset reload that replaced expired links. */
export const ROBOTICS_RELOAD_NOTICE =
    "The links to these files expired, so the viewer reloaded them. Playback restarted from the beginning.";

/**
 * Whether a window message is the framed app's "links expired" notice: from this page's own origin
 * and from the app's frame, and of the expected type. Anything else is ignored.
 */
export function isRoboticsUrlExpiredMessage(
    event: MessageEvent,
    frame: Window | null | undefined
): boolean {
    return (
        !!frame &&
        event.origin === window.location.origin &&
        event.source === frame &&
        (event.data as { type?: unknown } | null)?.type === URL_EXPIRED_MESSAGE_TYPE
    );
}

/**
 * Dataset mode: the dataset's files open in one app session, their links minted in bulk by
 * `useDatasetUrls`. The deep link is built once at open (a timer re-mint never changes `src`); when
 * the app reports that its links expired, the files are re-reported, re-minted and the frame is
 * reloaded, restarting playback from the beginning (no playback time is passed to the app).
 */
const DatasetRoboticsViewer: React.FC<ViewerPluginProps> = ({ datasetFiles, customParameters }) => {
    const basePath = roboticsBasePath(customParameters);
    const maxBytes = maxWholeFileBytes(customParameters);
    const files: FileInfo[] = useMemo(() => datasetFiles ?? [], [datasetFiles]);
    const urls = useDatasetUrls(files);
    const urlsRef = useRef(urls);
    urlsRef.current = urls;
    const signature = files.map(datasetEntryKey).join("\u0001");

    const [phase, setPhase] = useState<Phase>("preparing");
    const [message, setMessage] = useState<string | null>(null);
    const [iframeSrc, setIframeSrc] = useState<string | null>(null);
    const [reloaded, setReloaded] = useState(false);
    const frameRef = useRef<HTMLIFrameElement>(null);
    const inFrame = useRef<Map<string, string>>(new Map());
    const sourceRef = useRef<RoboticsSource | null>(null);

    /** Builds the deep link from every file that has a link; returns false when none has. */
    const open = useCallback(
        async (source: RoboticsSource, isCancelled: () => boolean): Promise<boolean> => {
            const api = urlsRef.current;
            const minted = await Promise.all(files.map((file) => api.getUrl(file)));
            if (isCancelled()) return false;
            const opened: string[] = [];
            inFrame.current = new Map();
            files.forEach((file, i) => {
                const url = minted[i];
                if (url) {
                    opened.push(url);
                    inFrame.current.set(datasetEntryKey(file), url);
                }
            });
            if (opened.length === 0) return false;
            setIframeSrc(buildDeepLink(basePath, source, opened, maxBytes));
            return true;
        },
        [files, basePath, maxBytes]
    );

    useEffect(() => {
        let cancelled = false;
        setIframeSrc(null);
        setMessage(null);
        setReloaded(false);
        const check = checkSelection(files.map((file) => file.key));
        if (!check.ok) {
            setMessage(check.message);
            setPhase("failed");
            return;
        }
        if (check.source === "vams-download") {
            const overLimit = wholeFileOverLimitMessage(
                files.map((file) => ({ name: fileNameOf(file.key), size: file.size })),
                maxBytes
            );
            if (overLimit) {
                setMessage(overLimit);
                setPhase("failed");
                return;
            }
        }
        sourceRef.current = check.source;
        setPhase("preparing");
        open(check.source, () => cancelled)
            .then((ok) => {
                if (cancelled) return;
                if (ok) setPhase("loading");
                else {
                    setMessage("None of the selected files could be prepared for viewing.");
                    setPhase("failed");
                }
            })
            .catch(() => {
                if (cancelled) return;
                setMessage("The files could not be prepared for viewing.");
                setPhase("failed");
            });
        return () => {
            cancelled = true;
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [signature, basePath, maxBytes]);

    useEffect(() => {
        const onMessage = (event: MessageEvent) => {
            if (!isRoboticsUrlExpiredMessage(event, frameRef.current?.contentWindow)) return;
            const source = sourceRef.current;
            if (!source) return;
            const api = urlsRef.current;
            const current = inFrame.current;
            void (async () => {
                await Promise.all(
                    files.map((file) => api.reportExpired(file, current.get(datasetEntryKey(file))))
                );
                // A file the hook now holds as unavailable keeps its text; the frame stays as it is.
                if (
                    files.some(
                        (file) =>
                            current.has(datasetEntryKey(file)) &&
                            api.status(file).state === "unavailable"
                    )
                )
                    return;
                if (await open(source, () => false)) {
                    setReloaded(true);
                    setPhase("loading");
                }
            })();
        };
        window.addEventListener("message", onMessage);
        return () => window.removeEventListener("message", onMessage);
    }, [files, open]);

    const unavailable = files.flatMap((file) => {
        const status = urls.status(file);
        return status.state === "unavailable"
            ? [
                  {
                      key: datasetEntryKey(file),
                      text: `${file.filename} could not be opened: ${status.reason}`,
                  },
              ]
            : [];
    });

    return (
        <div className={styles.container}>
            {iframeSrc !== null && reloaded && (
                <div className={styles.banner}>
                    <Alert type="info">{ROBOTICS_RELOAD_NOTICE}</Alert>
                </div>
            )}
            {iframeSrc !== null && unavailable.length > 0 && (
                <div className={styles.banner} data-testid="robotics-viewer-file-errors">
                    <Alert type="warning" header="Some files could not be opened">
                        <ul className={styles.fileErrors}>
                            {unavailable.map((entry) => (
                                <li key={entry.key}>{entry.text}</li>
                            ))}
                        </ul>
                    </Alert>
                </div>
            )}
            <div className={styles.frameArea}>
                {iframeSrc && (
                    <iframe
                        key={iframeSrc}
                        ref={frameRef}
                        title="Robotics Data Viewer (Lichtblick)"
                        src={iframeSrc}
                        className={styles.iframe}
                        allow="fullscreen"
                        data-testid="robotics-viewer-iframe"
                        onLoad={() => setPhase("ready")}
                    />
                )}
                {phase !== "ready" && (
                    <div className={styles.overlay}>
                        {phase === "failed" ? (
                            <div role="alert" data-testid="robotics-viewer-error">
                                <div>{message}</div>
                                {unavailable.length > 0 && (
                                    <ul className={styles.fileErrors}>
                                        {unavailable.map((entry) => (
                                            <li key={entry.key}>{entry.text}</li>
                                        ))}
                                    </ul>
                                )}
                            </div>
                        ) : (
                            <>
                                <Spinner size="large" />
                                <div>
                                    {phase === "preparing"
                                        ? "Preparing files..."
                                        : "Loading the Robotics Data Viewer..."}
                                </div>
                            </>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
};

const SingleRoboticsViewer: React.FC<ViewerPluginProps> = ({
    assetId,
    databaseId,
    assetKey,
    multiFileKeys,
    multiFiles,
    versionId,
    assetVersionId,
    customParameters,
}) => {
    const basePath = roboticsBasePath(customParameters);
    const maxBytes = maxWholeFileBytes(customParameters);

    // The files to open, each under its own asset (falling back to the top-level pair). The asset
    // version applies to the files of the asset it belongs to.
    const files: SelectedFile[] = useMemo(() => {
        const assetVersionFor = (fileAssetId: string, fileDatabaseId: string) =>
            assetVersionId && fileAssetId === assetId && fileDatabaseId === databaseId
                ? assetVersionId
                : undefined;
        if (multiFileKeys && multiFileKeys.length > 0) {
            return multiFileKeys.map((key, i) => {
                const fileAssetId = multiFiles?.[i]?.assetId || assetId;
                const fileDatabaseId = multiFiles?.[i]?.databaseId || databaseId;
                return {
                    key,
                    assetId: fileAssetId,
                    databaseId: fileDatabaseId,
                    versionId: multiFiles?.[i]?.versionId,
                    assetVersionId: assetVersionFor(fileAssetId, fileDatabaseId),
                    size: multiFiles?.[i]?.size,
                };
            });
        }
        if (!assetKey) return [];
        return [
            {
                key: assetKey,
                assetId,
                databaseId,
                versionId,
                assetVersionId: assetVersionFor(assetId, databaseId),
            },
        ];
    }, [assetId, databaseId, assetKey, multiFileKeys, multiFiles, versionId, assetVersionId]);

    // A stable identity for the selection, so a re-render with equal props does not re-presign.
    const selection = JSON.stringify({ files, basePath, maxBytes });

    const [phase, setPhase] = useState<Phase>("preparing");
    const [message, setMessage] = useState<string | null>(null);
    const [fileErrors, setFileErrors] = useState<FileError[]>([]);
    const [iframeSrc, setIframeSrc] = useState<string | null>(null);

    useEffect(() => {
        let cancelled = false;
        const { files: selected } = JSON.parse(selection) as { files: SelectedFile[] };
        setIframeSrc(null);
        setFileErrors([]);
        setMessage(null);

        // Refused before any URL is requested: one format per selection, and the formats that
        // open one file at a time.
        const check = checkSelection(selected.map((file) => file.key));
        if (!check.ok) {
            setMessage(check.message);
            setPhase("failed");
            return;
        }
        // A whole-file selection over the limit, when the file list carries every size, is refused
        // here, before any URL is requested. Without the sizes the framed app refuses it by the
        // responses' Content-Length, and reports that in its Alerts tab.
        if (check.source === "vams-download") {
            const overLimit = wholeFileOverLimitMessage(
                selected.map((file) => ({ name: fileNameOf(file.key), size: file.size })),
                maxBytes
            );
            if (overLimit) {
                setMessage(overLimit);
                setPhase("failed");
                return;
            }
        }
        setPhase("preparing");

        const prepare = async () => {
            const results = await Promise.all(
                selected.map(async (file): Promise<PreparedFile> => {
                    const name = fileNameOf(file.key);
                    try {
                        const params: Record<string, string> = {
                            databaseId: file.databaseId,
                            assetId: file.assetId,
                            key: file.key,
                            downloadType: "assetFile",
                        };
                        if (file.versionId) params.versionId = file.versionId;
                        if (file.assetVersionId) params.assetVersionId = file.assetVersionId;
                        const response: any = await downloadAsset(params);
                        if (
                            Array.isArray(response) &&
                            response[0] === true &&
                            typeof response[1] === "string"
                        ) {
                            return { name, url: response[1] as string };
                        }
                        const [, failureMessage, status] = Array.isArray(response) ? response : [];
                        return { name, error: describeFailure(status, failureMessage) };
                    } catch (err: any) {
                        return { name, error: describeFailure(err?.status, undefined) };
                    }
                })
            );
            if (cancelled) return;

            const urls = results.flatMap((result) => ("url" in result ? [result.url] : []));
            const errors: FileError[] = results.flatMap((result) =>
                "error" in result ? [{ name: result.name, message: result.error }] : []
            );
            setFileErrors(errors);
            if (urls.length === 0) {
                setMessage(
                    selected.length === 1
                        ? errors[0]?.message ?? "The file could not be prepared for viewing."
                        : "None of the selected files could be prepared for viewing."
                );
                setPhase("failed");
                return;
            }
            setIframeSrc(buildDeepLink(basePath, check.source, urls, maxBytes));
            setPhase("loading");
        };

        prepare().catch(() => {
            if (cancelled) return;
            setMessage("The files could not be prepared for viewing.");
            setPhase("failed");
        });

        return () => {
            cancelled = true;
        };
    }, [selection, basePath, maxBytes]);

    const showErrorsBanner = iframeSrc !== null && fileErrors.length > 0;

    return (
        <div className={styles.container}>
            {showErrorsBanner && (
                <div className={styles.banner} data-testid="robotics-viewer-file-errors">
                    <Alert type="warning" header="Some files could not be opened">
                        <ul className={styles.fileErrors}>
                            {fileErrors.map((fileError) => (
                                <li key={fileError.name}>
                                    <strong>{fileError.name}</strong>: {fileError.message}
                                </li>
                            ))}
                        </ul>
                    </Alert>
                </div>
            )}
            <div className={styles.frameArea}>
                {iframeSrc && (
                    <iframe
                        // A new document per selection: changing only the fragment of a framed
                        // page's URL would not reload it.
                        key={iframeSrc}
                        title="Robotics Data Viewer (Lichtblick)"
                        src={iframeSrc}
                        className={styles.iframe}
                        allow="fullscreen"
                        data-testid="robotics-viewer-iframe"
                        onLoad={() => setPhase("ready")}
                    />
                )}
                {phase !== "ready" && (
                    <div className={styles.overlay}>
                        {phase === "failed" ? (
                            <div role="alert" data-testid="robotics-viewer-error">
                                <div>{message}</div>
                                {fileErrors.length > 1 && (
                                    <ul className={styles.fileErrors}>
                                        {fileErrors.map((fileError) => (
                                            <li key={fileError.name}>
                                                <strong>{fileError.name}</strong>:{" "}
                                                {fileError.message}
                                            </li>
                                        ))}
                                    </ul>
                                )}
                            </div>
                        ) : (
                            <>
                                <Spinner size="large" />
                                <div>
                                    {phase === "preparing"
                                        ? "Preparing files..."
                                        : "Loading the Robotics Data Viewer..."}
                                </div>
                            </>
                        )}
                    </div>
                )}
            </div>
        </div>
    );
};

const RoboticsDataViewerComponent: React.FC<ViewerPluginProps> = (props) =>
    props.datasetMode ? <DatasetRoboticsViewer {...props} /> : <SingleRoboticsViewer {...props} />;

export default RoboticsDataViewerComponent;
