/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import { lastActor } from "../../common/constants/usageMetricsLabels";

// One line, cut with an ellipsis when the column is narrower than the name; the full text stays in
// the DOM (read by a screen reader) and in the title (shown on hover).
const ONE_LINE: React.CSSProperties = {
    display: "block",
    overflow: "hidden",
    textOverflow: "ellipsis",
    whiteSpace: "nowrap",
};

/**
 * "by <user>" under a usage date, on its own line at every width, so a label/value pair has the same
 * shape whether or not the API returned the actor and a long email cannot make one row taller.
 */
export const ActorLine: React.FC<{ actor: string }> = ({ actor }) => {
    const text = lastActor(actor);
    return (
        <Box variant="small" color="text-body-secondary" display="block">
            <span style={ONE_LINE} title={text} data-testid="usage-actor">
                {text}
            </span>
        </Box>
    );
};

/**
 * The file a usage popover belongs to, as a secondary line that wraps anywhere, so a long name with
 * no spaces stays inside the popover.
 */
export const UsageFileName: React.FC<{ name: string }> = ({ name }) => (
    <Box color="text-body-secondary" fontSize="body-s" data-testid="file-usage-name">
        <span style={{ overflowWrap: "anywhere" }}>{name}</span>
    </Box>
);

export default ActorLine;
