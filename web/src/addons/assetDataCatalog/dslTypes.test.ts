/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import {
    DslSerializationError,
    FILE_INDEX_COLUMNS,
    allowedCmpOps,
    allowedPredicateKinds,
    parseColumnType,
    parseQueryJson,
    toRequestBody,
    validateQuery,
    withFileIndex,
} from "./dslTypes";
import type { ColumnRef, DataCatalogQueryRequest, Predicate } from "./dslTypes";

const big = {
    table: "telemetry",
    select: [{ kind: "column", ref: { column: "ts" } }],
    where: { kind: "cmp", ref: { column: "ts" }, op: "ge", literal: 1730000000123456789n },
} as DataCatalogQueryRequest;

const col = (name: string, type: string) => ({ name, type });
const tables: DataCatalogSchemaTable[] = [
    {
        table: "telemetry",
        columns: [
            col("ts", "bigint"),
            col("name", "string"),
            col("n", "int"),
            col("ok", "boolean"),
            col("tags", "array<string>"),
            col("blob", "binary"),
            col("attrs", "map<string,string>"),
            col("pos", "struct<x:double,y:double>"),
            col("price", "decimal(10,2)"),
            col("day", "date"),
            col("at", "timestamp"),
        ],
    },
];
const ref = (column: string): ColumnRef => ({ column });
const rowsQuery = (over: Partial<DataCatalogQueryRequest> = {}): DataCatalogQueryRequest => ({
    table: "telemetry",
    mode: "rows",
    select: [{ kind: "column", ref: ref("ts") }],
    ...over,
});
const messages = (request: DataCatalogQueryRequest) =>
    validateQuery(request, tables).map((i) => i.path);
const cmp = (column: string, literal: any): Predicate => ({
    kind: "cmp",
    ref: ref(column),
    op: "eq",
    literal,
});
const nest = (depth: number): Predicate => {
    let node: Predicate = cmp("ts", 1n);
    for (let i = 1; i < depth; i++) node = { kind: "not", arg: node };
    return node;
};

describe("toRequestBody and parseQueryJson", () => {
    it("keeps every digit of an integer literal above 2^53", () =>
        expect(JSON.stringify(toRequestBody(big))).toContain('"literal":1730000000123456789'));
    it("sends a safe integer as a plain number", () =>
        expect(
            JSON.stringify(
                toRequestBody({
                    ...big,
                    where: { ...big.where, literal: 42n },
                } as DataCatalogQueryRequest)
            )
        ).toContain('"literal":42'));
    it("refuses an unsafe integer when JSON.rawJSON is missing", () => {
        const saved = (JSON as any).rawJSON;
        (JSON as any).rawJSON = undefined;
        try {
            expect(() => toRequestBody(big)).toThrow(DslSerializationError);
        } finally {
            (JSON as any).rawJSON = saved;
        }
    });
    it("reads an integer literal above 2^53 from JSON as a bigint", () =>
        expect(
            (
                parseQueryJson(
                    '{"table":"t","where":{"kind":"cmp","ref":{"column":"ts"},"op":"eq","literal":1730000000123456789}}'
                ).request!.where as any
            ).literal
        ).toBe(1730000000123456789n));
    it("reads integers in a literals list as bigint and the limit as a number", () => {
        const { request } = parseQueryJson(
            '{"table":"t","limit":5,"where":{"kind":"in","ref":{"column":"n"},"literals":[1,2.5,3]}}'
        );
        expect(request!.limit).toBe(5);
        expect((request!.where as any).literals).toEqual([1n, 2.5, 3n]);
    });
    it("reports invalid JSON and a missing table", () => {
        expect(parseQueryJson("{").issues[0].message).toMatch(/not valid/);
        expect(parseQueryJson("{}").issues[0].path).toBe("table");
        expect(parseQueryJson("[]").issues).toHaveLength(1);
    });
    it("round-trips a request through the body and back", () => {
        const text = JSON.stringify(toRequestBody(big));
        expect(parseQueryJson(text).request).toEqual(big);
    });
});

