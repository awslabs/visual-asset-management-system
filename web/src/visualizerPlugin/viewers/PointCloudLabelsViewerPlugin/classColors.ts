/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 *
 * The label hash follows viewer/classColors.ts of
 * aws-samples/sample-point-cloud-object-detection-on-aws (MIT-0).
 */

/** Distinguishable on both the light and the dark scene background. */
const PALETTE = [
    "#2f7fe0",
    "#e5484d",
    "#18a572",
    "#d99a00",
    "#8e63e6",
    "#e0449b",
    "#0ea5c6",
    "#ea6a10",
    "#6fa81c",
    "#c43fd6",
    "#14a39a",
    "#b8a000",
];

function hashLabel(label: string): number {
    let hash = 0;
    for (let i = 0; i < label.length; i++) {
        hash = (hash * 31 + label.charCodeAt(i)) | 0;
    }
    return Math.abs(hash);
}

/** The same label always gets the same colour. */
export function classColorHex(label: string): string {
    return PALETTE[hashLabel(label) % PALETTE.length];
}
