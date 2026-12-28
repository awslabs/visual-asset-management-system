/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { ASSET_QUERY_DENIED_MESSAGE, DATA_CATALOG_API_ROUTES } from "./constants";
import { toRequestBody } from "./dslTypes";
import QueryBuilder, { issueLocation } from "./QueryBuilder";
import type { DataCatalogQueryRequest } from "./dslTypes";

jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: jest.fn(),
}));
const mockRoutes = useAllowedRoutes as jest.Mock;

const tables = [
    {
        table: "telemetry",
        source: "csv",
        columns: [
            { name: "ts", type: "bigint" },
            { name: "name", type: "string" },
            { name: "ok", type: "boolean" },
            { name: "blob", type: "binary" },
        ],
    },
];
const assetScope = {
    kind: "asset",
    databaseId: "db1",
    assetId: "a1",
    catalogStatus: "ready",
} as const;
const databaseScope = { kind: "database", databaseId: "db1" } as const;

const allow = (denied?: { method: string; path: string }, extra: Record<string, unknown> = {}) =>
    mockRoutes.mockReturnValue({
        loading: false,
        failed: false,
        can: (method: string, path: string) =>
            !(denied && denied.method === method && denied.path === path),
        ...extra,
    });

type Wrapper = ReturnType<typeof createWrapper>;

const setup = (props: Record<string, unknown> = {}) => {
    const onSubmit = jest.fn();
    const onTableChange = jest.fn();
    const utils = render(
        <QueryBuilder
            scope={assetScope}
            tables={tables}
            table="telemetry"
            onTableChange={onTableChange}
            onSubmit={onSubmit}
            {...(props as object)}
        />
    );
    const wrapper = createWrapper(utils.container.parentElement as HTMLElement);
    return { ...utils, wrapper, onSubmit, onTableChange };
};

const labelOf = (select: ReturnType<Wrapper["findAllSelects"]>[number]): string => {
    const ids = select.findTrigger().getElement().getAttribute("aria-labelledby")?.split(" ") ?? [];
    return document.getElementById(ids[0])?.textContent ?? "";
};
const selectByLabel = (wrapper: Wrapper, ariaLabel: string) =>
    wrapper.findAllSelects().filter((s) => labelOf(s) === ariaLabel)[0];
const isDisabled = (element: HTMLElement) =>
    element.hasAttribute("disabled") || element.getAttribute("aria-disabled") === "true";

const choose = (wrapper: Wrapper, ariaLabel: string, label: string) => {
    const select = selectByLabel(wrapper, ariaLabel);
    expect(select).toBeTruthy();
    act(() => select.openDropdown());
    const options = select.findDropdown().findOptions();
    const position = options.findIndex((o) => o.getElement().textContent?.startsWith(label));
    expect(position).toBeGreaterThanOrEqual(0);
    act(() => select.selectOption(position + 1));
};
const optionLabels = (wrapper: Wrapper, ariaLabel: string): string[] => {
    const select = selectByLabel(wrapper, ariaLabel);
    act(() => select.openDropdown());
    const labels = select
        .findDropdown()
        .findOptions()
        .map((o) => o.getElement().textContent ?? "");
    act(() => select.closeDropdown());
    return labels;
};
const pickColumns = (wrapper: Wrapper, ...names: string[]) => {
    const multi = wrapper.findMultiselect()!;
    act(() => multi.openDropdown());
    names.forEach((name) => {
        const options = multi.findDropdown().findOptions();
        const position = options.findIndex((o) => o.getElement().textContent?.startsWith(name));
        act(() => multi.selectOption(position + 1));
    });
    act(() => multi.closeDropdown());
};
const run = () => screen.getByRole("button", { name: "Run" });

beforeEach(() => {
    jest.clearAllMocks();
    allow();
});

describe("table select and Run reason (accessibility)", () => {
    test("the table select filters its options and is labelled", () => {
        const many = Array.from({ length: 30 }, (_, n) => ({
            ...tables[0],
            table: `topic_${String(n).padStart(2, "0")}`,
        }));
        const { wrapper } = setup({ tables: many, table: "topic_00" });
        const select = wrapper.findAllSelects()[0];
        select.openDropdown();
        expect(select.findFilteringInput()).toBeTruthy();
        const ids =
            select.findTrigger().getElement().getAttribute("aria-labelledby")?.split(" ") ?? [];
        expect(ids.map((id) => document.getElementById(id)?.textContent)).toContain("Table");
    });

    test("a greyed Run names its reason through aria-describedby", () => {
        allow({ method: "POST", path: DATA_CATALOG_API_ROUTES.assetQueries });
        const { wrapper } = setup();
        pickColumns(wrapper, "ts");
        const describedBy = run().getAttribute("aria-describedby") ?? "";
        expect(describedBy).not.toBe("");
        const reason = document.getElementById(describedBy.split(" ")[0]);
        expect(reason?.textContent).toBe(ASSET_QUERY_DENIED_MESSAGE);
    });
});

