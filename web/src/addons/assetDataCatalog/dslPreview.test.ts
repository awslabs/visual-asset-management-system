/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { renderDslPreview } from "./dslPreview";
import type { DataCatalogQueryRequest, Predicate } from "./dslTypes";

const r = (column: string) => ({ column });
const preview = (where: Predicate, extra: Partial<DataCatalogQueryRequest> = {}) =>
    renderDslPreview({ table: "t", select: [{ kind: "column", ref: r("a") }], where, ...extra });
const whereLine = (where: Predicate) =>
    preview(where)
        .split("\n")
        .find((l) => l.startsWith("Where:"));

describe("renderDslPreview", () => {
    it.each<[string, Predicate, string]>([
        ["cmp", { kind: "cmp", ref: r("a"), op: "ge", literal: 5n }, "Where: a ≥ 5"],
        ["in", { kind: "in", ref: r("a"), literals: ["x", "y"] }, 'Where: a is one of ["x", "y"]'],
        [
            "not in",
            { kind: "in", ref: r("a"), literals: [1n], negate: true },
            "Where: a is not one of [1]",
        ],
        [
            "between",
            { kind: "between", ref: r("a"), literals: [1n, 2n] },
            "Where: a between 1 and 2",
        ],
        ["null", { kind: "null", ref: r("a") }, "Where: a is empty"],
        ["not null", { kind: "null", ref: r("a"), negate: true }, "Where: a is not empty"],
        [
            "text",
            { kind: "text", ref: r("a"), op: "startsWith", literal: "ab" },
            'Where: a starts with "ab"',
        ],
        [
            "arrayContains",
            { kind: "arrayContains", ref: r("a"), literal: true },
            "Where: a contains true",
        ],
        [
            "timeRange",
            {
                kind: "timeRange",
                ref: { column: "t", field: ["x"], mapKey: "k" },
                from: { kind: "date", value: "2024-01-01" },
                to: { kind: "timestamp", value: "2024-01-02T00:00:00Z" },
            },
            'Where: t.x["k"] in [date 2024-01-01, timestamp 2024-01-02T00:00:00Z)',
        ],
        [
            "and with not",
            {
                kind: "and",
                args: [
                    {
                        kind: "cmp",
                        ref: r("a"),
                        op: "ne",
                        literal: { kind: "decimal", value: "1.50" },
                    },
                    { kind: "not", arg: { kind: "null", ref: r("b") } },
                ],
            },
            "Where: a ≠ decimal 1.50 and not (b is empty)",
        ],
    ])("%s", (_name, where, expected) => expect(whereLine(where)).toBe(expected));

    it("writes every line of an aggregate request and keeps bigint digits", () => {
        const text = renderDslPreview({
            table: "telemetry",
            mode: "aggregate",
            select: [
                { kind: "column", ref: r("name") },
                { kind: "aggregate", fn: "countDistinct", ref: r("id"), as: "ids" },
            ],
            where: { kind: "cmp", ref: r("ts"), op: "ge", literal: 1730000000123456789n },
            groupBy: [r("name")],
            orderBy: [{ alias: "ids", direction: "desc", nulls: "last" }],
            limit: 50,
        });
        expect(text.split("\n")).toEqual([
            "Table: telemetry",
            "Mode: aggregate",
            "Columns: name, count distinct(id) as ids",
            "Where: ts ≥ 1730000000123456789",
            "Group by: name",
            "Order: ids descending, empty values last",
            "Limit: 50",
        ]);
        expect(text).not.toMatch(/\b(SELECT|FROM|WHERE|GROUP BY|ORDER BY|LIMIT)\b/);
    });
    it("describes files mode", () =>
        expect(renderDslPreview({ table: "t", mode: "files" })).toContain(
            "Columns: the identity of each matching file"
        ));
});
