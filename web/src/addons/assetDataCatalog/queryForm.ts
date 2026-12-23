/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The query builder's form state and its conversion to and from the DSL request. The form keeps
 * every literal as the text the user typed, so an integer above 2^53 is parsed with `BigInt` and
 * never passes through a number.
 */

import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import {
    isTimeColumn,
    literalsToPickerValue,
    timeRangePredicate,
    type TimeRangeValue,
} from "./timeRange";
import {
    ALIAS_PATTERN,
    DATE_PATTERN,
    DECIMAL_PATTERN,
    DSL_BOUNDS,
    TIMESTAMP_PATTERN,
    allowedPredicateKinds,
    columnPaths,
    isFloatType,
    isIntegerType,
    validateQuery,
} from "./dslTypes";
import type {
    CmpOp,
    ColumnPath,
    ColumnRef,
    ColumnType,
    DataCatalogQueryRequest,
    DslIssue,
    OrderKey,
    Predicate,
    PredicateKind,
    Projection,
    ScalarLiteral,
} from "./dslTypes";

let nextId = 1;
export const newId = (): string => `n${nextId++}`;

export type FormMode = "rows" | "aggregate" | "files";
export type AggregateFn = "count" | "countDistinct" | "sum" | "min" | "max" | "avg";

export interface FormProjection {
    id: string;
    kind: "column" | "aggregate";
    fn?: AggregateFn;
    /** A column path (`column` or `column.field`); empty for `count` of everything. */
    path: string;
    mapKey?: string;
    as: string;
}
export interface FormLeaf {
    id: string;
    type: "leaf";
    kind: PredicateKind;
    path: string;
    mapKey: string;
    op: string;
    text: string;
    text2: string;
    negate: boolean;
}
export interface FormGroup {
    id: string;
    type: "group";
    op: "and" | "or" | "not";
    children: FormNode[];
}
export type FormNode = FormLeaf | FormGroup;
export interface FormGroupBy {
    id: string;
    path: string;
    mapKey?: string;
}
export interface FormOrder {
    id: string;
    /** `column:<path>` or `alias:<name>`. */
    target: string;
    mapKey?: string;
    direction: "asc" | "desc";
    nulls: "" | "first" | "last";
}
export interface FormState {
    table: string;
    mode: FormMode;
    select: FormProjection[];
    where: FormGroup;
    groupBy: FormGroupBy[];
    orderBy: FormOrder[];
    limit: string;
    /** The time range picker's value; `null`/absent is all time. */
    timeRange?: TimeRangeValue | null;
    /** The column the time range filters on; empty means the table's default time column. */
    timeColumn?: string;
}

export const emptyGroup = (op: FormGroup["op"] = "and"): FormGroup => ({
    id: newId(),
    type: "group",
    op,
    children: [],
});

export const emptyForm = (table: string): FormState => ({
    table,
    mode: "rows",
    select: [],
    where: emptyGroup(),
    groupBy: [],
    orderBy: [],
    limit: String(DSL_BOUNDS.defaultLimit),
    timeRange: null,
    timeColumn: "",
});

export const newLeaf = (path: string, type: ColumnType | undefined): FormLeaf => ({
    id: newId(),
    type: "leaf",
    kind: type ? allowedPredicateKinds(type)[0] ?? "null" : "null",
    path,
    mapKey: "",
    op: "eq",
    text: "",
    text2: "",
    negate: false,
});

const toRef = (path: string, mapKey?: string): ColumnRef => {
    const [column, ...field] = path.split(".");
    const ref: ColumnRef = { column };
    if (field.length) ref.field = field;
    if (mapKey) ref.mapKey = mapKey;
    return ref;
};
const fromRef = (ref: ColumnRef): { path: string; mapKey: string } => ({
    path: [ref.column, ...(ref.field ?? [])].join("."),
    mapKey: ref.mapKey ?? "",
});

// ---------------------------------------------------------------------------------------------
// Literals
// ---------------------------------------------------------------------------------------------

const INTEGER_TEXT = /^-?\d+$/;
const FLOAT_TEXT = /^-?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;

