/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The query DSL the web builder emits (never a SQL string). The backend model
 * (backend/backend/models/addon/assetDataCatalog.py, Pydantic v1) is the authority for every bound
 * and pattern here; the API validates each request again. Integers are `bigint` everywhere in this
 * model, so an integer above 2^53 keeps every digit from the input to the request body.
 */

import type {
    DataCatalogColumn,
    DataCatalogQueryBody,
    DataCatalogSchemaTable,
} from "./api/assetDataCatalogAPIService";

export type ScalarLiteral =
    | string
    | bigint
    | number
    | boolean
    | { kind: "date"; value: string }
    | { kind: "timestamp"; value: string }
    | { kind: "decimal"; value: string };

export interface ColumnRef {
    column: string;
    field?: string[];
    mapKey?: string;
}
export type Projection =
    | { kind: "column"; ref: ColumnRef; as?: string }
    | {
          // A server-side time bucket (the time-series view builds it in bucketAdapter.ts):
          // `width` in an integer column's own unit, or `unit` for a timestamp column.
          kind: "bucket";
          ref: ColumnRef;
          width?: number;
          unit?: "second" | "minute" | "hour" | "day";
          as: string;
      }
    | {
          kind: "aggregate";
          fn: "count" | "countDistinct" | "sum" | "min" | "max" | "avg";
          ref?: ColumnRef;
          as: string;
      };
export type CmpOp = "eq" | "ne" | "lt" | "le" | "gt" | "ge";
export type Predicate =
    | { kind: "and" | "or"; args: Predicate[] }
    | { kind: "not"; arg: Predicate }
    | { kind: "cmp"; ref: ColumnRef; op: CmpOp; literal: ScalarLiteral }
    | { kind: "in"; ref: ColumnRef; literals: ScalarLiteral[]; negate?: boolean }
    | { kind: "between"; ref: ColumnRef; literals: [ScalarLiteral, ScalarLiteral] }
    | { kind: "null"; ref: ColumnRef; negate?: boolean }
    | {
          kind: "text";
          ref: ColumnRef;
          op: "startsWith" | "contains" | "endsWith";
          literal: string;
      }
    | { kind: "arrayContains"; ref: ColumnRef; literal: ScalarLiteral }
    | { kind: "timeRange"; ref: ColumnRef; from: ScalarLiteral; to: ScalarLiteral };
export interface OrderKey {
    ref?: ColumnRef;
    alias?: string;
    direction: "asc" | "desc";
    nulls?: "first" | "last";
}
export interface DataCatalogQueryRequest {
    table: string;
    select?: Projection[];
    where?: Predicate;
    groupBy?: ColumnRef[];
    orderBy?: OrderKey[];
    limit?: number;
    mode?: "rows" | "aggregate" | "files";
}

export const DSL_BOUNDS = {
    maxBodyBytes: 65536,
    maxProjections: 64,
    maxWideProjections: 16,
    maxGroupBy: 8,
    maxOrderBy: 4,
    maxPredicateNodes: 200,
    maxDepth: 8,
    maxLiterals: 200,
    maxInLiterals: 100,
    minLogicalArgs: 2,
    maxLogicalArgs: 20,
    maxTextLiteral: 1000,
    maxMapKey: 256,
    maxFieldPath: 3,
    defaultLimit: 1000,
    maxLimit: 10000,
    maxFilesLimit: 1500,
    maxTypeDepth: 4,
} as const;

export const LOGICAL_TABLE_PATTERN = /^[a-z][a-z0-9_]{0,62}$/;
export const IDENT_PATTERN = /^[a-z_][a-z0-9_]{0,127}$/;
export const ALIAS_PATTERN = /^[a-z][a-z0-9_]{0,62}$/;
export const DECIMAL_PATTERN = /^-?[0-9]{1,38}(\.[0-9]{1,38})?$/;
export const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;
export const TIMESTAMP_PATTERN =
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?(Z|[+-]\d{2}:\d{2})$/;

// ---------------------------------------------------------------------------------------------
// Column types
// ---------------------------------------------------------------------------------------------

