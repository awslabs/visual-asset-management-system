/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";

const HIDDEN: React.CSSProperties = {
    position: "absolute",
    width: "1px",
    height: "1px",
    margin: "-1px",
    padding: 0,
    overflow: "hidden",
    clip: "rect(0, 0, 0, 0)",
    whiteSpace: "nowrap",
    border: 0,
};

/** Text for assistive technology only. A plain span with `aria-label` is not announced reliably. */
export const VisuallyHidden: React.FC<{ children: React.ReactNode }> = ({ children }) => (
    <span style={HIDDEN}>{children}</span>
);

/**
 * A short visible value (a dash, a number) with the words a screen reader says in its place, as
 * real text rather than an `aria-label` on a generic element.
 */
export const SpokenValue: React.FC<{
    visible: React.ReactNode;
    spoken: string;
    testId?: string;
}> = ({ visible, spoken, testId }) => (
    <span data-testid={testId}>
        <span aria-hidden="true">{visible}</span>
        <VisuallyHidden>{spoken}</VisuallyHidden>
    </span>
);
