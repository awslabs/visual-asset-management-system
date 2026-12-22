/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useSyncExternalStore } from "react";
import Alert from "@cloudscape-design/components/alert";
import { STORAGE_BLOCKED_COPY } from "./copy";
import { isTransferStorageBlocked, subscribeTransferStorage } from "./db";

/** True when another VAMS tab blocks this tab's transfer storage (see db.ts). */
export function useTransferStorageBlocked(): boolean {
    return useSyncExternalStore(
        subscribeTransferStorage,
        isTransferStorageBlocked,
        isTransferStorageBlocked
    );
}

/**
 * Says why uploads in this tab cannot be resumed after a reload: an older VAMS tab holds the browser
 * storage back. Uploads still run. Renders nothing otherwise.
 */
export function StorageBlockedNotice() {
    if (!useTransferStorageBlocked()) return null;
    return (
        <div role="status" data-testid="transfer-storage-blocked">
            <Alert type="warning" header={STORAGE_BLOCKED_COPY.header}>
                {STORAGE_BLOCKED_COPY.body}
            </Alert>
        </div>
    );
}