export type ColumnType =
    | { kind: "primitive"; name: string }
    | { kind: "decimal"; precision: number; scale: number }
    | { kind: "array"; element: ColumnType }
    | { kind: "map"; key: ColumnType; value: ColumnType }
    | { kind: "struct"; fields: { name: string; type: ColumnType }[] }
    | { kind: "unparsed"; text: string };

const INTEGER_TYPES = ["tinyint", "smallint", "int", "integer", "bigint"];
const FLOAT_TYPES = ["float", "real", "double"];
const NUMERIC_TYPES = [...INTEGER_TYPES, ...FLOAT_TYPES];

/** Splits `text` at top-level commas (outside `<>` and `()`). */
function splitTopLevel(text: string, separator: string): string[] {
    const parts: string[] = [];
    let level = 0;
    let start = 0;
    for (let index = 0; index < text.length; index++) {
        const char = text[index];
        if (char === "<" || char === "(") level++;
        else if (char === ">" || char === ")") level--;
        else if (char === separator && level === 0) {
            parts.push(text.slice(start, index));
            start = index + 1;
        }
    }
    parts.push(text.slice(start));
    return parts;
}

/**
 * Reads Hive type text (`array<string>`, `struct<a:int,b:map<string,int>>`, `decimal(10,2)`).
 * `varchar(n)` and `char(n)` read as `string`. A complex type nested deeper than
 * `DSL_BOUNDS.maxTypeDepth` (the backend's limit) or text this reader does not know reads as
 * `{ kind: "unparsed" }`. `depth` is the nesting level of the type being read (1 for the top).
 */
export function parseColumnType(text: string, depth = 1): ColumnType {
    const trimmed = (text ?? "").trim();
    const lower = trimmed.toLowerCase();
    const unparsed: ColumnType = { kind: "unparsed", text: trimmed };
    if (!lower) return unparsed;
    const open = lower.indexOf("<");
    if (open > 0 && lower.endsWith(">")) {
        if (depth > DSL_BOUNDS.maxTypeDepth) return unparsed;
        const head = lower.slice(0, open);
        const inner = trimmed.slice(open + 1, -1);
        if (head === "array") {
            return { kind: "array", element: parseColumnType(inner, depth + 1) };
        }
        if (head === "map") {
            const parts = splitTopLevel(inner, ",");
            if (parts.length !== 2) return unparsed;
            return {
                kind: "map",
                key: parseColumnType(parts[0], depth + 1),
                value: parseColumnType(parts[1], depth + 1),
            };
        }
        if (head === "struct") {
            const fields: { name: string; type: ColumnType }[] = [];
            for (const part of splitTopLevel(inner, ",")) {
                const colon = part.indexOf(":");
                if (colon <= 0) return unparsed;
                fields.push({
                    name: part.slice(0, colon).trim(),
                    type: parseColumnType(part.slice(colon + 1), depth + 1),
                });
            }
            return { kind: "struct", fields };
        }
        return unparsed;
    }
    const decimal = /^decimal\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)$/.exec(lower);
    if (decimal) {
        return { kind: "decimal", precision: Number(decimal[1]), scale: Number(decimal[2]) };
    }
    if (lower === "decimal") return { kind: "decimal", precision: 10, scale: 0 };
    if (/^(varchar|char)(\s*\(\s*\d+\s*\))?$/.test(lower))
        return { kind: "primitive", name: "string" };
    if (/^[a-z]+$/.test(lower)) return { kind: "primitive", name: lower };
    return unparsed;
}

export type PredicateKind = Predicate["kind"];
type CmpOpName = CmpOp;

const NUMBER_KINDS: PredicateKind[] = ["cmp", "in", "between", "null"];

/** The leaf predicate kinds the backend accepts on a column of this type. */
export function allowedPredicateKinds(type: ColumnType): PredicateKind[] {
    switch (type.kind) {
        case "decimal":
            return [...NUMBER_KINDS];
        case "array":
            return isWide(type.element) ? ["null"] : ["arrayContains", "null"];
        case "map":
        case "struct":
        case "unparsed":
            return ["null"];
        case "primitive":
            if (NUMERIC_TYPES.includes(type.name)) return [...NUMBER_KINDS];
            if (type.name === "string") return [...NUMBER_KINDS, "text"];
            if (type.name === "boolean") return ["cmp", "null"];
            if (type.name === "date" || type.name === "timestamp")
                return [...NUMBER_KINDS, "timeRange"];
            return ["null"];
    }
}

