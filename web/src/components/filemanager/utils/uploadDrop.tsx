/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { createContext, useCallback, useContext, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { countRootFiles, rootsFromDataTransferItems } from "../../form/uploadPaths";
import { addFilesPath, dragHasFiles, putDrop } from "../../../pages/AssetUpload/pendingDrop";
import type { FileTree } from "../types/FileManagerTypes";

/**
 * Drop files from the computer on the asset's File Manager to start an upload (#1528, owner UAT). A folder
 * row takes the files into that folder; a file row into the folder that holds it; the empty area into the
 * asset root. The drop only reads the files and opens the Add Files form already filled in, with the folder
 * preset: nothing is uploaded until the user confirms there. Offered only when the API allows uploads to
 * the asset (the caller passes that decision) and the File Manager is not read-only.
 */

export interface UploadDropValue {
    enabled: boolean;
    /** The folder the drag is over ("/" for the root), or null. */
    target: string | null;
    reading: boolean;
    error: string;
    rowHandlers: (folder: string) => React.HTMLAttributes<HTMLElement>;
    /** Open the Add Files form for a folder, with no files yet (the context menu's action). */
    openFor: (folder: string) => void;
}

const DISABLED: UploadDropValue = {
    enabled: false,
    target: null,
    reading: false,
    error: "",
    rowHandlers: () => ({}),
    openFor: () => undefined,
};

export const UploadDropContext = createContext<UploadDropValue>(DISABLED);

export function useUploadDrop(): UploadDropValue {
    return useContext(UploadDropContext);
}

/** The folder a dropped file lands in: a folder row's own path, a file row's parent. */
export function dropFolderOf(item: Pick<FileTree, "relativePath">, isFolder: boolean): string {
    const path = item.relativePath || "/";
    if (isFolder) return path.endsWith("/") ? path : `${path}/`;
    const cut = path.lastIndexOf("/");
    return cut <= 0 ? "/" : path.slice(0, cut + 1);
}

export function useUploadDropValue(
    databaseId: string,
    assetId: string,
    enabled: boolean
): UploadDropValue {
    const navigate = useNavigate();
    const [target, setTarget] = useState<string | null>(null);
    const [reading, setReading] = useState(false);
    const [error, setError] = useState("");
    const depth = useRef(0);

    const open = useCallback(
        (folder: string, droppedToken?: string) => {
            navigate(addFilesPath(databaseId, assetId, folder), {
                state: { isNewFiles: true, ...(droppedToken ? { droppedToken } : {}) },
            });
        },
        [navigate, databaseId, assetId]
    );

    const rowHandlers = useCallback(
        (folder: string): React.HTMLAttributes<HTMLElement> => ({
            onDragEnter: (event) => {
                if (!dragHasFiles(event.dataTransfer?.types)) return;
                event.preventDefault();
                event.stopPropagation();
                depth.current += 1;
                setTarget(folder);
            },
            onDragOver: (event) => {
                if (!dragHasFiles(event.dataTransfer?.types)) return;
                event.preventDefault();
                event.stopPropagation();
                event.dataTransfer.dropEffect = "copy";
                setTarget(folder);
            },
            onDragLeave: (event) => {
                if (!dragHasFiles(event.dataTransfer?.types)) return;
                event.stopPropagation();
                depth.current = Math.max(0, depth.current - 1);
                if (depth.current === 0) setTarget(null);
            },
            onDrop: (event) => {
                if (!dragHasFiles(event.dataTransfer?.types)) return;
                event.preventDefault();
                event.stopPropagation();
                depth.current = 0;
                setTarget(null);
                // The entries can be read only while the drop event runs: start reading now.
                const reading = rootsFromDataTransferItems(event.dataTransfer.items);
                setReading(true);
                setError("");
                void reading
                    .then((roots) => {
                        if (countRootFiles(roots) === 0) {
                            setError("No files found in the dropped items.");
                            return;
                        }
                        open(folder, putDrop(roots));
                    })
                    .catch(() => setError("The dropped items could not be read. Try Upload Files."))
                    .finally(() => setReading(false));
            },
        }),
        [open]
    );

    if (!enabled) return DISABLED;
    return { enabled, target, reading, error, rowHandlers, openFor: (folder) => open(folder) };
}
