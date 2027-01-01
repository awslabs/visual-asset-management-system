/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { useEffect, useMemo, useRef, useState, useId } from "react";
import { colorBorderDividerDefault } from "@cloudscape-design/design-tokens";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Checkbox from "@cloudscape-design/components/checkbox";
import DateRangePicker from "@cloudscape-design/components/date-range-picker";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import Multiselect from "@cloudscape-design/components/multiselect";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Textarea from "@cloudscape-design/components/textarea";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { routeDisabledReason } from "../../features/orchestration/permissions/routeDisabledReason";
import type { DataCatalogSchemaTable } from "./api/assetDataCatalogAPIService";
import {
    ASSET_QUERY_DENIED_MESSAGE,
    DATABASE_QUERY_DENIED_MESSAGE,
    DATA_CATALOG_API_ROUTES,
    NOT_DISTRIBUTABLE_MESSAGE,
} from "./constants";
import type { DataCatalogScope } from "./DataCatalogPanel";
import { holdingSentence, tableOptionLabel } from "./assetCoverage";
import { renderDslPreview } from "./dslPreview";
import {
    TIME_RANGE_PICKER_STRINGS,
    TIME_RANGE_RELATIVE_OPTIONS,
    defaultTimeColumnPath,
    timeColumnsOf,
    timeRangeBounds,
} from "./timeRange";
import {
    DSL_BOUNDS,
    DslSerializationError,
    allowedCmpOps,
    allowedPredicateKinds,
    columnPaths,
    isNumericType,
    parseQueryJson,
    toRequestBody,
    withFileIndex,
} from "./dslTypes";
import type {
    ColumnPath,
    ColumnType,
    DataCatalogQueryRequest,
    DslIssue,
    PredicateKind,
} from "./dslTypes";
import {
    columnMap,
    emptyForm,
    emptyGroup,
    formToRequest,
    newId,
    newLeaf,
    parseLiteralText,
    requestToForm,
    typeOfPath,
} from "./queryForm";
import type {
    AggregateFn,
    FormGroup,
    FormLeaf,
    FormMode,
    FormNode,
    FormProjection,
    FormState,
} from "./queryForm";

/** Where in the form an issue's request path points, in words. */
export function issueLocation(path: string): string {
    const parts = path.split(".");
    const index = (at: number) => Number(parts[at]) + 1;
    switch (parts[0]) {
        case "select":
            return parts[1] === undefined ? "Columns" : `Column ${index(1)}`;
        case "groupBy":
            return "Group by";
        case "orderBy":
            return parts[1] === undefined ? "Order" : `Order ${index(1)}`;
        case "limit":
            return "Limit";
        case "table":
            return "Table";
        case "where": {
            const args = parts.filter(
                (part, at) => at > 0 && /^\d+$/.test(part) && parts[at - 1] === "args"
            );
            return args.length
                ? `Condition ${args.map((a) => Number(a) + 1).join(" > ")}`
                : "Conditions";
        }
        default:
            return "Request";
    }
}

const issueText = (issue: DslIssue): string => `${issueLocation(issue.path)}: ${issue.message}`;

export const BUILDING_NOTICE = "The catalog is building, so results may be incomplete.";

const MODE_OPTIONS = [
    { value: "rows", label: "Rows" },
    { value: "aggregate", label: "Summary" },
    { value: "files", label: "Files" },
];
const GROUP_OPTIONS = [
    { value: "and", label: "All of these" },
    { value: "or", label: "Any of these" },
    { value: "not", label: "None of these" },
];
const KIND_LABELS: Record<PredicateKind, string> = {
    cmp: "compares",
    in: "is one of",
    between: "is between",
    null: "is empty",
    text: "text matches",
    arrayContains: "list contains",
    timeRange: "is in time range",
    and: "all",
    or: "any",
    not: "not",
};
const CMP_LABELS: Record<string, string> = {
    eq: "equals",
    ne: "does not equal",
    lt: "is less than",
    le: "is at most",
    gt: "is greater than",
    ge: "is at least",
};
const TEXT_LABELS: Record<string, string> = {
    startsWith: "starts with",
    contains: "contains",
    endsWith: "ends with",
};
const AGGREGATE_OPTIONS: { value: AggregateFn; label: string }[] = [
    { value: "count", label: "Count" },
    { value: "countDistinct", label: "Count distinct (approximate)" },
    { value: "sum", label: "Sum" },
    { value: "min", label: "Minimum" },
    { value: "max", label: "Maximum" },
    { value: "avg", label: "Average" },
];

