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

describe("time range", () => {
    const timed = [
        {
            table: "t",
            columns: [
                { name: "ts", type: "timestamp" },
                { name: "other", type: "timestamp" },
                { name: "day", type: "date" },
                { name: "name", type: "string" },
            ],
        },
    ];
    const NOW = Date.parse("2026-12-22T12:00:00.000Z");
    const withRange = (timeRange: any, timeColumn = "") => ({
        ...emptyForm("t"),
        timeRange,
        timeColumn,
    });

    it("adds no predicate for all time", () => {
        expect(formToRequest(emptyForm("t"), timed, NOW).request.where).toBeUndefined();
    });

    it("turns the last 24 hours into one timeRange on the first time column, counted from now", () => {
        const form = withRange({ type: "relative", amount: 24, unit: "hour", key: "k" });
        const { request } = formToRequest(form, timed, NOW);
        expect(request.where).toEqual({
            kind: "timeRange",
            ref: { column: "ts" },
            from: { kind: "timestamp", value: "2026-12-21T12:00:00.000Z" },
            to: { kind: "timestamp", value: "2026-12-22T12:00:00.000Z" },
        });
    });

    it("uses the chosen column and converts an absolute range to UTC", () => {
        const form = withRange(
            {
                type: "absolute",
                startDate: "2026-12-01T00:00:00+01:00",
                endDate: "2026-12-02T00:00:00+01:00",
            },
            "other"
        );
        const where: any = formToRequest(form, timed, NOW).request.where;
        expect(where.ref).toEqual({ column: "other" });
        expect(where.from.value).toBe("2026-11-30T23:00:00.000Z");
        expect(where.to.value).toBe("2026-12-01T23:00:00.000Z");
    });

    it("writes dates for a date column, and includes the whole end day", () => {
        const form = withRange(
            {
                type: "absolute",
                startDate: "2026-12-01T00:00:00+00:00",
                endDate: "2026-12-03T10:00:00+00:00",
            },
            "day"
        );
        const where: any = formToRequest(form, timed, NOW).request.where;
        expect(where.from).toEqual({ kind: "date", value: "2026-12-01" });
        expect(where.to).toEqual({ kind: "date", value: "2026-12-04" });
    });

    it("is ANDed with the conditions, ahead of them", () => {
        const form = withRange({ type: "relative", amount: 1, unit: "hour", key: "k" });
        form.where.children.push({
            id: "x",
            type: "leaf",
            kind: "null",
            path: "name",
            mapKey: "",
            op: "eq",
            text: "",
            text2: "",
            negate: false,
        });
        const where: any = formToRequest(form, timed, NOW).request.where;
        expect(where.kind).toBe("and");
        expect(where.args.map((a: any) => a.kind)).toEqual(["timeRange", "null"]);
    });

    it("says so when the table has no time column", () => {
        const form = withRange({ type: "relative", amount: 1, unit: "hour", key: "k" });
        expect(
            formToRequest(form, [{ table: "t", columns: [{ name: "name", type: "string" }] }], NOW)
                .issues.map((i) => i.message)
                .join(" ")
        ).toMatch(/no time column/);
    });

    it("refuses a range that ends before it starts", () => {
        const form = withRange({
            type: "absolute",
            startDate: "2026-12-02T00:00:00+00:00",
            endDate: "2026-12-01T00:00:00+00:00",
        });
        expect(
            formToRequest(form, timed, NOW)
                .issues.map((i) => i.message)
                .join(" ")
        ).toMatch(/start before/);
    });

    it("round-trips through the request, leaving the other conditions in the tree", () => {
        const form = withRange(
            {
                type: "absolute",
                startDate: "2026-12-01T00:00:00+00:00",
                endDate: "2026-12-02T00:00:00+00:00",
            },
            "other"
        );
        form.where.children.push({
            id: "y",
            type: "leaf",
            kind: "null",
            path: "name",
            mapKey: "",
            op: "eq",
            text: "",
            text2: "",
            negate: false,
        });
        const { request } = formToRequest(form, timed, NOW);
        const back = requestToForm(request, timed);
        expect(back.timeColumn).toBe("other");
        expect(back.timeRange).toEqual({
            type: "absolute",
            startDate: "2026-12-01T00:00:00.000+00:00",
            endDate: "2026-12-02T00:00:00.000+00:00",
        });
        expect(back.where.children).toHaveLength(1);
        expect(formToRequest(back, timed, NOW).request.where).toEqual(request.where);
    });
});
