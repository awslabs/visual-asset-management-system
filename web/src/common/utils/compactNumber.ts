/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Compact display of large counts (#3103): 999 stays 999, 1,000 is `1k`, 5,500 is `5.5k`, then `M`
 * (million), `B` (billion) and `T` (trillion). One decimal place, dropped when it is `.0`. A value
 * that rounds up to the next unit moves there (999,950 is `1M`, not `1000k`). Above 999.9T the
 * figure stays in trillions with digit grouping (`1,234T`). The full number is always available
 * through `formatFullNumber`, which the views show on hover and focus and read to a screen reader.
 *
 * JavaScript numbers are exact integers up to 2^53 - 1 (about 9 quadrillion, 9,007T), far above any
 * download count the table can hold in practice; no value is parsed from text here.
 */

const UNITS = ["", "k", "M", "B", "T"];

/** The whole number with grouping separators, for the hover text and the accessible label. */
export function formatFullNumber(value: number): string {
    return Number.isFinite(value) ? value.toLocaleString() : String(value);
}

function groupedInteger(value: number): string {
    return Math.trunc(value).toLocaleString();
}

/** `5.5k`, `5k`, `999`, `1.2M`, ... for a count; a value that is not a finite number is returned as text. */
export function formatCompactNumber(value: number): string {
    if (!Number.isFinite(value)) return String(value);
    const sign = value < 0 ? "-" : "";
    const magnitude = Math.abs(value);
    if (magnitude < 1000) return `${sign}${groupedInteger(magnitude)}`;
    let tier = 1;
    // Tenths of the unit, rounded half up; an integer divisor keeps the half exact (999,950 / 100).
    let tenths = Math.round(magnitude / (Math.pow(1000, tier) / 10));
    while (tenths >= 10000 && tier < UNITS.length - 1) {
        tier += 1;
        tenths = Math.round(magnitude / (Math.pow(1000, tier) / 10));
    }
    const whole = Math.floor(tenths / 10);
    const decimal = tenths % 10;
    const wholeText = groupedInteger(whole);
    return `${sign}${wholeText}${decimal === 0 ? "" : `.${decimal}`}${UNITS[tier]}`;
}
