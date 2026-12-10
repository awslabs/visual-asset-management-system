/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import AssetCapabilitiesControl, {
    CAPABILITY_NOT_AVAILABLE_TEXT,
} from "./AssetCapabilitiesControl";
import { SecureConfigAssetCapability } from "../../common/assetCapabilities";

const cap = (id: string, available = true): SecureConfigAssetCapability => ({
    id,
    kind: "optIn",
    label: `Label ${id}`,
    description: `Description ${id}`,
    filesConsidered: ["*.txt"],
    produces: [`${id}.json`],
    removalEffect: `Removing ${id} keeps its outputs.`,
    available,
});

const checkbox = (id: string) =>
    within(screen.getByTestId(`capability-${id}`)).getByRole("checkbox") as HTMLInputElement;

describe("AssetCapabilitiesControl", () => {
    test("create mode lists only available entries with their text", () => {
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("probeB", false)]}
                selected={[]}
                mode="create"
            />
        );
        expect(screen.getByText("Label probeA")).toBeInTheDocument();
        expect(screen.getByText("Description probeA")).toBeInTheDocument();
        expect(screen.queryByText("Label probeB")).toBeNull();
    });

    test("create mode offers only the allowed ids when a list is given", () => {
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("probeB")]}
                selected={[]}
                allowedIds={["probeB"]}
                mode="create"
            />
        );
        expect(screen.queryByTestId("capability-probeA")).toBeNull();
        expect(screen.getByTestId("capability-probeB")).toBeInTheDocument();
    });

    test("a toggle reports the new list, sorted", () => {
        const onChange = jest.fn();
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("probeB")]}
                selected={["probeB"]}
                mode="create"
                onChange={onChange}
            />
        );
        fireEvent.click(checkbox("probeA"));
        expect(onChange).toHaveBeenCalledWith(["probeA", "probeB"]);
    });

    test("edit mode shows a stored unavailable id as read-only text and keeps it in onChange", () => {
        const onChange = jest.fn();
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("gone", false)]}
                selected={["gone"]}
                stored={["gone"]}
                allowedIds={["probeA"]}
                mode="edit"
                onChange={onChange}
            />
        );
        const text = screen.getByTestId("capability-unavailable-gone");
        expect(text).toHaveTextContent(CAPABILITY_NOT_AVAILABLE_TEXT);
        expect(screen.queryByTestId("capability-gone")).toBeNull();
        fireEvent.click(checkbox("probeA"));
        expect(onChange).toHaveBeenCalledWith(["gone", "probeA"]);
    });

    test("removing a stored id asks first and shows the removal effect", () => {
        const onChange = jest.fn();
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA")]}
                selected={["probeA"]}
                stored={["probeA"]}
                mode="edit"
                onChange={onChange}
            />
        );
        fireEvent.click(checkbox("probeA"));
        expect(onChange).not.toHaveBeenCalled();
        expect(screen.getByText("Removing probeA keeps its outputs.")).toBeInTheDocument();
        fireEvent.click(screen.getByTestId("capability-remove-confirm"));
        expect(onChange).toHaveBeenCalledWith([]);
    });

    test("cancelling the confirmation changes nothing", () => {
        const onChange = jest.fn();
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA")]}
                selected={["probeA"]}
                stored={["probeA"]}
                mode="edit"
                onChange={onChange}
            />
        );
        fireEvent.click(checkbox("probeA"));
        fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
        expect(onChange).not.toHaveBeenCalled();
    });

    test("a stored id outside the allowed list stays listed and removable; others cannot be added", () => {
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("probeB")]}
                selected={["probeA"]}
                stored={["probeA"]}
                allowedIds={[]}
                mode="edit"
            />
        );
        expect(screen.getByTestId("capability-probeA")).toBeInTheDocument();
        expect(screen.queryByTestId("capability-probeB")).toBeNull();
    });

    test("an empty registry with nothing stored renders nothing", () => {
        const { container } = render(
            <AssetCapabilitiesControl registry={[]} selected={[]} mode="create" />
        );
        expect(container).toBeEmptyDOMElement();
        const edit = render(<AssetCapabilitiesControl registry={[]} selected={[]} mode="edit" />);
        expect(edit.container).toBeEmptyDOMElement();
    });

    test("read-only mode lists labels without controls", () => {
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("gone", false)]}
                selected={["probeA", "gone"]}
                mode="readOnly"
            />
        );
        expect(screen.getByTestId("capability-readonly-probeA")).toHaveTextContent("Label probeA");
        expect(screen.getByTestId("capability-readonly-gone")).toHaveTextContent(
            CAPABILITY_NOT_AVAILABLE_TEXT
        );
        expect(screen.queryByRole("checkbox")).toBeNull();
    });

    test("an error renders inline", () => {
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA")]}
                selected={[]}
                mode="create"
                error="Capability probeA is not available."
            />
        );
        expect(screen.getByText("Capability probeA is not available.")).toBeInTheDocument();
    });

    test("the checkboxes sit in a labelled group and each details section names its capability", () => {
        render(
            <AssetCapabilitiesControl
                registry={[cap("probeA"), cap("probeB")]}
                selected={[]}
                mode="create"
            />
        );
        const group = screen.getByRole("group", { name: "Capabilities" });
        expect(within(group).getByTestId("capability-probeA")).toBeInTheDocument();
        expect(screen.getByText("Label probeA details")).toBeInTheDocument();
        expect(screen.getByText("Label probeB details")).toBeInTheDocument();
    });
});