/** The literal a typed text means for a column type, or the reason it is not valid. */
export function parseLiteralText(
    text: string,
    type: ColumnType | undefined
): { literal?: ScalarLiteral; error?: string } {
    const value = text.trim();
    if (!type || type.kind === "unparsed") return { error: "The column's type is not known." };
    if (type.kind === "primitive") {
        if (isIntegerType(type)) {
            if (!INTEGER_TEXT.test(value)) return { error: "Enter a whole number." };
            return { literal: BigInt(value) };
        }
        if (isFloatType(type)) {
            if (!FLOAT_TEXT.test(value)) return { error: "Enter a number." };
            const number = parseFloat(value);
            if (!Number.isFinite(number)) return { error: "Enter a finite number." };
            return { literal: number };
        }
        switch (type.name) {
            case "string":
                return { literal: text };
            case "boolean":
                if (value === "true") return { literal: true };
                if (value === "false") return { literal: false };
                return { error: "Choose true or false." };
            case "date":
                return DATE_PATTERN.test(value)
                    ? { literal: { kind: "date", value } }
                    : { error: "Enter a date as YYYY-MM-DD." };
            case "timestamp":
                return TIMESTAMP_PATTERN.test(value)
                    ? { literal: { kind: "timestamp", value } }
                    : {
                          error: "Enter a timestamp such as 2024-10-27T03:33:20.123Z (at most milliseconds, with Z or an offset).",
                      };
        }
        return { error: "This column cannot be compared." };
    }
    if (type.kind === "decimal") {
        return DECIMAL_PATTERN.test(value)
            ? { literal: { kind: "decimal", value } }
            : { error: "Enter a decimal number." };
    }
    return { error: "This column cannot be compared." };
}

const literalToText = (literal: ScalarLiteral): string => {
    if (
        typeof literal === "bigint" ||
        typeof literal === "number" ||
        typeof literal === "boolean"
    ) {
        return String(literal);
    }
    if (typeof literal === "string") return literal;
    return literal.value;
};

// ---------------------------------------------------------------------------------------------
// Form to request
// ---------------------------------------------------------------------------------------------

export function typeOfPath(
    columns: Map<string, ColumnPath>,
    path: string,
    mapKey?: string
): ColumnType | undefined {
    const found = columns.get(path);
    if (!found) return undefined;
    if (mapKey && found.type.kind === "map") return found.type.value;
    return found.type;
}

export const columnMap = (table: DataCatalogSchemaTable | undefined): Map<string, ColumnPath> =>
    new Map(columnPaths(table).map((entry) => [entry.path, entry]));

function leafToPredicate(
    leaf: FormLeaf,
    columns: Map<string, ColumnPath>,
    path: string,
    errors: DslIssue[]
): Predicate | undefined {
    if (!leaf.path) {
        errors.push({ path, message: "Choose a column." });
        return undefined;
    }
    const ref = toRef(leaf.path, leaf.mapKey);
    const type = typeOfPath(columns, leaf.path, leaf.mapKey);
    const one = (text: string, at: string): ScalarLiteral | undefined => {
        const parsed = parseLiteralText(text, type);
        if (parsed.error) errors.push({ path: at, message: parsed.error });
        return parsed.literal;
    };
    switch (leaf.kind) {
        case "null":
            return { kind: "null", ref, ...(leaf.negate ? { negate: true } : {}) };
        case "cmp": {
            const literal = one(leaf.text, `${path}.literal`);
            return literal === undefined
                ? undefined
                : { kind: "cmp", ref, op: leaf.op as CmpOp, literal };
        }
        case "text":
            return leaf.text.length === 0
                ? (errors.push({ path: `${path}.literal`, message: "Enter the text to look for." }),
                  undefined)
                : {
                      kind: "text",
                      ref,
                      op: leaf.op as "startsWith" | "contains" | "endsWith",
                      literal: leaf.text,
                  };
        case "arrayContains": {
            const element = type?.kind === "array" ? type.element : undefined;
            const parsed = parseLiteralText(leaf.text, element);
            if (parsed.error) errors.push({ path: `${path}.literal`, message: parsed.error });
            return parsed.literal === undefined
                ? undefined
                : { kind: "arrayContains", ref, literal: parsed.literal };
        }
        case "between": {
            const from = one(leaf.text, `${path}.literals.0`);
            const to = one(leaf.text2, `${path}.literals.1`);
            return from === undefined || to === undefined
                ? undefined
                : { kind: "between", ref, literals: [from, to] };
        }
        case "timeRange": {
            const from = one(leaf.text, `${path}.from`);
            const to = one(leaf.text2, `${path}.to`);
            return from === undefined || to === undefined
                ? undefined
                : { kind: "timeRange", ref, from, to };
        }
        case "in": {
            const lines = leaf.text.split("\n").filter((line) => line !== "");
            const literals: ScalarLiteral[] = [];
            lines.forEach((line, index) => {
                const literal = one(line, `${path}.literals.${index}`);
                if (literal !== undefined) literals.push(literal);
            });
            if (lines.length === 0) {
                errors.push({
                    path: `${path}.literals`,
                    message: "Enter at least one value, one per line.",
                });
                return undefined;
            }
            return literals.length === lines.length
                ? { kind: "in", ref, literals, ...(leaf.negate ? { negate: true } : {}) }
                : undefined;
        }
        default:
            return undefined;
    }
}

