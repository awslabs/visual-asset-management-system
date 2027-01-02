/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The Total Downloads and Last Upload Date filters of the search sidebar (#3103). */
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AdvancedFiltersPanel from "./AdvancedFiltersPanel";

const mount = (props: any = {}) => {
    const onFilterChange = jest.fn();
    render(
        <AdvancedFiltersPanel
            filters={{}}
            onFilterChange={onFilterChange}
            recordType="asset"
            usageAvailable
            {...props}
        />
    );
    return onFilterChange;
};

const open = async () => userEvent.click(screen.getByText("Advanced Filters"));

describe("usage filters in the Advanced filters", () => {
    it("offers both filters for assets", async () => {
        mount();
        await open();
        expect(screen.getByTestId("search-usage-downloads-toggle")).toBeInTheDocument();
        expect(screen.getByTestId("search-usage-lastupload-toggle")).toBeInTheDocument();
    });

    it("offers Total Downloads only for files", async () => {
        mount({ recordType: "file" });
        await open();
        expect(screen.getByTestId("search-usage-downloads-toggle")).toBeInTheDocument();
        expect(screen.queryByTestId("search-usage-lastupload-toggle")).toBeNull();
    });

    it("offers neither where usage is not available", async () => {
        mount({ usageAvailable: false });
        await open();
        expect(screen.queryByTestId("search-usage-downloads-toggle")).toBeNull();
        expect(screen.queryByTestId("search-usage-lastupload-toggle")).toBeNull();
    });

    it("turns the Total Downloads filter on and off", async () => {
        const onFilterChange = mount();
        await open();
        const toggle = screen
            .getByTestId("search-usage-downloads-toggle")
            .querySelector("input") as HTMLElement;
        await userEvent.click(toggle);
        expect(onFilterChange).toHaveBeenCalledWith("usage_downloads_filter", {
            operator: ">",
            value: "",
        });
    });

    it("sends a whole number typed into the box", async () => {
        const onFilterChange = mount({
            filters: { usage_downloads_filter: { operator: ">", value: "" } },
        });
        await open();
        await userEvent.type(screen.getByLabelText("Total Downloads"), "5");
        expect(onFilterChange).toHaveBeenLastCalledWith("usage_downloads_filter", {
            operator: ">",
            value: 5,
        });
    });

    it("shows two boxes for a range", async () => {
        mount({ filters: { usage_downloads_filter: { operator: "between", value: [2, 9] } } });
        await open();
        expect(screen.getByLabelText("Total Downloads from")).toHaveValue(2);
        expect(screen.getByLabelText("Total Downloads to")).toHaveValue(9);
    });
});
