/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState } from "react";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import { tableSelectionLabels } from "../../common/helpers/labels";
import { DynamicViewer } from "../../visualizerPlugin/components/DynamicViewer";
import { PluginRegistry } from "../../visualizerPlugin/core/PluginRegistry";
import { extensionToken, NO_EXTENSION } from "../../visualizerPlugin/core/extensionMatching";
import { useViewerRegistryReady } from "../../visualizerPlugin/core/useViewerRegistryReady";
import {
    admitsDatasetSelection,
    datasetRefusalMessage,
} from "../../visualizerPlugin/core/viewerSelection";
import type { DatasetContext, FileInfo } from "../../visualizerPlugin/core/types";
import {
    resolveDataCatalogQueryFiles,
    type DataCatalogApiFailure,
    type DataCatalogResolvedFile,
} from "./api/assetDataCatalogAPIService";
import { deriveTimeRange, lookupFileStartNs, toDatasetFiles } from "./datasetSelection";
import type { DataCatalogQueryRequest } from "./dslTypes";

export const OPEN_FILES_NO_VIEWER_MESSAGE = "No viewer opens these files together.";
const PAGE_SIZE = 200;
const MAX_FILES = 1500;
const MAX_START_LOOKUP_FILES = 100;

const identity = (file: FileInfo): string =>
    `${file.databaseId}|${file.assetId}|${file.key}|${file.versionId ?? ""}`;

interface Props {
    queryId: string;
    request: DataCatalogQueryRequest;
    scope: { databaseId: string; assetId?: string };
    onDismiss: () => void;
}

