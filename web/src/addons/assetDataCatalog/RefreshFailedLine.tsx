/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import LiveRegion from "@cloudscape-design/components/live-region";

/** Shown when a later read failed and the page keeps the last answer. */
export default function RefreshFailedLine({ message }: { message: string }): JSX.Element {
    const text = message.replace(/\.+$/, "");
    return (
        <LiveRegion>
            <Box color="text-status-error" data-testid="data-catalog-refresh-failed">
                {`Could not refresh: ${text}. The page shows the last answer.`}
            </Box>
        </LiveRegion>
    );
}
