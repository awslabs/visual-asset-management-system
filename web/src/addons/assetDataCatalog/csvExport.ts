/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * CSV export of one results page (RFC 4180): every field is quoted with `"` doubled, rows end in
 * CRLF, and the text starts with a UTF-8 byte-order mark. A cell that starts with a formula character gains a leading `'`.
 * No cell passes through a number conversion, so an integer above 2^53 and a nanosecond timestamp
 * keep every digit.
 */

const NUMERIC_TYPES = [
    "tinyint",
    "smallint",
    "int",
    "integer",
    "bigint",
    "float",
    "real",
    "double",
    "decimal",
];
const FORMULA_START = /^[=+\-@\t\r\n]/;
// A spreadsheet importer may drop white space, control characters and invisible format characters before it reads
// the first visible one, so the value is tested after them too: any Unicode white space (including no-break and
// ideographic spaces and the byte-order mark), the C0 and C1 controls, the soft hyphen, zero-width characters,
// the left-to-right and right-to-left marks, the Arabic letter mark, the bidirectional embedding and isolate controls,
// the word joiner, the combining grapheme joiner, the Hangul fillers and the blank Braille pattern.
// U+034F is a combining character, so it sits outside the character class.
const LEADING_IGNORABLE =
    /^(?:[\s\u0000-\u001f\u007f-\u009f\u00ad\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\u2800\u3164\uffa0\ufeff]|\u034f)+/;
const startsLikeFormula = (text: string): boolean =>
    FORMULA_START.test(text) || FORMULA_START.test(text.replace(LEADING_IGNORABLE, ""));
const PLAIN_NUMBER = /^-?\d+(\.\d+)?([eE][+-]?\d+)?$/;

const isNumericColumn = (columnType?: string): boolean => {
    if (!columnType) return false;
    const base = columnType.trim().toLowerCase().split("(")[0].trim();
    return NUMERIC_TYPES.includes(base);
};

/** A cell value as text: null and undefined are empty, an object or array is its JSON. */
export function formatCellText(value: unknown): string {
    if (value === null || value === undefined) return "";
    if (typeof value === "string") return value;
    if (typeof value === "object") return JSON.stringify(value);
    return String(value);
}

/**
 * Stops a spreadsheet from reading the cell as a formula by prefixing `'`. A plain number in a
 * numeric column is left as it is, so a negative value stays a number.
 */
export function neutralizeCell(text: string, columnType?: string): string {
    if (!startsLikeFormula(text)) return text;
    if (isNumericColumn(columnType) && PLAIN_NUMBER.test(text)) return text;
    return `'${text}`;
}

/** A UTF-8 byte-order mark, so Excel reads non-ASCII text as UTF-8. */
export const CSV_BOM = "\uFEFF";

const quote = (text: string): string => `"${text.replace(/"/g, '""')}"`;

export function toCsv(columns: { name: string; type: string }[], rows: unknown[][]): string {
    const lines = [columns.map((column) => quote(neutralizeCell(column.name))).join(",")];
    for (const row of rows) {
        lines.push(
            columns
                .map((column, index) =>
                    quote(neutralizeCell(formatCellText(row[index]), column.type))
                )
                .join(",")
        );
    }
    return CSV_BOM + lines.map((line) => `${line}\r\n`).join("");
}
