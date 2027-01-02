/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import CapabilityFilter from "./CapabilityFilter";
import AdvancedFiltersPanel from "./AdvancedFiltersPanel";
import { RuntimeConfigContext } from "../../../context/RuntimeConfigContext";

const entry = (id: string, available = true) => ({
    id,
    kind: "optIn",
    label: `Label ${id}`,
    description: `About ${id}`,
    filesConsidered: [],
    produces: [],
    removalEffect: "",
    available,
});

const renderWith = (registry: unknown, ui: React.ReactElement) =>
    render(
        <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
            {ui}
        </RuntimeConfigContext.Provider>
    );

const multiselectOf = (container: HTMLElement) =>
    createWrapper(container)
        .findAllFormFields()
        .find((f) => f.findLabel()?.getElement().textContent === "Capabilities")
        ?.findControl()
        ?.findMultiselect();

describe("CapabilityFilter, add-on on (the registry offers capabilities)", () => {
    it("lists the available entries and never an unavailable one", () => {
        const { container } = renderWith(
            [entry("alphaCap"), entry("betaCap", false)],
            <CapabilityFilter filters={{}} onFilterChange={jest.fn()} />
        );
        const multiselect = multiselectOf(container)!;
        multiselect.openDropdown();
        const options = multiselect.findDropdown().findOptions();
        expect(options.map((o) => o.findLabel().getElement().textContent)).toEqual([
            "Label alphaCap",
        ]);
        expect(container.textContent).not.toContain("not available");
    });

    it("reports a selection as a sorted values list and a cleared one as null", () => {
        const onFilterChange = jest.fn();
        const { container } = renderWith(
            [entry("alphaCap"), entry("betaCap")],
            <CapabilityFilter filters={{}} onFilterChange={onFilterChange} />
        );
        const multiselect = multiselectOf(container)!;
        multiselect.openDropdown();
        multiselect.selectOptionByValue("betaCap");
        expect(onFilterChange).toHaveBeenCalledWith("assetCapabilities", { values: ["betaCap"] });
    });

    it("shows the selected capabilities as tokens and clears to null", () => {
        const onFilterChange = jest.fn();
        const { container } = renderWith(
            [entry("alphaCap")],
            <CapabilityFilter
                filters={{ assetCapabilities: { values: ["alphaCap"] } }}
                onFilterChange={onFilterChange}
            />
        );
        const multiselect = multiselectOf(container)!;
        expect(multiselect.findTokens()).toHaveLength(1);
        multiselect.findToken(1)!.findDismiss().click();
        expect(onFilterChange).toHaveBeenCalledWith("assetCapabilities", null);
    });

    it("is disabled with the reason in natural-language mode", () => {
        const { container } = renderWith(
            [entry("alphaCap")],
            <CapabilityFilter
                filters={{}}
                onFilterChange={jest.fn()}
                disabledReason="Not applied in natural-language search."
            />
        );
        expect(multiselectOf(container)!.findTrigger().getElement()).toBeDisabled();
        expect(screen.getByText("Not applied in natural-language search.")).toBeInTheDocument();
    });
});

describe("CapabilityFilter, add-on off (nothing registered or nothing available)", () => {
    it("renders nothing when the registry lists entries but none is available", () => {
        const { container } = renderWith(
            [entry("alphaCap", false), entry("betaCap", false)],
            <CapabilityFilter filters={{}} onFilterChange={jest.fn()} />
        );
        expect(multiselectOf(container)).toBeUndefined();
        expect(container.textContent).toBe("");
    });

    it.each([[[]], [undefined], ["not a list"], [[{ bad: true }]]])(
        "renders nothing for the registry %j",
        (registry) => {
            const { container } = renderWith(
                registry,
                <CapabilityFilter filters={{}} onFilterChange={jest.fn()} />
            );
            expect(multiselectOf(container)).toBeUndefined();
            expect(container.textContent).toBe("");
        }
    );
});

describe("AdvancedFiltersPanel placement", () => {
    const panel = (recordType: "asset" | "file", registry: unknown, searchMode = "keyword") =>
        renderWith(
            registry,
            <AdvancedFiltersPanel
                filters={{}}
                onFilterChange={jest.fn()}
                recordType={recordType}
                searchMode={searchMode as any}
            />
        );

    const open = (container: HTMLElement) =>
        createWrapper(container).findExpandableSection()!.findHeader().click();

    it("is in the Advanced Filters of an asset search", () => {
        const { container } = panel("asset", [entry("alphaCap")]);
        open(container);
        expect(multiselectOf(container)).toBeDefined();
    });

    it("is absent from a file search and when no capability is registered", () => {
        const file = panel("file", [entry("alphaCap")]);
        open(file.container);
        expect(multiselectOf(file.container)).toBeUndefined();
        const none = panel("asset", []);
        open(none.container);
        expect(multiselectOf(none.container)).toBeUndefined();
    });

    it("is absent from an asset search when every entry is unavailable (add-on off)", () => {
        const { container } = panel("asset", [entry("alphaCap", false)]);
        open(container);
        expect(multiselectOf(container)).toBeUndefined();
    });

    it("is disabled in natural-language mode", () => {
        const { container } = panel("asset", [entry("alphaCap")], "nlp");
        open(container);
        expect(multiselectOf(container)!.findTrigger().getElement()).toBeDisabled();
    });
});
