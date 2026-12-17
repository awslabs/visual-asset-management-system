/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Selector audit for `web/e2e/asset.capabilities.spec.ts`. The Playwright case that edits a
 * database's capability lists finds its controls by role and name; this test drives the real list
 * and edit form with exactly those queries, so a selector that does not match the component DOM
 * fails here without a deployment. Keep the queries below identical to the spec's.
 */
import React from "react";
import { render, screen, fireEvent, within, act } from "@testing-library/react";
import TableList from "./TableList";
import CreateDatabase from "../createupdate/CreateDatabase";
import { createDatabaseListDefinition } from "./list-definitions/DatabaseListDefinition";
import { RuntimeConfigContext } from "../../context/RuntimeConfigContext";

jest.mock("../../services/APIService", () => ({
    createDatabase: jest.fn(),
    updateDatabase: jest.fn(),
    fetchBuckets: jest.fn().mockResolvedValue({
        Items: [{ bucketId: "b1", bucketName: "bucket-one", baseAssetsPrefix: "/" }],
    }),
}));
jest.mock("../../services/ComplianceService", () => ({
    bindableSchemas: jest.requireActual("../../services/ComplianceService").bindableSchemas,
    fetchComplianceSchemas: jest.fn(),
    getDatabaseBindings: jest.fn(),
    bindSchemaToDatabase: jest.fn(),
    unbindSchemaFromDatabase: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => false }),
}));

const api = jest.requireMock("../../services/APIService");

const registry = [
    {
        id: "probeA",
        kind: "optIn",
        label: "Label probeA",
        description: "d",
        filesConsidered: [],
        produces: [],
        removalEffect: "",
        available: true,
    },
];

const ITEMS = [
    {
        databaseId: "e2e-scr-aaaa1111",
        description: "scratch",
        defaultBucketId: "b1",
        allowedAssetCapabilities: [],
        defaultAssetCapabilities: [],
    },
    { databaseId: "other-db", description: "other", defaultBucketId: "b1" },
];

it("the queries of the database-edit Playwright case match the real list and form", async () => {
    api.updateDatabase.mockResolvedValue([true, "ok"]);
    const definition = createDatabaseListDefinition({ capabilityRegistry: registry });
    const view = (items: any[]) => (
        <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
            <TableList
                allItems={items}
                loading={false}
                listDefinition={definition}
                setReload={jest.fn()}
                editEnabled={true}
                UpdateSelectedElement={CreateDatabase}
            />
        </RuntimeConfigContext.Provider>
    );
    const utils = render(view([]));
    utils.rerender(view(ITEMS));

    // page.getByRole("searchbox", { name: "Filter databases" }).fill(databaseId)
    const filter = screen.getByRole("searchbox", { name: "Filter databases" });
    fireEvent.change(filter, { target: { value: "e2e-scr-aaaa1111" } });
    // page.getByRole("row", { name: new RegExp(databaseId) })
    const row = await screen.findByRole("row", { name: /e2e-scr-aaaa1111/ });
    // row.getByRole("checkbox").check()  (the list is a multi-select table)
    expect(within(row).queryByRole("radio")).toBeNull();
    fireEvent.click(within(row).getByRole("checkbox"));
    // page.getByRole("button", { name: "Edit" })
    const edit = screen.getByRole("button", { name: "Edit" });
    expect(screen.queryByRole("button", { name: /^Edit / })).toBeNull();
    await act(async () => {
        fireEvent.click(edit);
    });
    // page.getByRole("dialog", { name: /^Update / }) then its capability controls and the Update button
    const dialog = await screen.findByRole("dialog", { name: /^Update / });
    expect(within(dialog).getByText(/does not remove it from existing assets/)).toBeInTheDocument();
    expect(dialog.querySelector('[data-testid="database-allowed-capabilities"]')).not.toBeNull();
    expect(within(dialog).getByRole("button", { name: /^Update / })).toBeInTheDocument();
});