describe("validateQuery", () => {
    it("accepts a valid request of each mode", () => {
        expect(validateQuery(rowsQuery(), tables)).toEqual([]);
        expect(
            validateQuery(
                {
                    table: "telemetry",
                    mode: "aggregate",
                    select: [
                        { kind: "column", ref: ref("name") },
                        { kind: "aggregate", fn: "count", as: "n" },
                    ],
                    groupBy: [ref("name")],
                },
                tables
            )
        ).toEqual([]);
        expect(
            validateQuery({ table: "telemetry", mode: "files", where: cmp("ts", 1n) }, tables)
        ).toEqual([]);
    });
    it("refuses 65 projections", () =>
        expect(
            messages(
                rowsQuery({
                    select: Array.from({ length: 65 }, () => ({
                        kind: "column" as const,
                        ref: ref("ts"),
                    })),
                })
            )
        ).toContain("select"));
    it.each(["tags", "blob"])("refuses 17 projections with a wide %s column", (name) =>
        expect(
            messages(
                rowsQuery({
                    select: [
                        { kind: "column", ref: ref(name) },
                        ...Array.from({ length: 16 }, () => ({
                            kind: "column" as const,
                            ref: ref("ts"),
                        })),
                    ],
                })
            )
        ).toContain("select")
    );
    it("allows 17 narrow projections", () =>
        expect(
            validateQuery(
                rowsQuery({
                    select: Array.from({ length: 17 }, () => ({
                        kind: "column" as const,
                        ref: ref("ts"),
                    })),
                }),
                tables
            )
        ).toEqual([]));
    it("refuses depth 9", () =>
        expect(messages(rowsQuery({ where: nest(9) }))).toContain(
            "where.arg.arg.arg.arg.arg.arg.arg.arg"
        ));
    it("allows depth 8", () =>
        expect(validateQuery(rowsQuery({ where: nest(8) }), tables)).toEqual([]));
    it("refuses 201 predicate nodes", () => {
        const groups: Predicate[] = Array.from({ length: 11 }, () => ({
            kind: "and" as const,
            args: Array.from({ length: 19 }, () => cmp("ts", 1n)),
        }));
        const issues = validateQuery(rowsQuery({ where: { kind: "or", args: groups } }), tables);
        expect(issues.some((i) => i.path === "where" && /at most 200/.test(i.message))).toBe(true);
    });
    it("refuses 201 literals", () => {
        const inNode = (): Predicate => ({
            kind: "in",
            ref: ref("ts"),
            literals: Array.from({ length: 50 }, (_v, i) => BigInt(i)),
        });
        const issues = validateQuery(
            rowsQuery({
                where: {
                    kind: "or",
                    args: [inNode(), inNode(), inNode(), inNode(), cmp("ts", 1n)],
                },
            }),
            tables
        );
        expect(issues.some((i) => i.path === "where" && /values/.test(i.message))).toBe(true);
    });
    it("refuses an in with 101 literals", () =>
        expect(
            messages(
                rowsQuery({
                    where: {
                        kind: "in",
                        ref: ref("ts"),
                        literals: Array.from({ length: 101 }, (_v, i) => BigInt(i)),
                    },
                })
            )
        ).toContain("where.literals"));
    it.each([1, 21])("refuses an and with %s args", (count) =>
        expect(
            messages(
                rowsQuery({
                    where: {
                        kind: "and",
                        args: Array.from({ length: count }, () => cmp("ts", 1n)),
                    },
                })
            )
        ).toContain("where")
    );
    it("refuses a between with one literal", () =>
        expect(
            messages(
                rowsQuery({ where: { kind: "between", ref: ref("ts"), literals: [1n] as any } })
            )
        ).toContain("where.literals"));
    it("refuses a text literal of 1,001 characters", () =>
        expect(
            messages(
                rowsQuery({
                    where: {
                        kind: "text",
                        ref: ref("name"),
                        op: "contains",
                        literal: "x".repeat(1001),
                    },
                })
            )
        ).toContain("where.literal"));
    it("refuses a mapKey of 257 characters", () =>
        expect(
            messages(
                rowsQuery({
                    where: { kind: "null", ref: { column: "attrs", mapKey: "k".repeat(257) } },
                })
            )
        ).toContain("where.ref"));
    it("refuses a field path of 4 names", () =>
        expect(
            messages(
                rowsQuery({
                    where: { kind: "null", ref: { column: "pos", field: ["a", "b", "c", "d"] } },
                })
            )
        ).toContain("where.ref"));
    it.each([0, 10001])("refuses limit %s", (limit) =>
        expect(messages(rowsQuery({ limit }))).toContain("limit")
    );
    it("refuses a files limit of 1,501 and accepts 1,500", () => {
        expect(messages({ table: "telemetry", mode: "files", limit: 1501 })).toContain("limit");
        expect(messages({ table: "telemetry", mode: "files", limit: 1500 })).not.toContain("limit");
    });
    it("refuses rows with an aggregate projection", () =>
        expect(
            messages(rowsQuery({ select: [{ kind: "aggregate", fn: "count", as: "n" }] }))
        ).toContain("select.0"));
    it("refuses an aggregate whose column projection is not grouped", () =>
        expect(
            messages({
                table: "telemetry",
                mode: "aggregate",
                select: [
                    { kind: "column", ref: ref("name") },
                    { kind: "aggregate", fn: "count", as: "n" },
                ],
            })
        ).toContain("select.0"));
    it("refuses groupBy outside aggregate mode", () =>
        expect(messages(rowsQuery({ groupBy: [ref("name")] }))).toContain("groupBy"));
    it("refuses an order key with both ref and alias", () =>
        expect(
            messages(rowsQuery({ orderBy: [{ ref: ref("ts"), alias: "a", direction: "asc" }] }))
        ).toContain("orderBy.0"));
    it('refuses the table "File_Index"', () =>
        expect(messages(rowsQuery({ table: "File_Index" }))).toContain("table"));
    it('refuses the alias "1x"', () =>
        expect(
            messages(rowsQuery({ select: [{ kind: "column", ref: ref("ts"), as: "1x" }] }))
        ).toContain("select.0.as"));
    it("refuses an unknown column", () =>
        expect(messages(rowsQuery({ select: [{ kind: "column", ref: ref("nope") }] }))).toContain(
            "select.0.ref"
        ));
    it("refuses a text predicate on an int column", () =>
        expect(
            messages(
                rowsQuery({ where: { kind: "text", ref: ref("n"), op: "contains", literal: "a" } })
            )
        ).toContain("where"));
    it("refuses a body over 65,536 bytes", () =>
        expect(
            messages(
                rowsQuery({
                    where: {
                        kind: "or",
                        args: Array.from({ length: 20 }, () => ({
                            kind: "in" as const,
                            ref: ref("name"),
                            literals: Array.from({ length: 10 }, () => "é".repeat(400)),
                        })),
                    },
                })
            )
        ).toContain("$"));
    it("refuses a malformed typed literal", () =>
        expect(
            messages(
                rowsQuery({
                    where: {
                        kind: "cmp",
                        ref: ref("day"),
                        op: "eq",
                        literal: { kind: "date", value: "2024-1-1" },
                    },
                })
            )
        ).toContain("where.literal"));
    it("accepts a struct field and a map key", () => {
        expect(
            validateQuery(
                rowsQuery({
                    where: {
                        kind: "and",
                        args: [
                            {
                                kind: "cmp",
                                ref: { column: "pos", field: ["x"] },
                                op: "gt",
                                literal: 1.5,
                            },
                            {
                                kind: "text",
                                ref: { column: "attrs", mapKey: "k" },
                                op: "contains",
                                literal: "v",
                            },
                        ],
                    },
                }),
                tables
            )
        ).toEqual([]);
    });
});

