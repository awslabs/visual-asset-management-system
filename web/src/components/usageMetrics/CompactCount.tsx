/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import * as Tooltip from "@radix-ui/react-tooltip";
import { formatCompactNumber, formatFullNumber } from "../../common/utils/compactNumber";
import { VisuallyHidden } from "./ScreenReaderText";

/** Above a Cloudscape popover and the app navigation, below a toast; the layer of the app's other tooltips. */
const TOOLTIP_Z_INDEX = 3500;

/**
 * A usage count in its short form (`5.5k`). A count of 1,000 or more shows the full number with digit
 * grouping on hover, on keyboard focus and on a tap or click (a touch screen has no hover), and a screen reader reads the full number instead of the
 * short one. A count under 1,000 is plain text: it has nothing to expand. Use it wherever the app
 * shows a download, upload, favorite or workflow count (the File Manager usage popovers, the
 * databases list, the asset list and the Search columns).
 */
export const CompactCount: React.FC<{ value: number; testId?: string }> = ({ value, testId }) => {
    const [open, setOpen] = React.useState(false);
    const short = formatCompactNumber(value);
    const full = formatFullNumber(value);
    if (Math.abs(value) < 1000) return <span data-testid={testId}>{full}</span>;
    return (
        <Tooltip.Provider delayDuration={0}>
            <Tooltip.Root open={open} onOpenChange={setOpen}>
                <Tooltip.Trigger asChild>
                    <span
                        tabIndex={0}
                        onClick={() => setOpen(true)}
                        data-testid={testId ?? "compact-count"}
                        data-full-value={full}
                        className="cursor-help underline decoration-dotted underline-offset-2"
                    >
                        <span aria-hidden="true">{short}</span>
                        <VisuallyHidden>{full}</VisuallyHidden>
                    </span>
                </Tooltip.Trigger>
                <Tooltip.Portal>
                    <Tooltip.Content
                        side="top"
                        sideOffset={6}
                        collisionPadding={8}
                        style={{ zIndex: TOOLTIP_Z_INDEX }}
                        className="rounded bg-gray-900 dark:bg-gray-700 px-3 py-2 text-xs text-white shadow-lg"
                        data-testid="compact-count-full"
                    >
                        {full}
                        <Tooltip.Arrow className="fill-gray-900 dark:fill-gray-700" />
                    </Tooltip.Content>
                </Tooltip.Portal>
            </Tooltip.Root>
        </Tooltip.Provider>
    );
};

export default CompactCount;
