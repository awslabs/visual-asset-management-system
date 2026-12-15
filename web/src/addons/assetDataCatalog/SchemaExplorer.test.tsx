/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { FILE_INDEX_COLUMNS } from "./dslTypes";
import SchemaExplorer from "./SchemaExplorer";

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

    test("expands nested struct fields to the type depth limit", () => {
        render(<SchemaExplorer tables={[readings]} />);
        expandAll();
        expect(screen.getByText("nested.a")).toBeTruthy();
        expect(screen.getByText("nested.a.b")).toBeTruthy();
        expect(screen.getByText("array<map<string,int>>")).toBeTruthy();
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
});