function groupToPredicate(
    group: FormGroup,
    columns: Map<string, ColumnPath>,
    path: string,
    errors: DslIssue[]
): Predicate | undefined {
    const args: Predicate[] = [];
    group.children.forEach((child, index) => {
        const at = `${path}.${group.op === "not" ? "arg" : "args"}.${index}`;
        const predicate =
            child.type === "leaf"
                ? leafToPredicate(child, columns, at, errors)
                : groupToPredicate(child, columns, at, errors);
        if (predicate) args.push(predicate);
    });
    if (args.length === 0) return undefined;
    if (group.op === "not") {
        return { kind: "not", arg: args.length === 1 ? args[0] : { kind: "or", args } };
    }
    return args.length === 1 ? args[0] : { kind: group.op, args };
}

const defaultTimeColumnOf = (columns: Map<string, ColumnPath>): string => {
    const times = Array.from(columns.values()).filter(isTimeColumn);
    return (times.find((c) => c.path === "last_modified") ?? times[0])?.path ?? "";
};

/** The request the form describes, and the problems that stop it from being one. */
export function formToRequest(
    form: FormState,
    tables: DataCatalogSchemaTable[],
    /** The instant a relative time range counts back from (the moment Run is chosen). */
    now: number = Date.now()
): { request: DataCatalogQueryRequest; issues: DslIssue[] } {
    const table = tables.find((t) => t.table === form.table);
    const columns = columnMap(table);
    const errors: DslIssue[] = [];
    const request: DataCatalogQueryRequest = { table: form.table, mode: form.mode };

    if (form.mode !== "files") {
        request.select = form.select
            .filter((item) => item.kind === "aggregate" || item.path)
            .map((item): Projection => {
                const ref = item.path ? toRef(item.path, item.mapKey) : undefined;
                if (item.kind === "aggregate") {
                    return {
                        kind: "aggregate",
                        fn: item.fn ?? "count",
                        ...(ref ? { ref } : {}),
                        as: item.as,
                    };
                }
                return { kind: "column", ref: ref!, ...(item.as ? { as: item.as } : {}) };
            });
        if (request.select.length === 0) delete request.select;
    }
    if (form.mode === "aggregate" && form.groupBy.length) {
        request.groupBy = form.groupBy.map((item) => toRef(item.path, item.mapKey));
    }
    if (form.orderBy.length) {
        request.orderBy = form.orderBy.map((item): OrderKey => {
            const [kind, ...rest] = item.target.split(":");
            const target = rest.join(":");
            const key: OrderKey =
                kind === "alias"
                    ? { alias: target, direction: item.direction }
                    : { ref: toRef(target, item.mapKey), direction: item.direction };
            if (item.nulls) key.nulls = item.nulls;
            return key;
        });
    }
    let where = groupToPredicate(form.where, columns, "where", errors);
    if (form.timeRange) {
        const entry = columns.get(form.timeColumn || defaultTimeColumnOf(columns));
        if (!entry || !isTimeColumn(entry)) {
            errors.push({
                path: "where",
                message: "This table has no time column for a time range.",
            });
        } else {
            const built = timeRangePredicate(form.timeRange, entry, now);
            if (built.error) errors.push({ path: "where", message: built.error });
            else if (built.predicate) {
                where = !where
                    ? built.predicate
                    : where.kind === "and"
                    ? { kind: "and", args: [built.predicate, ...where.args] }
                    : { kind: "and", args: [built.predicate, where] };
            }
        }
    }
    if (where) request.where = where;
    const limitText = form.limit.trim();
    if (limitText !== "") {
        if (/^\d+$/.test(limitText)) request.limit = parseInt(limitText, 10);
        else errors.push({ path: "limit", message: "The limit is a whole number." });
    }
    form.select.forEach((item, index) => {
        if (item.kind === "aggregate" && !ALIAS_PATTERN.test(item.as)) {
            errors.push({
                path: `select.${index}.as`,
                message:
                    "Name each aggregate with lower case letters, digits and underscores, starting with a letter.",
            });
        }
    });
    const issues = errors.length ? errors : validateQuery(request, tables);
    return { request, issues };
}

// ---------------------------------------------------------------------------------------------
// Request to form
// ---------------------------------------------------------------------------------------------

