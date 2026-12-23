/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useState } from "react";
import { Alert } from "@cloudscape-design/components";
import Synonyms from "../../synonyms";
import { uploadSessionsEnabled, useTransferSnapshot } from "../../transfers";
import {
    fetchUploadIncomplete,
    uploadIncompleteText,
    type UploadIncomplete,
} from "../../transfers/uploadIncomplete";

interface Props {
    databaseId: string;
    assetId: string;
}

/** Shows "Upload incomplete" when the newest upload session of the signed-in user for this asset did not finish. */
function UploadIncompleteAlertInner({ databaseId, assetId }: Props) {
    const snapshot = useTransferSnapshot();
    // Re-read the API when a queue item of this asset changes state (cancel, expiry, completion).
    const queueKey = snapshot.items
        .filter((item) => item.databaseId === databaseId && item.assetId === assetId)
        .map((item) => `${item.id}:${item.state}`)
        .join("|");
    const [incomplete, setIncomplete] = useState<UploadIncomplete | null>(null);

    useEffect(() => {
        let cancelled = false;
        fetchUploadIncomplete(databaseId, assetId).then((result) => {
            if (!cancelled) setIncomplete(result);
        });
        return () => {
            cancelled = true;
        };
    }, [databaseId, assetId, queueKey]);

    if (!incomplete) return null;
    return (
        <Alert
            type="warning"
            statusIconAriaLabel="Warning"
            header="Upload incomplete"
            data-testid="upload-incomplete-alert"
        >
            {uploadIncompleteText(incomplete, Synonyms.asset)}
        </Alert>
    );
}

export default function UploadIncompleteAlert(props: Props) {
    // Without upload sessions there is no session state to read.
    if (!uploadSessionsEnabled()) return null;
    return <UploadIncompleteAlertInner {...props} />;
}
