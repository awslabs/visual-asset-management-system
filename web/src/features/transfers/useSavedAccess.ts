/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";
import { HANDLE_COPY } from "../../transfers/copy";
import { reopenFiles, type HandleRecord } from "../../transfers/handleStore";
import { getHandleStore, getTransferEngine } from "../../transfers";
import type { TransferItem } from "../../transfers/types";

export interface SavedAccess {
    /** The browser kept the folder or files this transfer started from (Chromium, #2932). */
    available: boolean;
    /** Why the last attempt did not continue: denied, or the saved files can no longer be opened. */
    note: string;
    /** Reopen the saved files. Run it from the click: the permission prompt needs the user's gesture. */
    continueWithSavedAccess: () => Promise<void>;
}

/**
 * The "Allow access and continue" path of a transfer that needs its files after a reload. The browser's
 * own permission decides whether the files can be read again; nothing here grants access to anything.
 */
export function useSavedAccess(item: TransferItem): SavedAccess {
    const [saved, setSaved] = useState<HandleRecord | undefined>();
    const [note, setNote] = useState("");

    useEffect(() => {
        if (item.state !== "needsFiles") {
            setSaved(undefined);
            return;
        }
        let live = true;
        void getHandleStore()
            .get(item.id)
            .then((record) => live && setSaved(record));
        return () => {
            live = false;
        };
    }, [item.id, item.state]);

    const continueWithSavedAccess = async () => {
        if (!saved) return;
        // requestPermission runs inside reopenFiles, from this click.
        const result = await reopenFiles(saved);
        if (result.kind === "ready") {
            setNote("");
            getTransferEngine().reselect(item.id, result.sources);
        } else if (result.kind === "denied") {
            setNote(HANDLE_COPY.denied);
        } else {
            // Nothing can be reopened any more: forget the handles and fall back to choosing the files.
            setSaved(undefined);
            setNote(HANDLE_COPY.stale);
            void getHandleStore().remove(item.id);
        }
    };

    return { available: !!saved && item.state === "needsFiles", note, continueWithSavedAccess };
}
