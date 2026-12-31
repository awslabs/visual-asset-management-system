/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The capability lists of the database form. The registry arrives from the runtime config; the form
 * sends a list only when the admin changed it, and shows the API's refusal inline.
 */
import React from "react";
import { render, screen, waitFor, fireEvent, act } from "@testing-library/react";
import createWrapper from "@cloudscape-design/components/test-utils/dom";
import CreateDatabase from "./CreateDatabase";
import { RuntimeConfigContext } from "../../context/RuntimeConfigContext";
import Synonyms from "../../synonyms";

jest.mock("../../services/APIService", () => ({
    createDatabase: jest.fn(),
    updateDatabase: jest.fn(),
    fetchBuckets: jest.fn(),
}));
jest.mock("../../services/ComplianceService", () => ({
    bindableSchemas: jest.requireActual("../../services/ComplianceService").bindableSchemas,
    fetchComplianceSchemas: jest.fn(),
    getDatabaseBindings: jest.fn(),
    bindSchemaToDatabase: jest.fn(),
    unbindSchemaFromDatabase: jest.fn(),
}));
// The compliance field is not under test; a deny keeps the form to the capability fields.
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({
        loading: false,
        can: (method: string, path: string) => method === "GET" && path === "/buckets",
    }),
}));

const api = jest.requireMock("../../services/APIService");

const cap = (id: string, available = true) => ({
    id,
    kind: "optIn",
    label: `Label ${id}`,
    description: `Description ${id}`,
    filesConsidered: [],
    produces: [],
    removalEffect: "",
    available,
});
const REGISTRY = [cap("probeA"), cap("probeB"), cap("gone", false)];

const stored = {
    databaseId: "db-one",
    description: "first database",
    defaultBucketId: "b1",
    restrictMetadataOutsideSchemas: false,
    restrictFileUploadsToExtensions: "",
};

const mount = async (initState?: any, registry: any[] = REGISTRY) => {
    const setOpen = jest.fn();
    render(
        <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
            <CreateDatabase
                open={true}
                setOpen={setOpen}
                setReload={jest.fn()}
                initState={initState}
            />
        </RuntimeConfigContext.Provider>
    );
    await waitFor(() => expect(api.fetchBuckets).toHaveBeenCalled());
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
    });
    return { setOpen };
};

const field = (label: string) => {
    const found = createWrapper()
        .findAllFormFields()
        .find((f) => f.findLabel()?.getElement().textContent === label);
    if (!found) throw new Error(`no ${label} field`);
    return found;
};
const multiselect = (label: string) => {
    const control = field(label).findControl()?.findMultiselect();
    if (!control) throw new Error(`no ${label} multiselect`);
    return control;
};
const choose = (label: string, index: number) => {
    const select = multiselect(label);
    act(() => select.openDropdown());
    act(() => select.selectOption(index));
    act(() => select.closeDropdown());
};
const optionLabels = (label: string) => {
    const select = multiselect(label);
    act(() => select.openDropdown());
    const labels = select
        .findDropdown()
        .findOptions()
        .map((o) => o.getElement().textContent || "");
    act(() => select.closeDropdown());
    return labels;
};

const fillCreate = () => {
    fireEvent.change(
        screen.getByTestId("database-name").querySelector("input") as HTMLInputElement,
        {
            target: { value: "newdb1" },
        }
    );
    fireEvent.change(
        screen.getByTestId("database-desc").querySelector("textarea") as HTMLTextAreaElement,
        { target: { value: "a new database" } }
    );
};
const press = (label: string) =>
    fireEvent.click(screen.getByRole("button", { name: `${label} ${Synonyms.Database}` }));

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    api.fetchBuckets.mockResolvedValue({
        Items: [{ bucketId: "b1", bucketName: "bucket-one", baseAssetsPrefix: "/" }],
    });
    api.createDatabase.mockResolvedValue([true, "created"]);
    api.updateDatabase.mockResolvedValue([true, "updated"]);
});
afterEach(() => jest.restoreAllMocks());

