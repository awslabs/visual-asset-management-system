/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import * as Tabs from "@radix-ui/react-tabs";

export interface Segment {
    id: string;
    label: string;
    content: React.ReactNode;
}

interface SegmentTabsProps {
    segments: Segment[];
    value: string;
    onChange: (id: string) => void;
    /** The tab list's accessible name. */
    ariaLabel: string;
}

/**
 * The segment control of a transfers page (Uploads, Downloads, Archive): underlined tabs, arrow-key
 * navigation and the tab/panel semantics come from Radix. Colours follow the VAMS theme tokens.
 */
const SegmentTabs: React.FC<SegmentTabsProps> = ({ segments, value, onChange, ariaLabel }) => (
    <Tabs.Root value={value} onValueChange={onChange}>
        <Tabs.List
            aria-label={ariaLabel}
            className="orch-outline flex gap-1 border-b border-border-default"
        >
            {segments.map((segment) => (
                <Tabs.Trigger
                    key={segment.id}
                    value={segment.id}
                    className="-mb-px px-4 py-2 text-sm font-bold text-text-secondary border-b-2 border-transparent hover:text-text-primary focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded-t-md data-[state=active]:border-blue-600 data-[state=active]:text-text-primary dark:data-[state=active]:border-blue-400 orch-outline"
                >
                    {segment.label}
                </Tabs.Trigger>
            ))}
        </Tabs.List>
        {segments.map((segment) => (
            <Tabs.Content key={segment.id} value={segment.id} className="pt-4 focus:outline-none">
                {segment.content}
            </Tabs.Content>
        ))}
    </Tabs.Root>
);

export default SegmentTabs;
