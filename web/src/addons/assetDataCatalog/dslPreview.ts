/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type {
    ColumnRef,
    DataCatalogQueryRequest,
    OrderKey,
    Predicate,
    Projection,
    ScalarLiteral,
} from "./dslTypes";

const CMP_SYMBOLS = { eq: "=", ne: "≠", lt: "<", le: "≤", gt: ">", ge: "≥" } as const;
const TEXT_WORDS = {
    startsWith: "starts with",
    contains: "contains",
    endsWith: "ends with",
} as const;

function refText(ref: ColumnRef): string {
    const path = [ref.column, ...(ref.field ?? [])].join(".");
    return ref.mapKey !== undefined ? `${path}[${JSON.stringify(ref.mapKey)}]` : path;
}

function literalText(literal: ScalarLiteral): string {
    if (typeof literal === "bigint") return literal.toString();
    if (typeof literal === "string") return JSON.stringify(literal);
    if (typeof literal === "number" || typeof literal === "boolean") return String(literal);
    return `${literal.kind} ${literal.value}`;
}

function projectionText(item: Projection): string {
    if (item.kind === "aggregate") {
        const target = item.ref ? refText(item.ref) : "*";
        const fn = item.fn === "countDistinct" ? "count distinct" : item.fn;
        return `${fn}(${target}) as ${item.as}`;
    }
    if (item.kind === "bucket") {
        const size = item.unit ? `one ${item.unit}` : `${item.width ?? 1} units`;
        return `time bucket of ${refText(item.ref)}, ${size} wide, as ${item.as}`;
    }
    return item.as ? `${refText(item.ref)} as ${item.as}` : refText(item.ref);
}

function predicateText(node: Predicate, top = true): string {
    switch (node.kind) {
        case "and":
        case "or": {
            const text = node.args.map((arg) => predicateText(arg, false)).join(` ${node.kind} `);
            return top ? text : `(${text})`;
        }
        case "not":
            return `not (${predicateText(node.arg, true)})`;
        case "cmp":
            return `${refText(node.ref)} ${CMP_SYMBOLS[node.op]} ${literalText(node.literal)}`;
        case "in":
            return `${refText(node.ref)} is ${node.negate ? "not " : ""}one of [${node.literals
                .map(literalText)
                .join(", ")}]`;
        case "between":
            return `${refText(node.ref)} between ${literalText(node.literals[0])} and ${literalText(
                node.literals[1]
            )}`;
        case "null":
            return `${refText(node.ref)} is ${node.negate ? "not " : ""}empty`;
        case "text":
            return `${refText(node.ref)} ${TEXT_WORDS[node.op]} ${JSON.stringify(node.literal)}`;
        case "arrayContains":
            return `${refText(node.ref)} contains ${literalText(node.literal)}`;
        case "timeRange":
            return `${refText(node.ref)} in [${literalText(node.from)}, ${literalText(node.to)})`;
    }
}

function orderText(key: OrderKey): string {
    const target = key.alias ?? (key.ref ? refText(key.ref) : "");
    const nulls = key.nulls ? `, empty values ${key.nulls}` : "";
    return `${target} ${key.direction === "desc" ? "descending" : "ascending"}${nulls}`;
}

/**
 * A readable description of the request: words and symbols, never SQL. The preview is shown beside
 * the builder and is never sent.
 */
export function renderDslPreview(request: DataCatalogQueryRequest): string {
    const mode = request.mode ?? "rows";
    const lines = [`Table: ${request.table}`, `Mode: ${mode}`];
    if (mode === "files") lines.push("Columns: the identity of each matching file");
    else if (request.select?.length)
        lines.push(`Columns: ${request.select.map(projectionText).join(", ")}`);
    if (request.where) lines.push(`Where: ${predicateText(request.where)}`);
    if (request.groupBy?.length) lines.push(`Group by: ${request.groupBy.map(refText).join(", ")}`);
    if (request.orderBy?.length) lines.push(`Order: ${request.orderBy.map(orderText).join("; ")}`);
    lines.push(`Limit: ${request.limit ?? 1000}`);
    return lines.join("\n");
}