export function allowedCmpOps(type: ColumnType): CmpOpName[] {
    if (type.kind === "primitive" && type.name === "boolean") return ["eq", "ne"];
    return ["eq", "ne", "lt", "le", "gt", "ge"];
}

/** A wide column (array, map, struct, binary) counts against the 16-projection limit. */
export function isWide(type: ColumnType): boolean {
    return (
        type.kind === "array" ||
        type.kind === "map" ||
        type.kind === "struct" ||
        (type.kind === "primitive" && type.name === "binary")
    );
}

export const isIntegerType = (type: ColumnType): boolean =>
    type.kind === "primitive" && INTEGER_TYPES.includes(type.name);
export const isFloatType = (type: ColumnType): boolean =>
    type.kind === "primitive" && FLOAT_TYPES.includes(type.name);
export const isNumericType = (type: ColumnType): boolean =>
    isIntegerType(type) || isFloatType(type) || type.kind === "decimal";

// ---------------------------------------------------------------------------------------------
// The file_index table (design 4.4) without its partition keys
// ---------------------------------------------------------------------------------------------

const fileIndexColumn = (name: string, type: string, description: string): DataCatalogColumn => ({
    name,
    type,
    nullable: true,
    description,
});

export const FILE_INDEX_COLUMNS: DataCatalogColumn[] = [
    fileIndexColumn("database_id", "string", "The database of the file's asset."),
    fileIndexColumn("asset_id", "string", "The asset the file belongs to."),
    fileIndexColumn("relative_key", "string", "The file's path in the asset."),
    fileIndexColumn("version_id", "string", "The file's S3 version."),
    fileIndexColumn("file_name", "string", "The file's name."),
    fileIndexColumn("extension", "string", "The file's extension."),
    fileIndexColumn("format", "string", "The format the catalog read the file as."),
    fileIndexColumn("size_bytes", "bigint", "The file's size in bytes."),
    fileIndexColumn("last_modified", "timestamp", "When the file was last modified."),
    fileIndexColumn("content_identity", "string", "A content identity of the file."),
    fileIndexColumn("table_names", "array<string>", "The data tables the file contributes to."),
    fileIndexColumn("record_count", "bigint", "The number of records read from the file."),
    fileIndexColumn("start_time_ns", "bigint", "The first record's time, in nanoseconds."),
    fileIndexColumn("end_time_ns", "bigint", "The last record's time, in nanoseconds."),
    fileIndexColumn("topics", "array<string>", "The topics found in the file."),
    fileIndexColumn("message_count", "bigint", "The number of messages in the file."),
    fileIndexColumn("schema_hash", "string", "A hash of the schema the file was read with."),
    fileIndexColumn("cataloged_at", "timestamp", "When the file was cataloged."),
    fileIndexColumn(
        "topic_stats",
        "string",
        "Per-topic health statistics of a bag, as JSON; null when none were computed."
    ),
];

/** The tables with `file_index` appended (and its columns filled in) when the asset schema route or the database schema route omit it. */
export function withFileIndex(tables: DataCatalogSchemaTable[]): DataCatalogSchemaTable[] {
    const existing = tables.find((table) => table.table === "file_index");
    if (!existing) {
        return [...tables, { table: "file_index", source: "extract", columns: FILE_INDEX_COLUMNS }];
    }
    if (existing.columns.length > 0) return tables;
    return tables.map((table) =>
        table.table === "file_index" ? { ...table, columns: FILE_INDEX_COLUMNS } : table
    );
}

// ---------------------------------------------------------------------------------------------
// Column paths
// ---------------------------------------------------------------------------------------------

export interface ColumnPath {
    /** `column` and each struct field joined by dots, as the backend's allow list names it. */
    path: string;
    ref: ColumnRef;
    type: ColumnType;
    typeText: string;
}