describe("logical tables at database scope", () => {
    test("the table field says how many readable assets hold the table", () => {
        const { container } = setup({
            scope: databaseScope,
            tables: [{ ...tables[0], assetCount: 4 }],
        });
        expect(container.textContent).toContain("4 assets you may read hold this table.");
    });

    test("the database table select names each logical table with its holder count", () => {
        const { wrapper } = setup({
            scope: databaseScope,
            tables: [{ ...tables[0], assetCount: 42, assetCountTruncated: true }],
        });
        const select = wrapper.findAllSelects()[0];
        select.openDropdown();
        const labels = select
            .findDropdown()
            .findOptions()
            .map((o) => o.getElement().textContent);
        expect(labels).toContain("telemetry (at least 42 assets)");
        expect(labels).toContain("file_index");
    });

    test("an asset scope shows no holding sentence", () => {
        const { container } = setup({ tables: [{ ...tables[0], assetCount: 4 }] });
        expect(container.textContent).not.toContain("you may read hold this table");
    });
});

describe("QueryBuilder", () => {
    test("emits DSL only, never a SQL string", () => {
        const { wrapper, onSubmit } = setup();
        pickColumns(wrapper, "ts", "name");
        fireEvent.click(run());
        expect(onSubmit).toHaveBeenCalledTimes(1);
        const request = onSubmit.mock.calls[0][0] as DataCatalogQueryRequest;
        const allowed = ["table", "select", "where", "groupBy", "orderBy", "limit", "mode"];
        expect(Object.keys(request).every((key) => allowed.includes(key))).toBe(true);
        expect(JSON.stringify(toRequestBody(request))).not.toMatch(/SELECT/);
        expect(request).toMatchObject({ table: "telemetry", mode: "rows", limit: 1000 });
        expect(request.select).toHaveLength(2);
    });

    test("offers predicate kinds per column type", () => {
        const { wrapper } = setup();
        fireEvent.click(screen.getByRole("button", { name: "Add condition" }));
        choose(wrapper, "Column", "ok");
        expect(optionLabels(wrapper, "Condition")).toEqual(["compares", "is empty"]);
        choose(wrapper, "Column", "name");
        expect(optionLabels(wrapper, "Condition")).toEqual([
            "compares",
            "is one of",
            "is between",
            "is empty",
            "text matches",
        ]);
        choose(wrapper, "Column", "blob");
        expect(optionLabels(wrapper, "Condition")).toEqual(["is empty"]);
    });

    test("an integer literal typed above 2^53 is submitted as a bigint", () => {
        const { wrapper, onSubmit } = setup();
        pickColumns(wrapper, "ts");
        fireEvent.click(screen.getByRole("button", { name: "Add condition" }));
        choose(wrapper, "Column", "ts");
        fireEvent.change(screen.getByLabelText("Value"), {
            target: { value: "1730000000123456789" },
        });
        fireEvent.click(run());
        const request = onSubmit.mock.calls[0][0] as DataCatalogQueryRequest;
        expect((request.where as any).literal).toBe(1730000000123456789n);
        expect(JSON.stringify(toRequestBody(request))).toContain('"literal":1730000000123456789');
    });

    test("a non-integer text for an integer column blocks Run and says why", () => {
        const { wrapper } = setup();
        pickColumns(wrapper, "ts");
        fireEvent.click(screen.getByRole("button", { name: "Add condition" }));
        choose(wrapper, "Column", "ts");
        fireEvent.change(screen.getByLabelText("Value"), { target: { value: "12.5" } });
        expect(screen.getAllByText("Enter a whole number.").length).toBeGreaterThan(0);
        expect(isDisabled(run())).toBe(true);
    });

    test("disables Add group at the deepest level", () => {
        const leaf = { kind: "cmp", ref: { column: "ts" }, op: "eq", literal: 1n };
        const wrap = (inner: any, levels: number) => {
            let node = inner;
            for (let i = 0; i < levels; i++) {
                node = { kind: "and", args: [node, { kind: "null", ref: { column: "ts" } }] };
            }
            return node;
        };
        const base = { table: "telemetry", select: [{ kind: "column", ref: { column: "ts" } }] };
        const shallow = setup({ restore: { key: 1, request: { ...base, where: wrap(leaf, 3) } } });
        const enabled = screen.getAllByRole("button", { name: "Add group" });
        expect(enabled.every((b) => !isDisabled(b))).toBe(true);
        shallow.unmount();
        setup({ restore: { key: 1, request: { ...base, where: wrap(leaf, 8) } } });
        const all = screen.getAllByRole("button", { name: "Add group" });
        expect(isDisabled(all[all.length - 1])).toBe(true);
    });

    describe("None of these counts one more level", () => {
        const leaf = (column: string) => ({ kind: "null" as const, ref: { column } });
        const noneAt = (levels: number): DataCatalogQueryRequest => {
            let node: any = { kind: "not", arg: { kind: "or", args: [leaf("ts"), leaf("name")] } };
            for (let i = 0; i < levels; i++) node = { kind: "and", args: [node, leaf("ok")] };
            return {
                table: "telemetry",
                select: [{ kind: "column", ref: { column: "ts" } }],
                where: node,
            };
        };
        const addButtons = (name: string) => screen.getAllByRole("button", { name });

        test("a None group at depth 7 offers no condition and says why", () => {
            setup({ restore: { key: 1, request: noneAt(6) } });
            expect(screen.getByTestId("data-catalog-depth-error").textContent).toMatch(
                /nest more than 8/
            );
            expect(isDisabled(addButtons("Add condition").pop() as HTMLElement)).toBe(true);
            expect(isDisabled(run())).toBe(true);
            expect(screen.getByTestId("data-catalog-query-issues").textContent).toMatch(
                /^Condition/
            );
        });

        test("a None group at depth 6 still takes conditions and Run stays valid", () => {
            setup({ restore: { key: 1, request: noneAt(5) } });
            expect(screen.queryByTestId("data-catalog-depth-error")).toBeNull();
            const buttons = addButtons("Add condition");
            expect(isDisabled(buttons[buttons.length - 1])).toBe(false);
            expect(isDisabled(run())).toBe(false);
            const groups = addButtons("Add group");
            expect(isDisabled(groups[groups.length - 1])).toBe(true);
        });
    });

    test("a fresh form gives Run a reason", () => {
        setup();
        const button = run();
        expect(isDisabled(button)).toBe(true);
        fireEvent.focus(button);
        expect(document.body.textContent).toContain("Columns: Choose at least one column.");
    });

    test("an issue names the control it belongs to", () => {
        expect(issueLocation("select.0.ref")).toBe("Column 1");
        expect(issueLocation("where.args.1.args.0.ref")).toBe("Condition 2 > 1");
        expect(issueLocation("where")).toBe("Conditions");
        expect(issueLocation("limit")).toBe("Limit");
        expect(issueLocation("orderBy.1")).toBe("Order 2");
    });

    test("the nested group border follows the theme token", () => {
        const leaf = { kind: "null" as const, ref: { column: "ts" } };
        setup({
            restore: {
                key: 1,
                request: {
                    table: "telemetry",
                    select: [{ kind: "column", ref: { column: "ts" } }],
                    where: { kind: "and", args: [{ kind: "or", args: [leaf, leaf] }, leaf] },
                },
            },
        });
        const groups = screen.getAllByTestId("data-catalog-condition-group");
        expect((groups[1] as HTMLElement).style.borderLeft).not.toContain("#8d99a8");
        expect((groups[1] as HTMLElement).style.borderLeft).toContain("2px solid");
    });

    test("names its controls", () => {
        setup();
        expect(screen.getByRole("button", { name: "Run" })).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: "Add condition" }));
        fireEvent.click(screen.getAllByRole("button", { name: "Add condition" })[0]);
        expect(screen.getAllByRole("button", { name: "Remove condition" })).toHaveLength(2);
    });

    describe("Run on a non-distributable asset", () => {
        test("is disabled with the reason when the asset record is not distributable", () => {
            const { wrapper } = setup({ scope: { ...assetScope, isDistributable: false } });
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(true);
            fireEvent.focus(run());
            expect(document.body.textContent).toContain("Asset not distributable");
        });
        test("stays enabled for a distributable asset, and when the flag is not known", () => {
            const known = setup({ scope: { ...assetScope, isDistributable: true } });
            pickColumns(known.wrapper, "ts");
            expect(isDisabled(run())).toBe(false);
            known.unmount();
            const unknown = setup();
            pickColumns(unknown.wrapper, "ts");
            expect(isDisabled(run())).toBe(false);
        });
        test("does not apply to a database scope", () => {
            const { wrapper } = setup({ scope: databaseScope });
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(false);
        });
    });

    describe("Run permission", () => {
        test("is greyed on the asset scope's query route", () => {
            allow({ method: "POST", path: DATA_CATALOG_API_ROUTES.assetQueries });
            const { wrapper } = setup();
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(true);
        });
        test("asks the database route in database scope", () => {
            allow({ method: "POST", path: DATA_CATALOG_API_ROUTES.assetQueries });
            const { wrapper } = setup({ scope: databaseScope });
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(false);
            expect(mockRoutes.mock.calls[0][0]).toEqual({ databaseId: "db1", assetId: undefined });
            allow({ method: "POST", path: DATA_CATALOG_API_ROUTES.databaseQueries });
            const again = setup({ scope: databaseScope });
            pickColumns(again.wrapper, "ts");
            expect(isDisabled(screen.getAllByRole("button", { name: "Run" })[1])).toBe(true);
        });
        test("states why Run is greyed beside the button, not only in its tooltip", () => {
            allow({ method: "POST", path: DATA_CATALOG_API_ROUTES.assetQueries });
            const { wrapper } = setup();
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(true);
            expect(
                screen.getByTestId("data-catalog-run-reason").textContent?.length
            ).toBeGreaterThan(0);
        });
        test("is disabled while permissions load", () => {
            allow(undefined, { loading: true });
            const { wrapper } = setup();
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(true);
        });
        test("stays disabled for an invalid request even when allowed", () => {
            setup();
            expect(isDisabled(run())).toBe(true);
        });
        test("waits while a query is running", () => {
            const { wrapper } = setup({ running: true });
            pickColumns(wrapper, "ts");
            expect(isDisabled(run())).toBe(true);
        });
    });

    test("shows the building notice", () => {
        setup({ catalogStatus: "building" });
        expect(
            screen.getByText("The catalog is building, so results may be incomplete.")
        ).toBeTruthy();
    });

    test("the advanced panel round-trips the request", () => {
        const { wrapper, onSubmit } = setup();
        const json =
            '{"table":"telemetry","mode":"rows","select":[{"kind":"column","ref":{"column":"name"}}],' +
            '"where":{"kind":"cmp","ref":{"column":"ts"},"op":"ge","literal":1730000000123456789},"limit":5}';
        fireEvent.change(wrapper.findTextarea()!.findNativeTextarea().getElement(), {
            target: { value: json },
        });
        expect(screen.getByTestId("data-catalog-dsl-preview").textContent).toContain(
            "ts ≥ 1730000000123456789"
        );
        fireEvent.click(run());
        const request = onSubmit.mock.calls[0][0] as DataCatalogQueryRequest;
        expect(request.limit).toBe(5);
        expect((request.where as any).literal).toBe(1730000000123456789n);
    });

    test("invalid JSON shows the issue and disables Run", () => {
        const { wrapper } = setup();
        pickColumns(wrapper, "ts");
        fireEvent.change(wrapper.findTextarea()!.findNativeTextarea().getElement(), {
            target: { value: "{" },
        });
        expect(document.body.textContent).toContain("The JSON is not valid");
        expect(isDisabled(run())).toBe(true);
    });

    test("loads a history request into the form", () => {
        setup({
            restore: {
                key: 1,
                request: {
                    table: "telemetry",
                    select: [{ kind: "column", ref: { column: "name" } }],
                    limit: 7,
                },
            },
        });
        const text = screen.getByTestId("data-catalog-dsl-preview").textContent;
        expect(text).toContain("Columns: name");
        expect(text).toContain("Limit: 7");
    });
});

