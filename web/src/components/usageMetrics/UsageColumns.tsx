/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import Box from "@cloudscape-design/components/box";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import SpaceBetween from "@cloudscape-design/components/space-between";
import ActorLine from "./ActorLine";
import CompactCount from "./CompactCount";
import { SpokenValue } from "./ScreenReaderText";
import { EM_DASH } from "./usageMetricsView";
import { USAGE_TEXT } from "../../common/constants/usageMetricsLabels";

/** One figure of a usage popover. `value` is the full text; a numeric `count` is shown in short form with the full number on hover. */
export interface UsageRow {
    label: string;
    value: string;
    /** The actor of the last event, only when the API returned it for this caller. */
    by?: string | null;
    /** The count behind `value`, when the row is a count (shown as `5.5k`, full number on hover and focus). */
    count?: number | null;
    /** Files delivered, beside a download count. */
    fileCount?: number | null;
}

export interface UsageGroup {
    id: string;
    heading: string;
    rows: UsageRow[];
}

/** The narrowest a column may get before the groups stack, in px. */
export const USAGE_COLUMN_MIN_WIDTH = 150;

const RowValue: React.FC<{ row: UsageRow }> = ({ row }) => {
    if (typeof row.count === "number") {
        return (
            <>
                <CompactCount value={row.count} />
                {typeof row.fileCount === "number" && (
                    <>
                        {" ("}
                        <CompactCount value={row.fileCount} />
                        {" files)"}
                    </>
                )}
            </>
        );
    }
    if (row.value === EM_DASH) {
        return <SpokenValue visible={row.value} spoken={USAGE_TEXT.noneRecorded} />;
    }
    return <>{row.value}</>;
};

/**
 * The figures of a usage popover in columns, one per group, each under its heading. The columns
 * stack when the popover is narrower than the groups need (a phone-width screen), so no figure is
 * cut or needs sideways scrolling.
 */
export const UsageColumns: React.FC<{ groups: UsageGroup[] }> = ({ groups }) => (
    <div data-testid="usage-columns">
        <ColumnLayout
            columns={groups.length}
            minColumnWidth={USAGE_COLUMN_MIN_WIDTH}
            variant="text-grid"
        >
            {groups.map((group) => (
                <div key={group.id} data-testid={`usage-group-${group.id}`}>
                    <SpaceBetween size="xs">
                        <Box variant="h4" tagOverride="h3">
                            <span data-testid="usage-group-heading">{group.heading}</span>
                        </Box>
                        <KeyValuePairs
                            columns={1}
                            items={group.rows.map((row) => ({
                                label: row.label,
                                value: (
                                    <span data-testid="asset-usage-field">
                                        <RowValue row={row} />
                                        {row.by && <ActorLine actor={row.by} />}
                                    </span>
                                ),
                            }))}
                        />
                    </SpaceBetween>
                </div>
            ))}
        </ColumnLayout>
    </div>
);

export default UsageColumns;