/** Every column of a table and each struct field path under it (at most three fields deep). */
export function columnPaths(table: DataCatalogSchemaTable | undefined): ColumnPath[] {
    const out: ColumnPath[] = [];
    const add = (column: string, fields: string[], type: ColumnType, typeText: string) => {
        out.push({
            path: [column, ...fields].join("."),
            ref: fields.length ? { column, field: fields } : { column },
            type,
            typeText,
        });
        if (type.kind === "struct" && fields.length < DSL_BOUNDS.maxFieldPath) {
            for (const field of type.fields) {
                add(column, [...fields, field.name], field.type, describeType(field.type));
            }
        }
    };
    for (const column of table?.columns ?? []) {
        add(column.name, [], parseColumnType(column.type), column.type);
    }
    return out;
}

export function describeType(type: ColumnType): string {
    switch (type.kind) {
        case "primitive":
            return type.name;
        case "decimal":
            return `decimal(${type.precision},${type.scale})`;
        case "array":
            return `array<${describeType(type.element)}>`;
        case "map":
            return `map<${describeType(type.key)},${describeType(type.value)}>`;
        case "struct":
            return `struct<${type.fields
                .map((f) => `${f.name}:${describeType(f.type)}`)
                .join(",")}>`;
        case "unparsed":
            return type.text;
    }
}

const refPath = (ref: ColumnRef): string => [ref.column, ...(ref.field ?? [])].join(".");

/** The type a reference reads: the map value type when it names a `mapKey`. */
function refType(
    ref: ColumnRef,
    paths: Map<string, ColumnPath>
): { type?: ColumnType; issue?: string } {
    const found = paths.get(refPath(ref));
    if (!found) return { issue: "Unknown column." };
    if (ref.mapKey !== undefined) {
        if (found.type.kind !== "map" || !isStringType(found.type.key)) {
            return { issue: "A map key needs a map with string keys." };
        }
        return { type: found.type.value };
    }
    return { type: found.type };
}

const isStringType = (type: ColumnType): boolean =>
    type.kind === "primitive" && type.name === "string";

// ---------------------------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------------------------

export interface DslIssue {
    path: string;
    message: string;
}

export class DslSerializationError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "DslSerializationError";
    }
}

const UNSAFE_INTEGER_MESSAGE =
    "This browser cannot send integers larger than 9007199254740991. Use a current browser version.";

/** The UTF-8 length of a string without TextEncoder (jsdom lacks it). */
function utf8Length(text: string): number {
    let bytes = 0;
    for (let index = 0; index < text.length; index++) {
        const code = text.charCodeAt(index);
        if (code < 0x80) bytes += 1;
        else if (code < 0x800) bytes += 2;
        else if (code >= 0xd800 && code <= 0xdbff) {
            bytes += 4;
            index++;
        } else bytes += 3;
    }
    return bytes;
}

type LiteralCheck = (literal: unknown, path: string) => void;

