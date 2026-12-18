/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { parseQueryJson } from "./dslTypes";
import { emptyForm, formToRequest, parseLiteralText, requestToForm } from "./queryForm";
import { parseColumnType } from "./dslTypes";

const tables = [
    {
        table: "t",
        columns: [
            { name: "ts", type: "bigint" },
            { name: "name", type: "string" },
            { name: "d", type: "double" },
            { name: "day", type: "date" },
        ],
    },
];

describe("parseLiteralText", () => {
    it("keeps every digit of a bigint", () =>
        expect(parseLiteralText("1730000000123456789", parseColumnType("bigint")).literal).toBe(
            1730000000123456789n
        ));
    it("refuses a fraction for an integer", () =>
        expect(parseLiteralText("1.5", parseColumnType("int")).error).toBeTruthy());
    it("reads a double, a date and a decimal", () => {
        expect(parseLiteralText("1.5", parseColumnType("double")).literal).toBe(1.5);
        expect(parseLiteralText("2024-01-02", parseColumnType("date")).literal).toEqual({
            kind: "date",
            value: "2024-01-02",
        });
        expect(parseLiteralText("1.50", parseColumnType("decimal(10,2)")).literal).toEqual({
            kind: "decimal",
            value: "1.50",
        });
        expect(parseLiteralText("x", parseColumnType("date")).error).toBeTruthy();
    });
});

describe("form and request", () => {
    it("round-trips nested groups, not and in", () => {
        const { request } = parseQueryJson(
            JSON.stringify({
                table: "t",
                mode: "rows",
                select: [{ kind: "column", ref: { column: "name" } }],
                where: {
                    kind: "and",
                    args: [
                        { kind: "in", ref: { column: "ts" }, literals: [1, 2] },
                        {
                            kind: "not",
                            arg: {
                                kind: "or",
                                args: [
                                    { kind: "null", ref: { column: "name" } },
                                    {
                                        kind: "text",
                                        ref: { column: "name" },
                                        op: "contains",
                                        literal: "x",
                                    },
                                ],
                            },
                        },
                    ],
                },
                limit: 10,
            })
        );
        const form = requestToForm(request!, tables);
        const back = formToRequest(form, tables);
        expect(back.issues).toEqual([]);
        expect(back.request.where).toEqual(request!.where);
        expect(back.request.limit).toBe(10);
    });
    it("collapses a single-child group and drops an empty one", () => {
        const form = emptyForm("t");
        expect(formToRequest(form, tables).request.where).toBeUndefined();
    });
    it("reports a leaf text that is not a number", () => {
        const form = requestToForm(
            {
                table: "t",
                select: [{ kind: "column", ref: { column: "ts" } }],
                where: { kind: "cmp", ref: { column: "ts" }, op: "eq", literal: 1n },
            },
            tables
        );
        (form.where.children[0] as any).text = "abc";
        expect(formToRequest(form, tables).issues[0].message).toBe("Enter a whole number.");
    });
});