describe("time range control", () => {
    const timedTables = [
        {
            table: "readings",
            source: "csv",
            columns: [
                { name: "ts", type: "timestamp" },
                { name: "recorded", type: "timestamp" },
                { name: "v", type: "double" },
            ],
        },
    ];

    it("is offered, closed to all time, for a table with a timestamp column", () => {
        allow();
        const { wrapper } = setup({ tables: timedTables, table: "readings" });
        const picker = wrapper.findDateRangePicker();
        expect(picker).toBeTruthy();
        expect(screen.getByText("Time range")).toBeTruthy();
    });

    it("offers a choice of time column when the table has more than one", () => {
        allow();
        const { wrapper } = setup({ tables: timedTables, table: "readings" });
        expect(optionLabels(wrapper, "Time column")).toEqual(["ts", "recorded"]);
    });

    it("is absent for a table with no timestamp or date column", () => {
        allow();
        const { wrapper } = setup();
        expect(wrapper.findDateRangePicker()).toBeNull();
        expect(screen.queryByText("Time range")).toBeNull();
    });

    it("keeps the result type, limit and request preview inside the closed Advanced section", () => {
        allow();
        setup();
        expect(screen.getByText("Advanced")).toBeTruthy();
        expect(screen.queryByText("Mode")).toBeNull();
    });
});