export function validateQuery(
    request: DataCatalogQueryRequest,
    tables: DataCatalogSchemaTable[]
): DslIssue[] {
    const issues: DslIssue[] = [];
    const add = (path: string, message: string) => issues.push({ path, message });
    const mode = request.mode ?? "rows";

    if (typeof request.table !== "string" || !LOGICAL_TABLE_PATTERN.test(request.table)) {
        add(
            "table",
            "The table name must be lower case letters, digits and underscores, starting with a letter."
        );
    }
    const table = tables.find((t) => t.table === request.table);
    const paths = new Map<string, ColumnPath>();
    for (const column of columnPaths(table)) paths.set(column.path, column);
    const columnsKnown = paths.size > 0;

    const checkRef = (ref: ColumnRef | undefined, path: string): ColumnType | undefined => {
        if (!ref || typeof ref.column !== "string") {
            add(path, "A column is required.");
            return undefined;
        }
        if (!IDENT_PATTERN.test(ref.column)) add(path, "The column name is not valid.");
        if (ref.field !== undefined) {
            if (ref.field.length < 1 || ref.field.length > DSL_BOUNDS.maxFieldPath) {
                add(path, `A field path has 1 to ${DSL_BOUNDS.maxFieldPath} names.`);
            }
            if (ref.field.some((name) => !IDENT_PATTERN.test(name)))
                add(path, "A field name is not valid.");
        }
        if (
            ref.mapKey !== undefined &&
            (ref.mapKey.length < 1 || ref.mapKey.length > DSL_BOUNDS.maxMapKey)
        ) {
            add(path, `A map key has 1 to ${DSL_BOUNDS.maxMapKey} characters.`);
        }
        if (!columnsKnown) return undefined;
        const { type, issue } = refType(ref, paths);
        if (issue) add(path, issue);
        return type;
    };

    // select
    const select = request.select ?? [];
    const aliases = new Set<string>();
    if (mode !== "files") {
        if (select.length < 1) add("select", "Choose at least one column.");
        if (select.length > DSL_BOUNDS.maxProjections) {
            add("select", `A query has at most ${DSL_BOUNDS.maxProjections} columns.`);
        }
    }
    let wide = 0;
    const groupKeys = new Set((request.groupBy ?? []).map(refKey));
    if (mode !== "files") {
        select.forEach((item, index) => {
            const path = `select.${index}`;
            if (item.kind === "aggregate") {
                if (mode === "rows") add(path, "Aggregate columns need the aggregate mode.");
                if (!item.as || !ALIAS_PATTERN.test(item.as)) {
                    add(
                        `${path}.as`,
                        "An aggregate needs a name of lower case letters, digits and underscores, starting with a letter."
                    );
                } else aliases.add(item.as);
                if (!item.ref) {
                    if (item.fn !== "count") add(path, "Only count may omit the column.");
                } else {
                    const type = checkRef(item.ref, `${path}.ref`);
                    if (type) {
                        if ((item.fn === "sum" || item.fn === "avg") && !isNumericType(type)) {
                            add(path, `${item.fn} needs a numeric column.`);
                        }
                        if ((item.fn === "min" || item.fn === "max") && isWide(type)) {
                            add(path, `${item.fn} needs an ordered column.`);
                        }
                        if (item.fn === "countDistinct" && isWide(type)) {
                            add(path, "countDistinct needs a scalar column.");
                        }
                    }
                }
            } else {
                const type = checkRef(item.ref, `${path}.ref`);
                if (type && isWide(type)) wide++;
                if (item.as !== undefined) {
                    if (!ALIAS_PATTERN.test(item.as)) add(`${path}.as`, "The name is not valid.");
                    else aliases.add(item.as);
                }
                if (mode === "aggregate" && item.ref && !groupKeys.has(refKey(item.ref))) {
                    add(path, "Every column in an aggregate query must also be grouped.");
                }
            }
        });
        if (wide > 0 && select.length > DSL_BOUNDS.maxWideProjections) {
            add(
                "select",
                `A query that returns a nested or binary column has at most ${DSL_BOUNDS.maxWideProjections} columns.`
            );
        }
        if (mode === "aggregate" && !select.some((item) => item.kind === "aggregate")) {
            add("select", "An aggregate query needs an aggregate column.");
        }
    }

    // groupBy
    const groupBy = request.groupBy ?? [];
    if (groupBy.length > 0 && mode !== "aggregate")
        add("groupBy", "Group by needs the aggregate mode.");
    if (groupBy.length > DSL_BOUNDS.maxGroupBy)
        add("groupBy", `A query groups by at most ${DSL_BOUNDS.maxGroupBy} columns.`);
    groupBy.forEach((ref, index) => {
        const type = checkRef(ref, `groupBy.${index}`);
        if (type && isWide(type))
            add(`groupBy.${index}`, "A grouping column must be a scalar type.");
    });

    // orderBy
    const orderBy = request.orderBy ?? [];
    if (orderBy.length > DSL_BOUNDS.maxOrderBy)
        add("orderBy", `A query orders by at most ${DSL_BOUNDS.maxOrderBy} columns.`);
    orderBy.forEach((key, index) => {
        const path = `orderBy.${index}`;
        if ((key.ref === undefined) === (key.alias === undefined)) {
            add(path, "Order by names either a column or a name, not both.");
            return;
        }
        if (key.alias !== undefined && !ALIAS_PATTERN.test(key.alias))
            add(path, "The name is not valid.");
        if (key.ref) {
            const type = checkRef(key.ref, `${path}.ref`);
            if (type && isWide(type)) add(path, "An ordering column must be a scalar type.");
        }
    });

    // limit
    if (request.limit !== undefined) {
        const max = mode === "files" ? DSL_BOUNDS.maxFilesLimit : DSL_BOUNDS.maxLimit;
        if (!Number.isInteger(request.limit) || request.limit < 1 || request.limit > max) {
            add("limit", `The limit is a whole number from 1 to ${max.toLocaleString("en-US")}.`);
        }
    }

    // where
    let nodes = 0;
    let literals = 0;
    const checkLiteral: LiteralCheck = (literal, path) => {
        literals++;
        if (typeof literal === "number" && !Number.isFinite(literal))
            add(path, "A number must be finite.");
        if (literal && typeof literal === "object") {
            const typed = literal as { kind?: string; value?: string };
            const pattern =
                typed.kind === "date"
                    ? DATE_PATTERN
                    : typed.kind === "timestamp"
                    ? TIMESTAMP_PATTERN
                    : typed.kind === "decimal"
                    ? DECIMAL_PATTERN
                    : undefined;
            if (!pattern || typeof typed.value !== "string" || !pattern.test(typed.value)) {
                add(path, "The value is not valid for its type.");
            }
        }
    };
    const walk = (node: Predicate, depth: number, path: string) => {
        nodes++;
        if (depth > DSL_BOUNDS.maxDepth) {
            if (depth === DSL_BOUNDS.maxDepth + 1)
                add(path, `Conditions nest at most ${DSL_BOUNDS.maxDepth} levels.`);
            return;
        }
        if ("args" in node) {
            const count = node.args?.length ?? 0;
            if (count < DSL_BOUNDS.minLogicalArgs || count > DSL_BOUNDS.maxLogicalArgs) {
                add(
                    path,
                    `A group holds ${DSL_BOUNDS.minLogicalArgs} to ${DSL_BOUNDS.maxLogicalArgs} conditions.`
                );
            }
            (node.args ?? []).forEach((child, index) =>
                walk(child, depth + 1, `${path}.args.${index}`)
            );
            return;
        }
        if (node.kind === "not") {
            if (!node.arg) add(path, "A not group needs a condition.");
            else walk(node.arg, depth + 1, `${path}.arg`);
            return;
        }
        const type = checkRef(node.ref, `${path}.ref`);
        if (type && !allowedPredicateKinds(type).includes(node.kind)) {
            add(path, `A ${node.kind} condition is not allowed on a ${describeType(type)} column.`);
        }
        if (type && node.kind === "cmp" && !allowedCmpOps(type).includes(node.op)) {
            add(path, "A boolean column supports equals and not equals only.");
        }
        switch (node.kind) {
            case "cmp":
            case "arrayContains":
                checkLiteral(node.literal, `${path}.literal`);
                break;
            case "text":
                literals++;
                if (
                    typeof node.literal !== "string" ||
                    node.literal.length < 1 ||
                    node.literal.length > DSL_BOUNDS.maxTextLiteral
                ) {
                    add(
                        `${path}.literal`,
                        `The text has 1 to ${DSL_BOUNDS.maxTextLiteral} characters.`
                    );
                }
                break;
            case "in":
                if (node.literals.length < 1 || node.literals.length > DSL_BOUNDS.maxInLiterals) {
                    add(
                        `${path}.literals`,
                        `An "is one of" list holds 1 to ${DSL_BOUNDS.maxInLiterals} values.`
                    );
                }
                node.literals.forEach((l, i) => checkLiteral(l, `${path}.literals.${i}`));
                break;
            case "between":
                if (node.literals.length !== 2)
                    add(`${path}.literals`, "A between condition needs two values.");
                node.literals.forEach((l, i) => checkLiteral(l, `${path}.literals.${i}`));
                break;
            case "timeRange":
                checkLiteral(node.from, `${path}.from`);
                checkLiteral(node.to, `${path}.to`);
                break;
            default:
                break;
        }
    };
    if (request.where) {
        walk(request.where, 1, "where");
        if (nodes > DSL_BOUNDS.maxPredicateNodes) {
            add(
                "where",
                `A query has at most ${DSL_BOUNDS.maxPredicateNodes} conditions and groups.`
            );
        }
        if (literals > DSL_BOUNDS.maxLiterals) {
            add("where", `A query has at most ${DSL_BOUNDS.maxLiterals} values.`);
        }
    }

    // body size
    try {
        const size = utf8Length(JSON.stringify(toRequestBody(request)));
        if (size > DSL_BOUNDS.maxBodyBytes) {
            add("$", `The request is larger than ${DSL_BOUNDS.maxBodyBytes} bytes.`);
        }
    } catch (error) {
        if (error instanceof DslSerializationError) add("$", error.message);
    }
    return issues;
}