describe("database form capability lists", () => {
    it("lists only available entries in the allowed field, with their text", async () => {
        await mount();
        expect(optionLabels("Allowed capabilities").join(" ")).toContain("Label probeA");
        expect(optionLabels("Allowed capabilities").join(" ")).not.toContain("Label gone");
    });

    it("offers only the allowed selection as defaults, and deselecting an allowed id drops its default", async () => {
        await mount();
        expect(optionLabels("On by default for new assets")).toEqual([]);
        choose("Allowed capabilities", 1);
        choose("Allowed capabilities", 2);
        expect(optionLabels("On by default for new assets").length).toBe(2);
        choose("On by default for new assets", 1);
        // Deselect the first allowed id.
        choose("Allowed capabilities", 1);
        const selected = multiselect("On by default for new assets")
            .findTokens()
            .map((t) => t.getElement().textContent);
        expect(selected).toEqual([]);
    });

    it("never offers an unavailable id as a default, but keeps one already set", async () => {
        await mount({
            ...stored,
            allowedAssetCapabilities: ["probeA", "gone"],
            defaultAssetCapabilities: [],
        });
        expect(optionLabels("On by default for new assets").join(" ")).not.toContain("gone");
        expect(optionLabels("On by default for new assets").join(" ")).toContain("probeA");
    });

    it("a create form says the server decides while the allowed list is untouched", async () => {
        await mount();
        expect(screen.getAllByText("Server default").length).toBeGreaterThan(0);
        choose("Allowed capabilities", 1);
        choose("Allowed capabilities", 1);
        expect(screen.queryByText("Server default")).toBeNull();
    });

    it("a create sends no list key until the admin changes one", async () => {
        await mount();
        fillCreate();
        press("Create");
        await waitFor(() => expect(api.createDatabase).toHaveBeenCalledTimes(1));
        const body = api.createDatabase.mock.calls[0][0];
        expect(body).not.toHaveProperty("allowedAssetCapabilities");
        expect(body).not.toHaveProperty("defaultAssetCapabilities");
    });

    it("a create sends the chosen lists", async () => {
        await mount();
        fillCreate();
        choose("Allowed capabilities", 1);
        choose("On by default for new assets", 1);
        press("Create");
        await waitFor(() => expect(api.createDatabase).toHaveBeenCalledTimes(1));
        const body = api.createDatabase.mock.calls[0][0];
        expect(body.allowedAssetCapabilities).toEqual(["probeA"]);
        expect(body.defaultAssetCapabilities).toEqual(["probeA"]);
    });

    it("the edit form shows the stored lists and the note about existing assets", async () => {
        await mount({
            ...stored,
            allowedAssetCapabilities: ["probeA"],
            defaultAssetCapabilities: [],
        });
        expect(screen.getByText(/does not remove it from existing assets/)).toBeInTheDocument();
        expect(multiselect("Allowed capabilities").findTokens().length).toBe(1);
    });

    it("a change to only the allowed list sends the update", async () => {
        await mount({
            ...stored,
            allowedAssetCapabilities: ["probeA"],
            defaultAssetCapabilities: [],
        });
        choose("Allowed capabilities", 2);
        press("Update");
        await waitFor(() => expect(api.updateDatabase).toHaveBeenCalledTimes(1));
        const body = api.updateDatabase.mock.calls[0][0];
        expect(body.allowedAssetCapabilities).toEqual(["probeA", "probeB"]);
        expect(body).not.toHaveProperty("defaultAssetCapabilities");
    });

    it("no change sends nothing", async () => {
        const { setOpen } = await mount({
            ...stored,
            allowedAssetCapabilities: ["probeA"],
            defaultAssetCapabilities: ["probeA"],
        });
        press("Update");
        await waitFor(() => expect(setOpen).toHaveBeenCalledWith(false));
        expect(api.updateDatabase).not.toHaveBeenCalled();
        expect(api.createDatabase).not.toHaveBeenCalled();
    });

    it("an existing record with no lists reads as empty and sends none", async () => {
        await mount({ ...stored });
        expect(multiselect("Allowed capabilities").findTokens().length).toBe(0);
        fireEvent.change(
            screen.getByTestId("database-desc").querySelector("textarea") as HTMLTextAreaElement,
            { target: { value: "revised description" } }
        );
        press("Update");
        await waitFor(() => expect(api.updateDatabase).toHaveBeenCalledTimes(1));
        expect(api.updateDatabase.mock.calls[0][0]).not.toHaveProperty("allowedAssetCapabilities");
    });

    it("a capability change marks the form touched", async () => {
        await mount();
        expect(screen.queryByText("Between 4 and 63 characters")).toBeNull();
        choose("Allowed capabilities", 1);
        expect(screen.getByText("Between 4 and 63 characters")).toBeInTheDocument();
    });

    it("shows the API's refusal inline and keeps the form open", async () => {
        api.updateDatabase.mockResolvedValue([
            false,
            "Default capability probeA must also be allowed.",
        ]);
        const { setOpen } = await mount({
            ...stored,
            allowedAssetCapabilities: [],
            defaultAssetCapabilities: [],
        });
        choose("Allowed capabilities", 1);
        press("Update");
        expect(
            await screen.findByText("Default capability probeA must also be allowed.")
        ).toBeInTheDocument();
        expect(setOpen).not.toHaveBeenCalledWith(false);
    });

    it("shows no capability fields when the registry is empty and the database holds none", async () => {
        await mount({ ...stored }, []);
        expect(screen.queryByText("Allowed capabilities")).toBeNull();
    });
});
