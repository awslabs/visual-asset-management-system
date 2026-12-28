/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Value Type cell keeps its selector inside the column.
 *
 * The selector sizes itself to its label, and the widest labels ("Multiline String", "Controlled List")
 * are wider than a narrow column. The selector's wrapper may shrink below its content and the cell clips
 * what is left, so a label that does not fit is cut off in its own cell instead of being drawn over the
 * value in the next one. jsdom computes no layout, so this checks the declarations the browser lays the
 * cell out from.
 *
 * The value-type inputs are stubbed so this file never loads `MapMetadataPicker` (react-map-gl is
 * ESM-only under Jest).
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import MetadataRow from "./MetadataRow";
import { MetadataRowState } from "./types/metadata.types";

jest.mock("./valueTypes", () => {
    const stub = (name: string) => {
        const Component = () => <span data-testid={name} />;
        Component.displayName = name;
        return Component;
    };
    return {
        XYZInput: stub("XYZInput"),
        WXYZInput: stub("WXYZInput"),
        Matrix4x4Input: stub("Matrix4x4Input"),
        LLAInput: stub("LLAInput"),
        GeoPointInput: stub("GeoPointInput"),
        GeoJSONInput: stub("GeoJSONInput"),
        MapMetadataPicker: stub("MapMetadataPicker"),
        JSONTextInput: stub("JSONTextInput"),
        DateInput: stub("DateInput"),
        BooleanInput: stub("BooleanInput"),
        InlineControlledListInput: stub("InlineControlledListInput"),
        RawValueEditor: stub("RawValueEditor"),
    };
});

const row = {
    metadataKey: "description",
    metadataValue: "dome on top\nthey meet",
    metadataValueType: "multiline_string",
    isEditing: false,
    hasChanges: false,
    isNew: false,
    isDeleted: false,
    editKey: "description",
    editValue: "dome on top\nthey meet",
    editType: "multiline_string",
} as MetadataRowState;

const noop = () => undefined;

describe("MetadataRow Value Type cell", () => {
    it("lets the type selector shrink to the cell and clips the cell", () => {
        render(
            <table>
                <tbody>
                    <MetadataRow
                        row={row}
                        index={0}
                        onEdit={noop}
                        onCancel={noop}
                        onSave={noop}
                        onDelete={noop}
                        onKeyChange={noop}
                        onTypeChange={noop}
                        onValueChange={noop}
                    />
                </tbody>
            </table>
        );

        const trigger = screen.getByRole("button", { name: /Metadata type/ });
        const cell = trigger.closest("td") as HTMLElement;
        expect(cell).toHaveStyle({ overflow: "hidden" });

        // The flex child that holds the selector: the cell's flex row's child that contains the trigger.
        const flexRow = cell.firstElementChild as HTMLElement;
        const wrapper = Array.from(flexRow.children).find((child) =>
            child.contains(trigger)
        ) as HTMLElement;
        expect(parseFloat(wrapper.style.minWidth)).toBe(0);
        expect(wrapper.style.flex).toMatch(/^1/);
    });
});
