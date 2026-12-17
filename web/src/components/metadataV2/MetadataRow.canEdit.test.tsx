/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Changing a stored value and clearing a schema field save with PUT; Add Row saves with POST
 * (#2495). A role allowed POST but not PUT is offered Add Row and can fill in the rows it adds, but
 * is not offered the value controls of a stored field or Clear. Bulk Edit saves with PUT as well.
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import MetadataRow from "./MetadataRow";
import MetadataTable from "./MetadataTable";
import { MetadataRowState } from "./types/metadata.types";

jest.mock("../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ featuresEnabled: [] })) },
}));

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

const row = (overrides: Partial<MetadataRowState> = {}): MetadataRowState =>
    ({
        metadataKey: "color",
        metadataValue: "red",
        metadataValueType: "string",
        isEditing: false,
        hasChanges: false,
        isNew: false,
        isDeleted: false,
        editKey: "color",
        editValue: "red",
        editType: "string",
        ...overrides,
    } as MetadataRowState);

const schemaRow = () =>
    row({
        metadataKey: "material",
        editKey: "material",
        metadataValue: "steel",
        editValue: "steel",
        metadataSchemaField: true,
    } as Partial<MetadataRowState>);

const noop = () => undefined;

const renderRow = (state: MetadataRowState, canEdit?: boolean) =>
    render(
        <table>
            <tbody>
                <MetadataRow
                    row={state}
                    index={0}
                    onEdit={noop}
                    onCancel={noop}
                    onSave={noop}
                    onDelete={noop}
                    onKeyChange={noop}
                    onTypeChange={noop}
                    onValueChange={noop}
                    canEdit={canEdit}
                />
            </tbody>
        </table>
    );

const valueInput = () => screen.getByLabelText(/^(color|material) value$/) as HTMLInputElement;

describe("metadata row edit by permission (#2495)", () => {
    it("leaves a stored value editable by default", () => {
        renderRow(row());
        expect(valueInput()).not.toBeDisabled();
    });

    it("disables a stored value when the role may not PUT", () => {
        renderRow(row(), false);
        expect(valueInput()).toBeDisabled();
    });

    it("keeps a row added in this edit editable when the role may not PUT", () => {
        renderRow(row({ isNew: true, hasChanges: true }), false);
        expect(valueInput()).not.toBeDisabled();
    });

    it("disables Clear on a schema field when the role may not PUT", () => {
        renderRow(schemaRow(), false);
        expect(screen.getByRole("button", { name: "Clear metadata" })).toBeDisabled();
        expect(valueInput()).toBeDisabled();
    });

    it("offers Clear on a schema field when the role may PUT", () => {
        renderRow(schemaRow(), true);
        expect(screen.getByRole("button", { name: "Clear metadata" })).not.toBeDisabled();
    });

    it("keeps Delete of a stored field on the delete grant, not on PUT", () => {
        renderRow(row(), false);
        expect(screen.getByRole("button", { name: "Delete metadata" })).not.toBeDisabled();
    });
});

const renderTable = (props: { canAdd?: boolean; canEdit?: boolean }) =>
    render(
        <MetadataTable
            rows={[row()]}
            loading={false}
            editMode="normal"
            onCancelEdit={noop}
            onDeleteRow={noop}
            onAddNew={noop}
            onKeyChange={noop}
            onTypeChange={noop}
            onValueChange={noop}
            onToggleEditMode={noop}
            onCommitChanges={noop}
            onCancelAllChanges={noop}
            onRefresh={noop}
            hasChanges={false}
            canCommit={false}
            {...props}
        />
    );

describe("metadata table actions by permission (#2495)", () => {
    it("offers Add Row but not Bulk Edit or stored-value edits to a role with POST and no PUT", () => {
        renderTable({ canAdd: true, canEdit: false });
        expect(screen.getByRole("button", { name: "Add Row" })).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: "Switch to bulk edit mode" })).toBeNull();
        expect(valueInput()).toBeDisabled();
    });

    it("offers Bulk Edit and stored-value edits but not Add Row to a role with PUT and no POST", () => {
        renderTable({ canAdd: false, canEdit: true });
        expect(screen.queryByRole("button", { name: "Add Row" })).toBeNull();
        expect(
            screen.getByRole("button", { name: "Switch to bulk edit mode" })
        ).toBeInTheDocument();
        expect(valueInput()).not.toBeDisabled();
    });

    it("offers every action by default", () => {
        renderTable({});
        expect(screen.getByRole("button", { name: "Add Row" })).toBeInTheDocument();
        expect(
            screen.getByRole("button", { name: "Switch to bulk edit mode" })
        ).toBeInTheDocument();
        expect(valueInput()).not.toBeDisabled();
    });
});
