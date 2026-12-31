/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

/** The header over the rows of one target, shown only when the target has more than one row. */
const GroupHeader: React.FC<{ title: string; count: string }> = ({ title, count }) => (
    <div
        data-testid="transfer-group-header"
        className="flex items-center justify-between gap-2 border-b border-border-default bg-surface-secondary px-4 py-1.5 orch-outline"
    >
        <p className="min-w-0 truncate text-xs font-semibold text-text-primary" title={title}>
            {title}
        </p>
        <p className="shrink-0 whitespace-nowrap text-xs text-text-secondary">{count}</p>
    </div>
);

export default GroupHeader;