function refKey(ref: ColumnRef): string {
    return JSON.stringify([ref.column, ref.field ?? [], ref.mapKey ?? null]);
}

// ---------------------------------------------------------------------------------------------
// Serialising and parsing
// ---------------------------------------------------------------------------------------------

type RawJson = { rawJSON?: (text: string) => unknown };

function copyForBody(value: unknown): unknown {
    if (typeof value === "bigint") {
        if (Number.isSafeInteger(Number(value))) return Number(value);
        const raw = (JSON as unknown as RawJson).rawJSON;
        if (typeof raw !== "function") throw new DslSerializationError(UNSAFE_INTEGER_MESSAGE);
        return raw.call(JSON, value.toString());
    }
    if (Array.isArray(value)) return value.map(copyForBody);
    if (value && typeof value === "object") {
        const out: Record<string, unknown> = {};
        for (const [key, inner] of Object.entries(value)) {
            if (inner !== undefined) out[key] = copyForBody(inner);
        }
        return out;
    }
    return value;
}

/**
 * The request as the JSON body object: each `bigint` is a plain number when it is a safe integer
 * and a raw JSON number (`JSON.rawJSON`) otherwise, so no digit is lost.
 */
export function toRequestBody(request: DataCatalogQueryRequest): DataCatalogQueryBody {
    return copyForBody(request) as DataCatalogQueryBody;
}