/** The files a `files` query resolved to, to choose from and open together in a dataset viewer. */
export default function OpenFilesPanel({ queryId, request, scope, onDismiss }: Props): JSX.Element {
    const registryReady = useViewerRegistryReady();
    const [files, setFiles] = useState<FileInfo[]>([]);
    const [loading, setLoading] = useState(true);
    const [failure, setFailure] = useState<string | undefined>();
    const [selected, setSelected] = useState<FileInfo[]>([]);
    const [opened, setOpened] = useState<
        { files: FileInfo[]; context: DatasetContext } | undefined
    >();
    const [opening, setOpening] = useState(false);
    const [capped, setCapped] = useState(false);
    const [viewerMode, setViewerMode] = useState("collapse");
    const controller = useRef<AbortController | null>(null);

    useEffect(() => {
        const own = new AbortController();
        controller.current = own;
        void (async () => {
            const all: DataCatalogResolvedFile[] = [];
            let token: string | undefined;
            do {
                const [ok, result] = await resolveDataCatalogQueryFiles(
                    queryId,
                    { startingToken: token, pageSize: PAGE_SIZE },
                    { signal: own.signal }
                );
                if (own.signal.aborted) return;
                if (!ok) {
                    setFailure((result as DataCatalogApiFailure).message);
                    setLoading(false);
                    return;
                }
                all.push(...result.files);
                token = result.NextToken ?? undefined;
            } while (token && all.length < MAX_FILES);
            setCapped(all.length > MAX_FILES || Boolean(token));
            const dataset = toDatasetFiles(all.slice(0, MAX_FILES));
            setFiles(dataset);
            setSelected(dataset);
            setLoading(false);
        })();
        return () => own.abort();
    }, [queryId]);

    const extensions = useMemo(
        () =>
            Array.from(
                new Set(selected.map((file) => extensionToken(file.filename) ?? NO_EXTENSION))
            ),
        [selected]
    );
    const openReason: string | undefined = useMemo(() => {
        if (!registryReady || selected.length === 0) return "Select at least one file.";
        const configs = PluginRegistry.getInstance()
            .getAllPluginMetadata()
            .map((metadata) => metadata.config);
        if (configs.some((config) => admitsDatasetSelection(config, extensions, selected.length))) {
            return undefined;
        }
        return (
            datasetRefusalMessage(configs, extensions, selected.length) ??
            OPEN_FILES_NO_VIEWER_MESSAGE
        );
    }, [registryReady, selected, extensions]);

    const open = async () => {
        setOpening(true);
        const timeRange = deriveTimeRange(request);
        let fileStartNs: Record<string, string> | undefined;
        if (timeRange && selected.length <= MAX_START_LOOKUP_FILES) {
            fileStartNs = await lookupFileStartNs(scope, selected);
        }
        const context: DatasetContext = { sourceId: queryId };
        if (timeRange) context.timeRange = timeRange;
        if (fileStartNs && Object.keys(fileStartNs).length > 0) context.fileStartNs = fileStartNs;
        setOpened({ files: selected, context });
        setOpening(false);
    };

    if (opened) {
        return (
            <Modal
                visible
                size="max"
                onDismiss={onDismiss}
                header={`Query files - ${opened.files.length} ${
                    opened.files.length === 1 ? "file" : "files"
                }`}
                footer={
                    <Box float="right">
                        <Button variant="primary" onClick={onDismiss}>
                            Close
                        </Button>
                    </Box>
                }
            >
                <DynamicViewer
                    files={opened.files}
                    assetId={opened.files[0].assetId ?? scope.assetId ?? ""}
                    databaseId={opened.files[0].databaseId ?? scope.databaseId}
                    viewerMode={viewerMode}
                    onViewerModeChange={(mode) =>
                        setViewerMode(mode === "fullscreen" ? "wide" : mode)
                    }
                    showViewerSelector
                    hideFullscreenControls
                    mode="dataset"
                    datasetContext={opened.context}
                />
            </Modal>
        );
    }

    return (
        <Modal
            visible
            size="large"
            onDismiss={onDismiss}
            header="Open files"
            footer={
                <Box float="right">
                    <SpaceBetween size="xs" direction="horizontal">
                        <Button variant="link" onClick={onDismiss}>
                            Cancel
                        </Button>
                        <Button
                            variant="primary"
                            onClick={() => void open()}
                            loading={opening}
                            disabled={loading || openReason !== undefined}
                            disabledReason={loading ? undefined : openReason}
                        >
                            Open
                        </Button>
                    </SpaceBetween>
                </Box>
            }
        >
            <SpaceBetween size="s">
                {loading && <StatusIndicator type="loading">Loading the files</StatusIndicator>}
                {failure && <Box color="text-status-error">{failure}</Box>}
                {capped && (
                    <StatusIndicator type="warning">
                        {`The query matched more files than can be opened together. The first ${MAX_FILES.toLocaleString(
                            "en-US"
                        )} are listed.`}
                    </StatusIndicator>
                )}
                {!loading && !failure && (
                    <Table
                        variant="embedded"
                        wrapLines
                        selectionType="multi"
                        items={files}
                        trackBy={identity}
                        selectedItems={selected}
                        onSelectionChange={({ detail }) => setSelected(detail.selectedItems)}
                        ariaLabels={tableSelectionLabels(
                            (file: FileInfo) => file.filename,
                            "Files to open"
                        )}
                        columnDefinitions={[
                            {
                                id: "name",
                                header: "File",
                                cell: (file: FileInfo) => (
                                    <span style={{ wordBreak: "break-all" }}>{file.filename}</span>
                                ),
                            },
                            {
                                id: "path",
                                header: "Path",
                                cell: (file: FileInfo) => (
                                    <span style={{ wordBreak: "break-all" }}>{file.key}</span>
                                ),
                            },
                            {
                                id: "asset",
                                header: "Asset",
                                cell: (file: FileInfo) => (
                                    <span style={{ wordBreak: "break-all" }}>{file.assetId}</span>
                                ),
                            },
                        ]}
                        empty={<Box textAlign="center">The query matched no files.</Box>}
                    />
                )}
            </SpaceBetween>
        </Modal>
    );
}