function predicateToNode(node: Predicate, columns: Map<string, ColumnPath>): FormNode {
    if ("args" in node) {
        return {
            id: newId(),
            type: "group",
            op: node.kind,
            children: node.args.map((arg) => predicateToNode(arg, columns)),
        };
    }
    if (node.kind === "not") {
        const arg = node.arg;
        const children =
            arg.kind === "or"
                ? arg.args.map((a) => predicateToNode(a, columns))
                : [predicateToNode(arg, columns)];
        return { id: newId(), type: "group", op: "not", children };
    }
    const { path, mapKey } = fromRef(node.ref);
    const leaf: FormLeaf = {
        id: newId(),
        type: "leaf",
        kind: node.kind,
        path,
        mapKey,
        op: "eq",
        text: "",
        text2: "",
        negate: false,
    };
    switch (node.kind) {
        case "cmp":
            leaf.op = node.op;
            leaf.text = literalToText(node.literal);
            break;
        case "text":
            leaf.op = node.op;
            leaf.text = node.literal;
            break;
        case "arrayContains":
            leaf.text = literalToText(node.literal);
            break;
        case "in":
            leaf.text = node.literals.map(literalToText).join("\n");
            leaf.negate = node.negate === true;
            break;
        case "between":
            leaf.text = literalToText(node.literals[0]);
            leaf.text2 = literalToText(node.literals[1]);
            break;
        case "timeRange":
            leaf.text = literalToText(node.from);
            leaf.text2 = literalToText(node.to);
            break;
        case "null":
            leaf.negate = node.negate === true;
            break;
    }
    return leaf;
}

/** The form for a request (the advanced panel and a history entry restore through this). */
export function requestToForm(
    request: DataCatalogQueryRequest,
    tables: DataCatalogSchemaTable[]
): FormState {
    const columns = columnMap(tables.find((t) => t.table === request.table));
    const where = emptyGroup();
    let rest: Predicate | undefined = request.where;
    let timeRange: TimeRangeValue | null = null;
    let timeColumn = "";
    const takeTimeRange = (candidate: Predicate | undefined): boolean => {
        if (!candidate || candidate.kind !== "timeRange") return false;
        const path = fromRef(candidate.ref).path;
        const entry = columns.get(path);
        if (!entry || !isTimeColumn(entry) || candidate.ref.mapKey) return false;
        const value = literalsToPickerValue(candidate.from, candidate.to);
        if (!value) return false;
        timeRange = value;
        timeColumn = path;
        return true;
    };
    if (rest && takeTimeRange(rest)) {
        rest = undefined;
    } else if (rest && rest.kind === "and") {
        const index = rest.args.findIndex((arg) => arg.kind === "timeRange" && takeTimeRange(arg));
        if (index >= 0) {
            const remaining = rest.args.filter((_, i) => i !== index);
            rest =
                remaining.length === 0
                    ? undefined
                    : remaining.length === 1
                    ? remaining[0]
                    : { kind: "and", args: remaining };
        }
    }
    if (rest) {
        const node = predicateToNode(rest, columns);
        if (node.type === "group" && (node.op === "and" || node.op === "or")) {
            where.op = node.op;
            where.children = node.children;
        } else where.children = [node];
    }
    const mode = request.mode ?? "rows";
    return {
        table: request.table,
        mode,
        select: (request.select ?? []).map((item) => {
            const base = item.ref ? fromRef(item.ref) : { path: "", mapKey: "" };
            return item.kind === "aggregate"
                ? {
                      id: newId(),
                      kind: "aggregate" as const,
                      fn: item.fn,
                      path: base.path,
                      mapKey: base.mapKey,
                      as: item.as,
                  }
                : {
                      id: newId(),
                      kind: "column" as const,
                      path: base.path,
                      mapKey: base.mapKey,
                      as: item.as ?? "",
                  };
        }),
        where,
        groupBy: (request.groupBy ?? []).map((ref) => ({ id: newId(), ...fromRef(ref) })),
        orderBy: (request.orderBy ?? []).map((key) => ({
            id: newId(),
            target:
                key.alias !== undefined ? `alias:${key.alias}` : `column:${fromRef(key.ref!).path}`,
            mapKey: key.ref ? fromRef(key.ref).mapKey : "",
            direction: key.direction,
            nulls: key.nulls ?? "",
        })),
        limit: String(
            request.limit ?? (mode === "files" ? DSL_BOUNDS.maxFilesLimit : DSL_BOUNDS.defaultLimit)
        ),
        timeRange,
        timeColumn,
    };
}

/** The deepest nesting of groups in a form, counting the root group as 1. */
export function groupDepth(group: FormGroup): number {
    return 1 + Math.max(0, ...group.children.map((c) => (c.type === "group" ? groupDepth(c) : 0)));
}