const LITERAL_KEYS = new Set(["literal", "from", "to"]);

/**
 * Reads the advanced panel's JSON. An integer under `literal`, `literals`, `from` or `to` becomes a
 * `bigint` through the source text of the number (`context.source`), so an integer above 2^53
 * keeps every digit.
 */
export function parseQueryJson(text: string): {
    request?: DataCatalogQueryRequest;
    issues: DslIssue[];
} {
    const issues: DslIssue[] = [];
    let document: unknown;
    try {
        document = JSON.parse(text, function (
            this: unknown,
            key: string,
            value: unknown,
            context?: { source?: string }
        ) {
            if (typeof value !== "number") return value;
            const inLiteralPosition =
                LITERAL_KEYS.has(key) || (Array.isArray(this) && /^\d+$/.test(key));
            if (!inLiteralPosition) return value;
            const source = context?.source;
            if (source !== undefined) {
                return /^-?\d+$/.test(source) ? BigInt(source) : value;
            }
            if (Number.isInteger(value)) {
                if (!Number.isSafeInteger(value)) {
                    issues.push({
                        path: "$",
                        message:
                            "This browser cannot read integers larger than 9007199254740991 from JSON. Use a current browser version.",
                    });
                    return value;
                }
                return BigInt(value);
            }
            return value;
        } as any);
    } catch (error) {
        return {
            issues: [{ path: "$", message: `The JSON is not valid: ${(error as Error).message}` }],
        };
    }
    if (!document || typeof document !== "object" || Array.isArray(document)) {
        return { issues: [{ path: "$", message: "The request must be a JSON object." }] };
    }
    const request = document as DataCatalogQueryRequest;
    if (typeof request.table !== "string")
        issues.push({ path: "table", message: "A table is required." });
    return issues.length ? { issues } : { request, issues };
}
