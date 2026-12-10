/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The capability control on the asset edit form. The registry arrives from the runtime config, the
 * ids a database allows from its API record; the form sends the capability list only when it
 * changed, and shows the API's refusal inline.
 */
import React from "react";
import { render, screen, waitFor, fireEvent, act, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { UpdateAsset, update, capabilitiesChanged } from "./UpdateAsset";
import { RuntimeConfigContext } from "../../context/RuntimeConfigContext";
import Synonyms from "../../synonyms";

jest.mock("../../services/APIService", () => ({
    fetchTagsForAsset: jest.fn(() => Promise.resolve([])),
    fetchTagTypesForAsset: jest.fn(() => Promise.resolve([])),
    fetchDatabase: jest.fn(),
    updateAsset: jest.fn(),
}));
jest.mock("../../services/ComplianceService", () => ({
    bindableSchemas: jest.requireActual("../../services/ComplianceService").bindableSchemas,
    liveDatabaseId: jest.requireActual("../../services/ComplianceService").liveDatabaseId,
    fetchComplianceSchemas: jest.fn(),
    fetchComplianceState: jest.fn(),
    bindSchemaToAsset: jest.fn(),
    unbindSchemaFromAsset: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => false }),
}));

const { updateAsset, fetchDatabase } = jest.requireMock("../../services/APIService");

const cap = (id: string, available = true) => ({
    id,
    kind: "optIn",
    label: `Label ${id}`,
    description: `Description ${id}`,
    filesConsidered: [],
    produces: [],
    removalEffect: `Removing ${id} keeps its outputs.`,
    available,
});

const baseAsset = {
    assetId: "asset1",
    assetName: "model",
    databaseId: "db1",
    description: "a model",
    isDistributable: true,
    tags: ["t1"],
};

const mount = (asset: any, registry: any[] = [cap("probeA"), cap("probeB")]) => {
    const onComplete = jest.fn();
    render(
        <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
            <MemoryRouter>
                <UpdateAsset
                    asset={asset}
                    isOpen={true}
                    onClose={jest.fn()}
                    onComplete={onComplete}
                />
            </MemoryRouter>
        </RuntimeConfigContext.Provider>
    );
    return { onComplete };
};

const checkbox = (id: string) =>
    within(screen.getByTestId(`capability-${id}`)).getByRole("checkbox") as HTMLInputElement;
const waitForControl = async () => {
    await waitFor(() => expect(screen.getByTestId("asset-capabilities-control")).toBeTruthy());
};
const submit = () =>
    fireEvent.click(screen.getByRole("button", { name: `Update ${Synonyms.Asset}` }));

beforeEach(() => {
    jest.clearAllMocks();
    jest.spyOn(console, "log").mockImplementation(() => undefined);
    fetchDatabase.mockResolvedValue({
        databaseId: "db1",
        allowedAssetCapabilities: ["probeA"],
        defaultAssetCapabilities: [],
    });
    updateAsset.mockResolvedValue([true, "ok"]);
});

describe("UpdateAsset capabilities", () => {
    test("an unchanged control sends no assetCapabilities key", async () => {
        mount({ ...baseAsset, assetCapabilities: [] });
        await waitForControl();
        // Change another field only.
        const input = screen
            .getByTestId("assetid-input")
            .querySelector("input") as HTMLInputElement;
        fireEvent.change(input, { target: { value: "renamed" } });
        submit();
        await waitFor(() => expect(updateAsset).toHaveBeenCalledTimes(1));
        const body = updateAsset.mock.calls[0][0].updateData;
        expect(body).not.toHaveProperty("assetCapabilities");
        expect(body).not.toHaveProperty("tags");
    });

    test("a capability-only change sends the update and calls onComplete", async () => {
        const { onComplete } = mount({ ...baseAsset, assetCapabilities: [] });
        await waitForControl();
        fireEvent.click(checkbox("probeA"));
        submit();
        await waitFor(() => expect(updateAsset).toHaveBeenCalledTimes(1));
        expect(updateAsset.mock.calls[0][0].updateData.assetCapabilities).toEqual(["probeA"]);
        await waitFor(() => expect(onComplete).toHaveBeenCalled());
    });

    test("a capability-only change sends no tags key", async () => {
        mount({ ...baseAsset, assetCapabilities: [] });
        await waitForControl();
        fireEvent.click(checkbox("probeA"));
        submit();
        await waitFor(() => expect(updateAsset).toHaveBeenCalledTimes(1));
        expect(updateAsset.mock.calls[0][0].updateData).not.toHaveProperty("tags");
    });

    test("an id the database does not allow cannot be added", async () => {
        mount({ ...baseAsset, assetCapabilities: [] });
        await waitForControl();
        expect(screen.getByTestId("capability-probeA")).toBeInTheDocument();
        expect(screen.queryByTestId("capability-probeB")).toBeNull();
    });

    test("a stored unavailable id stays in the sent list", async () => {
        mount({ ...baseAsset, assetCapabilities: ["gone"] }, [cap("probeA"), cap("gone", false)]);
        await waitForControl();
        fireEvent.click(checkbox("probeA"));
        submit();
        await waitFor(() => expect(updateAsset).toHaveBeenCalledTimes(1));
        expect(updateAsset.mock.calls[0][0].updateData.assetCapabilities).toEqual([
            "gone",
            "probeA",
        ]);
    });

    test("a stored id outside the allowed list stays listed and removable", async () => {
        mount({ ...baseAsset, assetCapabilities: ["probeB"] });
        await waitForControl();
        expect(screen.getByTestId("capability-probeB")).toBeInTheDocument();
        fireEvent.click(checkbox("probeB"));
        fireEvent.click(screen.getByTestId("capability-remove-confirm"));
        submit();
        await waitFor(() => expect(updateAsset).toHaveBeenCalledTimes(1));
        expect(updateAsset.mock.calls[0][0].updateData.assetCapabilities).toEqual([]);
    });

    test("a refusal carrying a capability code shows its message at the control and in the status", async () => {
        updateAsset.mockResolvedValue([
            false,
            "Capability probeA is not available.",
            400,
            "CAPABILITY_NOT_AVAILABLE_FOR_ASSET",
        ]);
        mount({ ...baseAsset, assetCapabilities: [] });
        await waitForControl();
        fireEvent.click(checkbox("probeA"));
        submit();
        await waitFor(() =>
            expect(
                screen.getAllByText(/Capability probeA is not available\./).length
            ).toBeGreaterThan(1)
        );
    });

    test("a refusal without a capability code shows in the status area only", async () => {
        updateAsset.mockResolvedValue([false, "Not allowed to use probeA.", 403]);
        mount({ ...baseAsset, assetCapabilities: [] });
        await waitForControl();
        fireEvent.click(checkbox("probeA"));
        submit();
        await waitFor(() =>
            expect(screen.getAllByText(/Not allowed to use probeA\./).length).toBeGreaterThan(0)
        );
        expect(screen.getByText(/Your role does not allow editing/)).toBeInTheDocument();
        // One copy only: the status area. No copy sits at the control.
        expect(screen.getAllByText(/Not allowed to use probeA\./)).toHaveLength(1);
    });

    test("an empty registry adds no control and makes no database request", async () => {
        mount({ ...baseAsset }, []);
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
        expect(screen.queryByTestId("asset-capabilities-control")).toBeNull();
        expect(fetchDatabase).not.toHaveBeenCalled();
    });
});

