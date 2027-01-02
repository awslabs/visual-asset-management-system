/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { FILE_INDEX_COLUMNS } from "./dslTypes";
import SchemaExplorer, { breakable, breakableType } from "./SchemaExplorer";

const readings = {
    table: "readings",
    source: "csv",
    columns: [
        { name: "id", type: "bigint", nullable: false, description: "The reading id" },
        { name: "nested", type: "struct<a:struct<b:array<map<string,int>>>>", nullable: true },
    ],
};

const expandAll = () =>
    document
        .querySelectorAll('[aria-expanded="false"]')
        .forEach((trigger) => fireEvent.click(trigger as HTMLElement));

describe("SchemaExplorer", () => {
    test("lists file_index when the API omits it", () => {
        render(<SchemaExplorer tables={[readings]} />);
        expandAll();
        expect(screen.getAllByText("file_index").length).toBeGreaterThan(0);
        expect(screen.getAllByText("relative_key").length).toBeGreaterThan(0);
        expect(FILE_INDEX_COLUMNS.every((c) => screen.queryAllByText(c.name).length > 0)).toBe(
            true
        );
    });

    test("shows name, type, nullable and description", () => {
        render(<SchemaExplorer tables={[readings]} />);
        expandAll();
        expect(screen.getByText("id")).toBeTruthy();
        expect(screen.getAllByText("bigint").length).toBeGreaterThan(0);
        expect(screen.getByText("The reading id")).toBeTruthy();
        expect(screen.getByText("No")).toBeTruthy();
        for (const header of ["Column", "Type", "Nullable", "Description"]) {
            expect(screen.getAllByText(header).length).toBeGreaterThan(0);
        }
    });

    test("long names wrap at word breaks, never mid-word", () => {
        render(
            <SchemaExplorer
                tables={[
                    {
                        table: "t",
                        columns: [{ name: "content_identity", type: "string", nullable: true }],
                    },
                ]}
            />
        );
        expandAll();
        const cell = screen.getAllByText("content_identity")[0];
        expect(cell.querySelectorAll("wbr").length).toBe(1);
        expect(cell.style.wordBreak).not.toBe("break-all");
        expect(cell.style.overflowWrap).toBe("break-word");
        const { container } = render(<span>{breakable("a_b.c")}</span>);
        expect(container.querySelectorAll("wbr")).toHaveLength(2);
        expect(container.textContent).toBe("a_b.c");
    });

    test.each([
        ["array<string>", ["array<string>"]],
        ["map<string,array<int>>", ["map<string,array<int>>"]],
        ["map<string,array<bigint>>", ["map<", "string,", "array<", "bigint>>"]],
        ["struct<a:int,b:string>", ["struct<a:int,b:string>"]],
        ["bigint", ["bigint"]],
        ["a".repeat(24), ["a".repeat(24)]],
        [
            "struct<identifier:string,count:bigint>",
            ["struct<", "identifier:string,", "count:bigint>"],
        ],
        [
            "map<string,array<struct<id:bigint>>>",
            ["map<", "string,", "array<", "struct<", "id:bigint>>>"],
        ],
    ])("type %s wraps only after < or , and only when long", (type, pieces) => {
        const { container } = render(<span>{breakableType(type)}</span>);
        const spans = Array.from(container.querySelectorAll("span > span")) as HTMLElement[];
        expect(spans.map((s) => s.textContent)).toEqual(pieces);
        expect(container.querySelectorAll("wbr")).toHaveLength(pieces.length - 1);
        spans.forEach((s) => expect(s.style.whiteSpace).toBe("nowrap"));
        // No piece starts with a closing bracket: a break never leaves `>` alone on a line.
        spans.forEach((s) => expect(s.textContent?.startsWith(">")).toBe(false));
        expect(container.textContent).toBe(type);
    });

    test("the Type cell uses the type wrapping", () => {
        render(
            <SchemaExplorer
                tables={[
                    {
                        table: "t",
                        columns: [{ name: "table_names", type: "array<string>", nullable: true }],
                    },
                ]}
            />
        );
        expandAll();
        const cell = screen.getAllByText("array<string>")[0];
        expect(cell.style.whiteSpace).toBe("nowrap");
    });

    test("the Nullable header has a minimum width so it does not break mid-word", () => {
        render(<SchemaExplorer tables={[readings]} />);
        expandAll();
        const header = screen.getAllByText("Nullable")[0].closest("th") as HTMLElement;
        expect(
            parseInt(header.style.minWidth || header.style.width || "0", 10)
        ).toBeGreaterThanOrEqual(100);
    });

    test("expands nested struct fields to the type depth limit", () => {
        render(<SchemaExplorer tables={[readings]} />);
        expandAll();
        expect(screen.getByText("nested.a")).toBeTruthy();
        expect(screen.getByText("nested.a.b")).toBeTruthy();
        const cells = Array.from(document.querySelectorAll("td")).map((td) => td.textContent);
        expect(cells).toContain("array<map<string,int>>");
    });

    test("offers no column sorting", () => {
        render(<SchemaExplorer tables={[readings]} />);
        expandAll();
        expect(document.querySelectorAll('[aria-sort], th[class*="sortable"]')).toHaveLength(0);
        expect(document.querySelectorAll("th[role='columnheader'] [role='button']")).toHaveLength(
            0
        );
    });

    test("selects a table by its visible button", () => {
        const onSelectTable = jest.fn();
        render(
            <SchemaExplorer
                tables={[readings]}
                onSelectTable={onSelectTable}
                selectedTable="file_index"
            />
        );
        expandAll();
        const buttons = screen.getAllByRole("button", { name: "Query this table" });
        expect(buttons).toHaveLength(2);
        fireEvent.click(buttons[0]);
        expect(onSelectTable).toHaveBeenCalledWith("readings");
    });

    test("the button of the selected table is not disabled, so it can still switch views", () => {
        const onSelectTable = jest.fn();
        render(
            <SchemaExplorer
                tables={[readings]}
                onSelectTable={onSelectTable}
                selectedTable="file_index"
            />
        );
        expandAll();
        for (const button of screen.getAllByRole("button", { name: "Query this table" })) {
            expect(button).not.toBeDisabled();
        }
        fireEvent.click(screen.getAllByRole("button", { name: "Query this table" })[1]);
        expect(onSelectTable).toHaveBeenCalledWith("file_index");
    });
});

describe("SchemaExplorer logical tables", () => {
    const logical = { ...readings, table: "imu", source: "parquet", assetCount: 3 };

    test("names how many readable assets hold a table", () => {
        render(<SchemaExplorer tables={[logical]} />);
        expect(screen.getByText(/3 assets you may read hold this table/)).toBeTruthy();
    });

    test("canSelect hides Query this table for file_index only", () => {
        const onSelect = jest.fn();
        render(
            <SchemaExplorer
                tables={[logical]}
                onSelectTable={onSelect}
                canSelect={(name) => name !== "file_index"}
            />
        );
        expandAll();
        const buttons = screen.getAllByRole("button", { name: "Query this table" });
        expect(buttons).toHaveLength(1);
        fireEvent.click(buttons[0]);
        expect(onSelect).toHaveBeenCalledWith("imu");
    });
});