describe("allowedPredicateKinds", () => {
    it.each([
        ["bigint", ["cmp", "in", "between", "null"]],
        ["double", ["cmp", "in", "between", "null"]],
        ["decimal(10,2)", ["cmp", "in", "between", "null"]],
        ["string", ["cmp", "in", "between", "null", "text"]],
        ["varchar(10)", ["cmp", "in", "between", "null", "text"]],
        ["boolean", ["cmp", "null"]],
        ["date", ["cmp", "in", "between", "null", "timeRange"]],
        ["timestamp", ["cmp", "in", "between", "null", "timeRange"]],
        ["array<string>", ["arrayContains", "null"]],
        ["binary", ["null"]],
        ["map<string,int>", ["null"]],
    ])("%s", (type, kinds) => expect(allowedPredicateKinds(parseColumnType(type))).toEqual(kinds));
    it("offers equals and not equals on a boolean only", () => {
        expect(allowedCmpOps(parseColumnType("boolean"))).toEqual(["eq", "ne"]);
        expect(allowedCmpOps(parseColumnType("int"))).toHaveLength(6);
    });
});

describe("parseColumnType", () => {
    it("nests to depth 4", () => {
        const type = parseColumnType("struct<a:struct<b:array<map<string,int>>>>");
        expect(type).toMatchObject({ kind: "struct" });
        const a = (type as any).fields[0].type;
        expect(a.kind).toBe("struct");
        const array = a.fields[0].type;
        expect(array.kind).toBe("array");
        expect(array.element).toEqual({
            kind: "map",
            key: { kind: "primitive", name: "string" },
            value: { kind: "primitive", name: "int" },
        });
    });
    it("reads a fifth level as unparsed", () => {
        const type = parseColumnType("array<array<array<array<array<int>>>>>");
        let node: any = type;
        for (let i = 0; i < 4; i++) node = node.element;
        expect(node).toEqual({ kind: "unparsed", text: "array<int>" });
    });
    it("reads varchar, char and decimal", () => {
        expect(parseColumnType("varchar(10)")).toEqual({ kind: "primitive", name: "string" });
        expect(parseColumnType("char(2)")).toEqual({ kind: "primitive", name: "string" });
        expect(parseColumnType("decimal(10,2)")).toEqual({
            kind: "decimal",
            precision: 10,
            scale: 2,
        });
        expect(parseColumnType("???")).toMatchObject({ kind: "unparsed" });
    });
});

describe("withFileIndex", () => {
    it("appends file_index when it is missing and fills it when it has no columns", () => {
        expect(withFileIndex([]).map((t) => t.table)).toEqual(["file_index"]);
        expect(withFileIndex([{ table: "file_index", columns: [] }])[0].columns).toBe(
            FILE_INDEX_COLUMNS
        );
    });
});
