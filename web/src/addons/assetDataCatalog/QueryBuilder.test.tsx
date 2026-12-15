/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import { useAllowedRoutes } from "../../features/orchestration/permissions/useAllowedRoutes";
import { DATA_CATALOG_API_ROUTES } from "./constants";
import { toRequestBody } from "./dslTypes";
import QueryBuilder from "./QueryBuilder";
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

    test("names its controls", () => {
        setup();
        expect(screen.getByRole("button", { name: "Run" })).toBeTruthy();
        fireEvent.click(screen.getByRole("button", { name: "Add condition" }));
        fireEvent.click(screen.getAllByRole("button", { name: "Add condition" })[0]);
        expect(screen.getAllByRole("button", { name: "Remove condition" })).toHaveLength(2);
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