describe("UpdateAsset database read", () => {
    const renderWith = (isOpen: boolean, registry: any[]) =>
        render(
            <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
                <MemoryRouter>
                    <UpdateAsset
                        asset={{ ...baseAsset, assetCapabilities: [] }}
                        isOpen={isOpen}
                        onClose={jest.fn()}
                        onComplete={jest.fn()}
                    />
                </MemoryRouter>
            </RuntimeConfigContext.Provider>
        );

    test("a closed modal renders no capability control in the DOM", async () => {
        renderWith(false, [cap("probeA")]);
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 20));
        });
        expect(screen.queryByTestId("asset-capabilities-control")).toBeNull();
        expect(screen.queryByTestId("capability-probeA")).toBeNull();
    });

    test("a closed modal makes no database request, whatever the registry holds", async () => {
        renderWith(false, [cap("probeA")]);
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 20));
        });
        expect(fetchDatabase).not.toHaveBeenCalled();
    });

    test("opening the modal reads the database once, and closing and reopening reads it again", async () => {
        const view = renderWith(false, [cap("probeA")]);
        view.rerender(
            <RuntimeConfigContext.Provider value={{ assetCapabilities: [cap("probeA")] }}>
                <MemoryRouter>
                    <UpdateAsset
                        asset={{ ...baseAsset, assetCapabilities: [] }}
                        isOpen={true}
                        onClose={jest.fn()}
                        onComplete={jest.fn()}
                    />
                </MemoryRouter>
            </RuntimeConfigContext.Provider>
        );
        await waitFor(() => expect(fetchDatabase).toHaveBeenCalledTimes(1));
        view.rerender(
            <RuntimeConfigContext.Provider value={{ assetCapabilities: [cap("probeA")] }}>
                <MemoryRouter>
                    <UpdateAsset
                        asset={{ ...baseAsset, assetCapabilities: [] }}
                        isOpen={false}
                        onClose={jest.fn()}
                        onComplete={jest.fn()}
                    />
                </MemoryRouter>
            </RuntimeConfigContext.Provider>
        );
        view.rerender(
            <RuntimeConfigContext.Provider value={{ assetCapabilities: [cap("probeA")] }}>
                <MemoryRouter>
                    <UpdateAsset
                        asset={{ ...baseAsset, assetCapabilities: [] }}
                        isOpen={true}
                        onClose={jest.fn()}
                        onComplete={jest.fn()}
                    />
                </MemoryRouter>
            </RuntimeConfigContext.Provider>
        );
        await waitFor(() => expect(fetchDatabase).toHaveBeenCalledTimes(2));
    });
});

describe("update() defaults", () => {
    test("called with two arguments it sends tags and no assetCapabilities", async () => {
        await update({ ...baseAsset, assetCapabilities: ["probeA"] }, jest.fn());
        const body = updateAsset.mock.calls[0][0].updateData;
        expect(body.tags).toEqual(["t1"]);
        expect(body).not.toHaveProperty("assetCapabilities");
    });
    test("capabilitiesChanged ignores order and absence", () => {
        expect(
            capabilitiesChanged(
                { assetCapabilities: ["b", "a"] },
                { assetCapabilities: ["a", "b"] }
            )
        ).toBe(false);
        expect(capabilitiesChanged({}, { assetCapabilities: [] })).toBe(false);
        expect(capabilitiesChanged({ assetCapabilities: ["a"] }, {})).toBe(true);
    });
});