const opt = (value: string, label: string) => ({ value, label });

/** True when the effective column type is a map with string keys, which can take a map key. */
const isStringKeyMap = (type?: ColumnType): boolean =>
    type?.kind === "map" && type.key.kind === "primitive" && type.key.name === "string";

interface BuilderProps {
    scope: DataCatalogScope;
    tables: DataCatalogSchemaTable[];
    /** The table the form queries; the explorer and the form both change it. */
    table: string;
    onTableChange: (table: string) => void;
    onSubmit: (request: DataCatalogQueryRequest) => void;
    /** The catalog status of an asset; `building` shows the notice. */
    catalogStatus?: string;
    /** A query is starting or running, so Run waits. */
    running?: boolean;
    /** Set to load a request into the form (a history entry); a new `key` loads again. */
    restore?: { key: number; request: DataCatalogQueryRequest };
    /** A control shown beside the table select (the panel's recent-queries menu). */
    headerActions?: React.ReactNode;
    /** A reason from the host that greys Run (the database page's asset filter is too long). */
    runBlockedReason?: string;
}

export default function QueryBuilder({
    scope,
    tables: tablesProp,
    table,
    onTableChange,
    onSubmit,
    catalogStatus,
    running,
    restore,
    headerActions,
    runBlockedReason,
}: BuilderProps): JSX.Element {
    const tables = useMemo(() => withFileIndex(tablesProp), [tablesProp]);
    const { loading, failed, can } = useAllowedRoutes({
        databaseId: scope.databaseId,
        assetId: scope.kind === "asset" ? scope.assetId : undefined,
    });
    const [form, setForm] = useState<FormState>(() => emptyForm(table));
    const [touched, setTouched] = useState(false);
    const [jsonOverride, setJsonOverride] = useState<string | null>(null);
    const [jsonIssues, setJsonIssues] = useState<DslIssue[]>([]);
    const [advancedOpen, setAdvancedOpen] = useState(false);
    const runReasonId = useId();

    const update = (next: FormState) => {
        setJsonOverride(null);
        setJsonIssues([]);
        setTouched(true);
        setForm(next);
    };

    // The explorer chose another table.
    useEffect(() => {
        if (form.table !== table) {
            setForm(emptyForm(table));
            setJsonOverride(null);
            setJsonIssues([]);
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [table]);

    // A history entry was chosen.
    const restoredKey = useRef<number | undefined>(undefined);
    useEffect(() => {
        if (!restore || restoredKey.current === restore.key) return;
        restoredKey.current = restore.key;
        setForm(requestToForm(restore.request, tables));
        setTouched(true);
        if (restore.request.mode && restore.request.mode !== "rows") setAdvancedOpen(true);
        setJsonOverride(null);
        setJsonIssues([]);
        onTableChange(restore.request.table);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [restore]);

    const currentTable = tables.find((t) => t.table === form.table);
    const columns = useMemo(() => columnMap(currentTable), [currentTable]);
    const columnList = useMemo(() => columnPaths(currentTable), [currentTable]);
    const timeColumns = useMemo(() => timeColumnsOf(currentTable), [currentTable]);
    const timeColumn = form.timeColumn || defaultTimeColumnPath(timeColumns);
    const { request, issues } = useMemo(() => formToRequest(form, tables), [form, tables]);

    let formJson = "";
    let serializationIssue: DslIssue | undefined;
    try {
        formJson = JSON.stringify(toRequestBody(request), null, 2);
    } catch (error) {
        if (error instanceof DslSerializationError) {
            serializationIssue = { path: "$", message: error.message };
        } else throw error;
    }
    const allIssues = [
        ...issues,
        ...(serializationIssue ? [serializationIssue] : []),
        ...jsonIssues,
    ];

    const timeRangeError = issues.find((issue) => issue.path === "where")?.message;
    const isAsset = scope.kind === "asset";
    const permissionReason = routeDisabledReason(
        loading,
        failed,
        can(
            "POST",
            isAsset ? DATA_CATALOG_API_ROUTES.assetQueries : DATA_CATALOG_API_ROUTES.databaseQueries
        ),
        isAsset ? ASSET_QUERY_DENIED_MESSAGE : DATABASE_QUERY_DENIED_MESSAGE
    );
    const notDistributableReason =
        scope.kind === "asset" && scope.isDistributable === false
            ? NOT_DISTRIBUTABLE_MESSAGE
            : undefined;
    const runReason =
        permissionReason ??
        notDistributableReason ??
        (running ? "A query is already running." : undefined) ??
        runBlockedReason ??
        (allIssues.length > 0 ? issueText(allIssues[0]) : undefined);

    const columnOptions = columnList.map((entry) => ({
        value: entry.path,
        label: entry.path,
        description: entry.typeText,
    }));

    const onJsonChange = (text: string) => {
        setJsonOverride(text);
        const parsed = parseQueryJson(text);
        setJsonIssues(parsed.issues);
        if (parsed.request) {
            const known = tables.find((t) => t.table === parsed.request!.table);
            const next = requestToForm(parsed.request, tables);
            setForm(next);
            if (known && parsed.request.table !== table) onTableChange(parsed.request.table);
            setTouched(true);
        }
    };

    const setMode = (mode: FormMode) => {
        const keepsSelect =
            mode !== "files" &&
            (mode === form.mode || form.select.every((s) => s.kind === "column"));
        update({
            ...form,
            mode,
            select: mode === "files" ? [] : keepsSelect ? form.select : [],
            groupBy: mode === "aggregate" ? form.groupBy : [],
            orderBy: [],
            limit:
                mode === "files" && form.limit === String(DSL_BOUNDS.defaultLimit)
                    ? String(DSL_BOUNDS.maxFilesLimit)
                    : mode !== "files" && form.limit === String(DSL_BOUNDS.maxFilesLimit)
                    ? String(DSL_BOUNDS.defaultLimit)
                    : form.limit,
        });
    };

    const rowSelected = form.select.filter((s) => s.kind === "column").map((s) => s.path);
    const orderTargets = [
        ...(form.mode === "aggregate"
            ? form.select
                  .filter((s) => s.as)
                  .map((s) => opt(`alias:${s.as}`, `${s.as} (result name)`))
            : []),
        ...(form.mode === "files"
            ? ["database_id", "asset_id", "relative_key", "version_id"]
                  .filter((name) => columns.has(name))
                  .map((name) => opt(`column:${name}`, name))
            : columnList
                  .filter(
                      (c) =>
                          form.mode !== "aggregate" || form.groupBy.some((g) => g.path === c.path)
                  )
                  .map((c) => opt(`column:${c.path}`, c.path))),
    ];

    const updateProjection = (id: string, patch: Partial<FormProjection>) =>
        update({ ...form, select: form.select.map((s) => (s.id === id ? { ...s, ...patch } : s)) });

    return (
        <SpaceBetween size="m">
            {catalogStatus === "building" && (
                <Alert type="info" statusIconAriaLabel="Info">
                    {BUILDING_NOTICE}
                </Alert>
            )}
            <SpaceBetween size="s" direction="horizontal">
                <FormField
                    label="Table"
                    description={
                        scope.kind === "database"
                            ? holdingSentence(
                                  currentTable?.assetCount,
                                  currentTable?.assetCountTruncated
                              )
                            : undefined
                    }
                >
                    <Select
                        selectedOption={form.table ? opt(form.table, form.table) : null}
                        filteringType="auto"
                        ariaLabel="Table"
                        options={tables.map((t) => ({
                            value: t.table,
                            label:
                                scope.kind === "database"
                                    ? tableOptionLabel(t.table, t.assetCount, t.assetCountTruncated)
                                    : t.table,
                        }))}
                        onChange={({ detail }) => {
                            const value = detail.selectedOption.value as string;
                            onTableChange(value);
                            update(emptyForm(value));
                        }}
                    />
                </FormField>
                {headerActions && <div style={{ alignSelf: "flex-end" }}>{headerActions}</div>}
            </SpaceBetween>

            {timeColumns.length > 0 && (
                <SpaceBetween size="s" direction="horizontal">
                    <FormField
                        label="Time range"
                        description="Dates are in UTC. The end of the range is not included."
                        errorText={timeRangeError}
                    >
                        <DateRangePicker
                            value={form.timeRange ?? null}
                            onChange={({ detail }) => update({ ...form, timeRange: detail.value })}
                            relativeOptions={TIME_RANGE_RELATIVE_OPTIONS}
                            isValidRange={(value) => {
                                if (!value) return { valid: true };
                                const bounds = timeRangeBounds(value, Date.now());
                                return bounds && bounds.start < bounds.end
                                    ? { valid: true }
                                    : {
                                          valid: false,
                                          errorMessage: "The start must be before the end.",
                                      };
                            }}
                            getTimeOffset={() => 0}
                            rangeSelectorMode="default"
                            i18nStrings={TIME_RANGE_PICKER_STRINGS}
                            ariaLabel="Time range of the query"
                            placeholder="All time"
                            data-testid="data-catalog-time-range"
                        />
                    </FormField>
                    {timeColumns.length > 1 && (
                        <FormField label="Time column">
                            <Select
                                selectedOption={opt(timeColumn, timeColumn)}
                                options={timeColumns.map((c) => opt(c.path, c.path))}
                                onChange={({ detail }) =>
                                    update({
                                        ...form,
                                        timeColumn: detail.selectedOption.value as string,
                                    })
                                }
                                ariaLabel="Column the time range filters on"
                                data-testid="data-catalog-time-column"
                            />
                        </FormField>
                    )}
                </SpaceBetween>
            )}

            {form.mode === "rows" && (
                <FormField label="Columns">
                    <Multiselect
                        selectedOptions={columnOptions.filter((o) => rowSelected.includes(o.value))}
                        options={columnOptions}
                        placeholder="Choose columns"
                        keepOpen
                        onChange={({ detail }) => {
                            const chosen = detail.selectedOptions.map((o) => o.value as string);
                            const kept = form.select.filter((s) => chosen.includes(s.path));
                            const added = chosen
                                .filter((path) => !form.select.some((s) => s.path === path))
                                .map(
                                    (path): FormProjection => ({
                                        id: newId(),
                                        kind: "column",
                                        path,
                                        as: "",
                                    })
                                );
                            update({ ...form, select: [...kept, ...added] });
                        }}
                    />
                </FormField>
            )}
            {form.mode === "aggregate" && (
                <SpaceBetween size="xs">
                    <Box variant="awsui-key-label">Columns</Box>
                    {form.select.map((item) => (
                        <SpaceBetween key={item.id} size="xs" direction="horizontal">
                            {item.kind === "aggregate" ? (
                                <>
                                    <Select
                                        ariaLabel="Aggregate function"
                                        selectedOption={
                                            AGGREGATE_OPTIONS.find((o) => o.value === item.fn) ??
                                            null
                                        }
                                        options={AGGREGATE_OPTIONS}
                                        onChange={({ detail }) =>
                                            updateProjection(item.id, {
                                                fn: detail.selectedOption.value as AggregateFn,
                                            })
                                        }
                                    />
                                    <Select
                                        ariaLabel="Aggregate column"
                                        selectedOption={
                                            item.path
                                                ? opt(item.path, item.path)
                                                : opt("", "All rows")
                                        }
                                        options={[opt("", "All rows"), ...columnOptions]}
                                        onChange={({ detail }) =>
                                            updateProjection(item.id, {
                                                path: detail.selectedOption.value as string,
                                            })
                                        }
                                    />
                                    <Input
                                        ariaLabel="Result name"
                                        placeholder="Result name"
                                        value={item.as}
                                        onChange={({ detail }) =>
                                            updateProjection(item.id, { as: detail.value })
                                        }
                                    />
                                </>
                            ) : (
                                <Select
                                    ariaLabel="Grouped column"
                                    selectedOption={item.path ? opt(item.path, item.path) : null}
                                    placeholder="Choose a column"
                                    options={columnOptions}
                                    onChange={({ detail }) => {
                                        const path = detail.selectedOption.value as string;
                                        const groupBy = form.groupBy.some((g) => g.path === path)
                                            ? form.groupBy
                                            : [...form.groupBy, { id: newId(), path }];
                                        update({
                                            ...form,
                                            groupBy,
                                            select: form.select.map((s) =>
                                                s.id === item.id ? { ...s, path } : s
                                            ),
                                        });
                                    }}
                                />
                            )}
                            <Button
                                iconName="close"
                                variant="icon"
                                ariaLabel="Remove column"
                                onClick={() =>
                                    update({
                                        ...form,
                                        select: form.select.filter((s) => s.id !== item.id),
                                    })
                                }
                            />
                        </SpaceBetween>
                    ))}
                    <SpaceBetween size="xs" direction="horizontal">
                        <Button
                            onClick={() =>
                                update({
                                    ...form,
                                    select: [
                                        ...form.select,
                                        {
                                            id: newId(),
                                            kind: "aggregate",
                                            fn: "count",
                                            path: "",
                                            as: "",
                                        },
                                    ],
                                })
                            }
                            disabled={form.select.length >= DSL_BOUNDS.maxProjections}
                        >
                            Add aggregate
                        </Button>
                        <Button
                            onClick={() =>
                                update({
                                    ...form,
                                    select: [
                                        ...form.select,
                                        { id: newId(), kind: "column", path: "", as: "" },
                                    ],
                                })
                            }
                            disabled={form.select.length >= DSL_BOUNDS.maxProjections}
                        >
                            Add grouped column
                        </Button>
                    </SpaceBetween>
                </SpaceBetween>
            )}
            {form.mode === "files" && (
                <Box color="text-body-secondary">
                    Files mode returns the files whose records match the conditions below.
                </Box>
            )}

            <SpaceBetween size="xs">
                <Box variant="awsui-key-label">Conditions</Box>
                <GroupEditor
                    group={form.where}
                    depth={1}
                    isRoot
                    columns={columns}
                    columnOptions={columnOptions}
                    onChange={(where) => update({ ...form, where })}
                    onRemove={() => undefined}
                />
            </SpaceBetween>

            <ExpandableSection
                headerText="Advanced"
                headerDescription="Result type, limit, group by, order, request preview and JSON"
                expanded={advancedOpen}
                onChange={({ detail }) => setAdvancedOpen(detail.expanded)}
                data-testid="data-catalog-advanced"
            >
                <SpaceBetween size="m">
                    <SpaceBetween size="s" direction="horizontal">
                        <FormField label="Result type">
                            <Select
                                selectedOption={
                                    MODE_OPTIONS.find((o) => o.value === form.mode) ?? null
                                }
                                options={MODE_OPTIONS}
                                onChange={({ detail }) =>
                                    setMode(detail.selectedOption.value as FormMode)
                                }
                            />
                        </FormField>
                        <FormField
                            label="Limit"
                            description={`Up to ${
                                form.mode === "files"
                                    ? DSL_BOUNDS.maxFilesLimit.toLocaleString("en-US")
                                    : DSL_BOUNDS.maxLimit.toLocaleString("en-US")
                            } rows.`}
                        >
                            <Input
                                value={form.limit}
                                inputMode="numeric"
                                onChange={({ detail }) => update({ ...form, limit: detail.value })}
                            />
                        </FormField>
                    </SpaceBetween>
                    {form.mode === "aggregate" && (
                        <FormField label="Group by">
                            <Multiselect
                                selectedOptions={columnOptions.filter((o) =>
                                    form.groupBy.some((g) => g.path === o.value)
                                )}
                                options={columnOptions}
                                placeholder="Choose columns to group by"
                                keepOpen
                                onChange={({ detail }) => {
                                    const chosen = detail.selectedOptions.map(
                                        (o) => o.value as string
                                    );
                                    update({
                                        ...form,
                                        groupBy: [
                                            ...form.groupBy.filter((g) => chosen.includes(g.path)),
                                            ...chosen
                                                .filter(
                                                    (path) =>
                                                        !form.groupBy.some((g) => g.path === path)
                                                )
                                                .map((path) => ({ id: newId(), path })),
                                        ],
                                    });
                                }}
                            />
                        </FormField>
                    )}

                    <SpaceBetween size="xs">
                        <Box variant="awsui-key-label">Order</Box>
                        {form.orderBy.map((item) => (
                            <SpaceBetween key={item.id} size="xs" direction="horizontal">
                                <Select
                                    ariaLabel="Order by"
                                    selectedOption={
                                        orderTargets.find((o) => o.value === item.target) ??
                                        opt(item.target, item.target.split(":").slice(1).join(":"))
                                    }
                                    options={orderTargets}
                                    onChange={({ detail }) =>
                                        update({
                                            ...form,
                                            orderBy: form.orderBy.map((o) =>
                                                o.id === item.id
                                                    ? {
                                                          ...o,
                                                          target: detail.selectedOption
                                                              .value as string,
                                                      }
                                                    : o
                                            ),
                                        })
                                    }
                                />
                                <Select
                                    ariaLabel="Direction"
                                    selectedOption={opt(
                                        item.direction,
                                        item.direction === "asc" ? "Ascending" : "Descending"
                                    )}
                                    options={[opt("asc", "Ascending"), opt("desc", "Descending")]}
                                    onChange={({ detail }) =>
                                        update({
                                            ...form,
                                            orderBy: form.orderBy.map((o) =>
                                                o.id === item.id
                                                    ? {
                                                          ...o,
                                                          direction: detail.selectedOption.value as
                                                              | "asc"
                                                              | "desc",
                                                      }
                                                    : o
                                            ),
                                        })
                                    }
                                />
                                <Button
                                    iconName="close"
                                    variant="icon"
                                    ariaLabel="Remove order"
                                    onClick={() =>
                                        update({
                                            ...form,
                                            orderBy: form.orderBy.filter((o) => o.id !== item.id),
                                        })
                                    }
                                />
                            </SpaceBetween>
                        ))}
                        <Button
                            onClick={() =>
                                update({
                                    ...form,
                                    orderBy: [
                                        ...form.orderBy,
                                        {
                                            id: newId(),
                                            target: orderTargets[0]?.value ?? "",
                                            direction: "asc",
                                            nulls: "",
                                        },
                                    ],
                                })
                            }
                            disabled={
                                form.orderBy.length >= DSL_BOUNDS.maxOrderBy ||
                                orderTargets.length === 0
                            }
                        >
                            Add order
                        </Button>
                    </SpaceBetween>

                    <ExpandableSection headerText="Request preview">
                        <pre
                            data-testid="data-catalog-dsl-preview"
                            style={{ whiteSpace: "pre-wrap", wordBreak: "break-word", margin: 0 }}
                        >
                            {renderDslPreview(request)}
                        </pre>
                    </ExpandableSection>

                    <ExpandableSection headerText="Advanced (JSON)">
                        <FormField
                            label="Request"
                            description="The request the builder sends. Edit it here, and the form follows."
                            errorText={
                                jsonIssues.length
                                    ? jsonIssues.map((i) => i.message).join(" ")
                                    : undefined
                            }
                        >
                            <Textarea
                                rows={12}
                                value={jsonOverride ?? formJson}
                                spellcheck={false}
                                onChange={({ detail }) => onJsonChange(detail.value)}
                            />
                        </FormField>
                    </ExpandableSection>
                </SpaceBetween>
            </ExpandableSection>

            {touched && allIssues.length > 0 && (
                <Box color="text-status-error" data-testid="data-catalog-query-issues">
                    <ul style={{ margin: 0, paddingLeft: "20px" }}>
                        {allIssues.slice(0, 5).map((issue, index) => (
                            <li key={`${issue.path}-${index}`}>{issueText(issue)}</li>
                        ))}
                    </ul>
                </Box>
            )}

            <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                <Button
                    variant="primary"
                    onClick={() => onSubmit(formToRequest(form, tables, Date.now()).request)}
                    disabled={runReason !== undefined}
                    disabledReason={runReason}
                    ariaDescribedby={runReason !== undefined && !running ? runReasonId : undefined}
                >
                    Run
                </Button>
                {/* The reason Run is greyed, in view as well as in the button's tooltip; the button
                    names it as its description for a screen reader. */}
                {runReason !== undefined && !running && (
                    <Box color="text-body-secondary" data-testid="data-catalog-run-reason">
                        <span id={runReasonId}>{runReason}</span>
                    </Box>
                )}
            </SpaceBetween>
        </SpaceBetween>
    );
}

// ---------------------------------------------------------------------------------------------
// The condition tree
// ---------------------------------------------------------------------------------------------

interface GroupEditorProps {
    group: FormGroup;
    depth: number;
    isRoot?: boolean;
    columns: Map<string, ColumnPath>;
    columnOptions: { value: string; label: string; description: string }[];
    onChange: (group: FormGroup) => void;
    onRemove: () => void;
}

function GroupEditor({
    group,
    depth,
    isRoot,
    columns,
    columnOptions,
    onChange,
    onRemove,
}: GroupEditorProps) {
    const setChild = (id: string, next: FormNode) =>
        onChange({ ...group, children: group.children.map((c) => (c.id === id ? next : c)) });
    const removeChild = (id: string) =>
        onChange({ ...group, children: group.children.filter((c) => c.id !== id) });
    const firstColumn = columnOptions[0]?.value ?? "";
    const addCondition = () =>
        onChange({
            ...group,
            children: [...group.children, newLeaf(firstColumn, typeOfPath(columns, firstColumn))],
        });
    const addGroup = () => onChange({ ...group, children: [...group.children, emptyGroup()] });
    // "None of these" with two or more conditions is sent as not(or(...)), one level deeper.
    const childDepth = depth + (group.op === "not" ? 2 : 1);
    return (
        <div
            style={
                isRoot
                    ? undefined
                    : {
                          borderLeft: `2px solid ${colorBorderDividerDefault}`,
                          paddingLeft: "12px",
                      }
            }
            data-testid="data-catalog-condition-group"
        >
            <SpaceBetween size="xs">
                <SpaceBetween size="xs" direction="horizontal">
                    <Select
                        ariaLabel="Group type"
                        selectedOption={GROUP_OPTIONS.find((o) => o.value === group.op) ?? null}
                        options={GROUP_OPTIONS}
                        onChange={({ detail }) =>
                            onChange({
                                ...group,
                                op: detail.selectedOption.value as FormGroup["op"],
                            })
                        }
                    />
                    <Button
                        onClick={addCondition}
                        disabled={!firstColumn || childDepth > DSL_BOUNDS.maxDepth}
                    >
                        Add condition
                    </Button>
                    <Button onClick={addGroup} disabled={childDepth >= DSL_BOUNDS.maxDepth}>
                        Add group
                    </Button>
                    {!isRoot && (
                        <Button
                            iconName="close"
                            variant="icon"
                            ariaLabel="Remove group"
                            onClick={onRemove}
                        />
                    )}
                </SpaceBetween>
                {group.children.length > 0 && childDepth > DSL_BOUNDS.maxDepth && (
                    <Box color="text-status-error" data-testid="data-catalog-depth-error">
                        {`These conditions nest more than ${DSL_BOUNDS.maxDepth} levels deep. Remove a group, or change this group's type.`}
                    </Box>
                )}
                {group.children.map((child) =>
                    child.type === "group" ? (
                        <GroupEditor
                            key={child.id}
                            group={child}
                            depth={childDepth}
                            columns={columns}
                            columnOptions={columnOptions}
                            onChange={(next) => setChild(child.id, next)}
                            onRemove={() => removeChild(child.id)}
                        />
                    ) : (
                        <LeafEditor
                            key={child.id}
                            leaf={child}
                            columns={columns}
                            columnOptions={columnOptions}
                            onChange={(next) => setChild(child.id, next)}
                            onRemove={() => removeChild(child.id)}
                        />
                    )
                )}
            </SpaceBetween>
        </div>
    );
}

interface LeafEditorProps {
    leaf: FormLeaf;
    columns: Map<string, ColumnPath>;
    columnOptions: { value: string; label: string; description: string }[];
    onChange: (leaf: FormLeaf) => void;
    onRemove: () => void;
}

function LeafEditor({ leaf, columns, columnOptions, onChange, onRemove }: LeafEditorProps) {
    const column = columns.get(leaf.path);
    const type = typeOfPath(columns, leaf.path, leaf.mapKey);
    const takesMapKey = isStringKeyMap(column?.type);
    const kinds: PredicateKind[] = type ? allowedPredicateKinds(type) : ["null"];
    // timeRange is offered only in the advanced panel; a request that already holds one keeps it.
    const offered = kinds.filter((k) => k !== "timeRange" || leaf.kind === "timeRange");
    const set = (patch: Partial<FormLeaf>) => onChange({ ...leaf, ...patch });

    const valueError = (text: string, valueType: ColumnType | undefined): string | undefined =>
        text === "" || !valueType ? undefined : parseLiteralText(text, valueType).error;
    const literalType =
        leaf.kind === "arrayContains" && type?.kind === "array" ? type.element : type;

    const isBoolean = literalType?.kind === "primitive" && literalType.name === "boolean";
    const placeholder =
        literalType?.kind === "primitive" && literalType.name === "date"
            ? "YYYY-MM-DD"
            : literalType?.kind === "primitive" && literalType.name === "timestamp"
            ? "2024-10-27T03:33:20.123Z"
            : literalType && isNumericType(literalType)
            ? "Number"
            : "Value";

    const valueInput = (text: string, key: "text" | "text2", label: string) =>
        isBoolean ? (
            <Select
                ariaLabel={label}
                selectedOption={text ? opt(text, text) : null}
                placeholder="true or false"
                options={[opt("true", "true"), opt("false", "false")]}
                onChange={({ detail }) =>
                    set({ [key]: detail.selectedOption.value as string } as Partial<FormLeaf>)
                }
            />
        ) : (
            <FormField errorText={valueError(text, literalType)}>
                <Input
                    ariaLabel={label}
                    placeholder={placeholder}
                    value={text}
                    onChange={({ detail }) => set({ [key]: detail.value } as Partial<FormLeaf>)}
                />
            </FormField>
        );

    return (
        <SpaceBetween size="xs" direction="horizontal" alignItems="start">
            <Select
                ariaLabel="Column"
                selectedOption={leaf.path ? opt(leaf.path, leaf.path) : null}
                placeholder="Choose a column"
                options={columnOptions}
                onChange={({ detail }) => {
                    const path = detail.selectedOption.value as string;
                    const nextType = typeOfPath(columns, path);
                    const nextKinds = nextType
                        ? allowedPredicateKinds(nextType)
                        : ["null" as PredicateKind];
                    set({
                        path,
                        mapKey: "",
                        kind: nextKinds.includes(leaf.kind) ? leaf.kind : nextKinds[0] ?? "null",
                        text: "",
                        text2: "",
                    });
                }}
            />
            {takesMapKey && (
                <Input
                    ariaLabel="Map key"
                    placeholder="Map key"
                    value={leaf.mapKey}
                    onChange={({ detail }) => set({ mapKey: detail.value })}
                />
            )}
            <Select
                ariaLabel="Condition"
                selectedOption={opt(leaf.kind, KIND_LABELS[leaf.kind] ?? leaf.kind)}
                options={offered.map((k) => opt(k, KIND_LABELS[k]))}
                onChange={({ detail }) =>
                    set({ kind: detail.selectedOption.value as PredicateKind })
                }
            />
            {leaf.kind === "cmp" && type && (
                <Select
                    ariaLabel="Comparison"
                    selectedOption={opt(leaf.op, CMP_LABELS[leaf.op] ?? leaf.op)}
                    options={allowedCmpOps(type).map((op) => opt(op, CMP_LABELS[op]))}
                    onChange={({ detail }) => set({ op: detail.selectedOption.value as string })}
                />
            )}
            {leaf.kind === "text" && (
                <Select
                    ariaLabel="Text comparison"
                    selectedOption={opt(
                        TEXT_LABELS[leaf.op] ? leaf.op : "startsWith",
                        TEXT_LABELS[leaf.op] ?? TEXT_LABELS.startsWith
                    )}
                    options={Object.entries(TEXT_LABELS).map(([value, label]) => opt(value, label))}
                    onChange={({ detail }) => set({ op: detail.selectedOption.value as string })}
                />
            )}
            {(leaf.kind === "cmp" || leaf.kind === "arrayContains" || leaf.kind === "text") &&
                (leaf.kind === "text" ? (
                    <Input
                        ariaLabel="Value"
                        placeholder="Text"
                        value={leaf.text}
                        onChange={({ detail }) => set({ text: detail.value })}
                    />
                ) : (
                    valueInput(leaf.text, "text", "Value")
                ))}
            {(leaf.kind === "between" || leaf.kind === "timeRange") && (
                <>
                    {valueInput(leaf.text, "text", "From")}
                    {valueInput(leaf.text2, "text2", "To")}
                </>
            )}
            {leaf.kind === "in" && (
                <FormField
                    errorText={leaf.text
                        .split("\n")
                        .map((line) => valueError(line, literalType))
                        .find(Boolean)}
                >
                    <Textarea
                        ariaLabel="Values, one per line"
                        placeholder="One value per line"
                        rows={3}
                        value={leaf.text}
                        onChange={({ detail }) => set({ text: detail.value })}
                    />
                </FormField>
            )}
            {(leaf.kind === "in" || leaf.kind === "null") && (
                <Checkbox
                    checked={leaf.negate}
                    onChange={({ detail }) => set({ negate: detail.checked })}
                >
                    Not
                </Checkbox>
            )}
            <Button
                iconName="close"
                variant="icon"
                ariaLabel="Remove condition"
                onClick={onRemove}
            />
        </SpaceBetween>
    );
}
