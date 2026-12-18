/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import fs from "fs";
import path from "path";
import { CSV_BOM, formatCellText, neutralizeCell, toCsv } from "./csvExport";

const body = (...args: Parameters<typeof toCsv>) => toCsv(...args).replace(CSV_BOM, "");

const cols = [{ name: "c", type: "string" }];

describe("toCsv", () => {
    it.each(["=", "+", "-", "@", "\t", "\r"])("prefixes a cell starting with %j", (ch) =>
        expect(body(cols, [[`${ch}1+1`]])).toBe(`"c"\r\n"'${ch}1+1"\r\n`)
    );
    it("doubles embedded quotes", () => expect(body(cols, [['a"b']])).toBe('"c"\r\n"a""b"\r\n'));
    it("quotes commas and line breaks", () =>
        expect(body(cols, [["a,b"], ["x\ny"]])).toBe('"c"\r\n"a,b"\r\n"x\ny"\r\n'));
    it("writes null as an empty field", () => expect(body(cols, [[null]])).toBe('"c"\r\n""\r\n'));
    it("starts with a UTF-8 byte-order mark", () => {
        expect(toCsv(cols, []).charCodeAt(0)).toBe(0xfeff);
        expect(toCsv(cols, [])).toBe(`${CSV_BOM}"c"\r\n`);
    });
    it("keeps every digit of an integer above 2^53 and of a nanosecond timestamp", () =>
        expect(
            body(
                [
                    { name: "ts", type: "bigint" },
                    { name: "t", type: "timestamp" },
                ],
                [["1730000000123456789", "2024-10-27T03:33:20.123Z"]]
            )
        ).toBe('"ts","t"\r\n"1730000000123456789","2024-10-27T03:33:20.123Z"\r\n'));
    it("does not prefix a plain number in a numeric column", () =>
        expect(body([{ name: "v", type: "double" }], [[-1.5]])).toBe('"v"\r\n"-1.5"\r\n'));
    it("does not prefix a negative bigint returned as a string", () =>
        expect(body([{ name: "n", type: "bigint" }], [["-5"]])).toBe('"n"\r\n"-5"\r\n'));
    it("does not prefix a plain number in a decimal column", () =>
        expect(body([{ name: "n", type: "decimal(10,2)" }], [["-5.25"]])).toBe(
            '"n"\r\n"-5.25"\r\n'
        ));
    it("prefixes a formula-like value in a numeric column", () =>
        expect(body([{ name: "n", type: "bigint" }], [["-1+1"]])).toBe(`"n"\r\n"'-1+1"\r\n`));
    it("prefixes a number-shaped value in a varchar column", () =>
        expect(body([{ name: "s", type: "varchar(10)" }], [["-5"]])).toBe(`"s"\r\n"'-5"\r\n`));
    it("neutralises a header too", () =>
        expect(body([{ name: "=cmd", type: "string" }], [])).toBe(`"'=cmd"\r\n`));
    it("never converts a cell through a number conversion", () =>
        expect(fs.readFileSync(path.join(__dirname, "csvExport.ts"), "utf8")).not.toMatch(
            /\b(Number|parseInt|parseFloat)\s*\(/
        ));
});

describe("formatCellText", () => {
    it("formats each value kind", () => {
        expect(formatCellText(null)).toBe("");
        expect(formatCellText(undefined)).toBe("");
        expect(formatCellText("s")).toBe("s");
        expect(formatCellText(true)).toBe("true");
        expect(formatCellText(12)).toBe("12");
        expect(formatCellText({ a: 1 })).toBe('{"a":1}');
        expect(formatCellText([1, 2])).toBe("[1,2]");
    });
});

describe("neutralizeCell", () => {
    it("leaves plain text alone", () => expect(neutralizeCell("abc")).toBe("abc"));

    it.each(["=1+1", "+1", "-1+2", "@SUM(A1)", "\tx", "\rx", "\n=1+1"])(
        "prefixes a value that starts like a formula: %j",
        (text) => expect(neutralizeCell(text)).toBe(`'${text}`)
    );

    it.each(["  =1+1", " +1", "\u00a0@SUM(A1)", "   -1+2"])(
        "prefixes a formula that follows leading spaces: %j",
        (text) => expect(neutralizeCell(text)).toBe(`'${text}`)
    );

    it("leaves text with a space inside alone", () => expect(neutralizeCell("a =1")).toBe("a =1"));
    it("keeps a plain negative number in a numeric column", () =>
        expect(neutralizeCell("-5", "bigint")).toBe("-5"));
});
