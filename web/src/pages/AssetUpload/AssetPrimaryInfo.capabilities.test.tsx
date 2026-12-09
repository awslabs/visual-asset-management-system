/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The capability choice of the create-asset form. The registry comes from the runtime config, the
 * allowed and default ids from the chosen database's API record. The choice waits for that read and
 * has three ways: use the database's defaults (the create body omits the field), choose capabilities
 * (an explicit list that starts empty) or none (the body sends []). It restarts when the database
 * changes. No default is ticked on the client.
 */
import React from "react";
import { render, waitFor, screen, fireEvent, within, act } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { AssetPrimaryInfo, AssetDetailContext, assetDetailReducer } from "./AssetUpload";
import { RuntimeConfigContext } from "../../context/RuntimeConfigContext";
import { useAssetOperations } from "./hooks/useAssetOperations";

jest.mock("../../services/APIService", () => ({
    fetchTagTypesForAsset: jest.fn(() => Promise.resolve([])),
    fetchTagsForAsset: jest.fn(() => Promise.resolve([])),
    fetchAllDatabases: jest.fn().mockResolvedValue([]),
    fetchDatabase: jest.fn(),
}));
jest.mock("../../features/orchestration/permissions/useAllowedRoutes", () => ({
    useAllowedRoutes: () => ({ loading: false, can: () => false }),
}));
jest.mock("../../components/metadataV2", () => ({ MetadataContainer: () => null }));
jest.mock("../../components/selectors/DatabaseSelector", () => ({
    __esModule: true,
    default: () => null,
}));
jest.mock("../../components/asset/tabs/AssetLinksTab", () => ({ AssetLinksTab: () => null }));
jest.mock("./AssetUploadWorkflow", () => ({ __esModule: true, default: () => null }));
jest.mock("./onSubmit", () => ({
    __esModule: true,
    default: () => () => undefined,
    onUploadRetry: jest.fn(),
}));
jest.mock("localforage", () => ({
    setItem: jest.fn().mockResolvedValue(undefined),
    getItem: jest.fn().mockResolvedValue(null),
}));
const mockCreate = jest.fn();
jest.mock("../../services/AssetUploadService", () => ({
    __esModule: true,
    default: { createAsset: (...args: any[]) => mockCreate(...args) },
}));

const { fetchDatabase } = jest.requireMock("../../services/APIService");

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

const DB = {
    databaseId: "db1",
    allowedAssetCapabilities: ["probeA", "probeB"],
    defaultAssetCapabilities: ["probeA"],
};

/** Holds the reducer state so the control and the create body see real dispatches. */
const Harness = ({ initial, registry, onState }: any) => {
    const [state, dispatch] = React.useReducer(assetDetailReducer, initial);
    onState(state);
    return (
        <RuntimeConfigContext.Provider value={{ assetCapabilities: registry }}>
            <MemoryRouter>
                <AssetDetailContext.Provider
                    value={{ assetDetailState: state, assetDetailDispatch: dispatch } as any}
                >
                    <AssetPrimaryInfo setValid={() => undefined} showErrors={false} />
                    <button
                        onClick={() =>
                            dispatch({
                                type: "UPDATE_ASSET_DATABASE",
                                payload: { databaseId: "db2" },
                            })
                        }
                    >
                        switch database
                    </button>
                </AssetDetailContext.Provider>
            </MemoryRouter>
        </RuntimeConfigContext.Provider>
    );
};

const mount = (
    registry = [cap("probeA"), cap("probeB")],
    databaseId: string | undefined = "db1"
) => {
    let latest: any;
    render(
        <Harness
            initial={{ isMultiFile: false, isDistributable: true, databaseId }}
            registry={registry}
            onState={(s: any) => (latest = s)}
        />
    );
    return () => latest;
};

const checkbox = (id: string) =>
    within(screen.getByTestId(`capability-${id}`)).getByRole("checkbox") as HTMLInputElement;

const createBody = async (state: any) => {
    const ops = renderHookBody();
    await ops(state);
    return mockCreate.mock.calls[mockCreate.mock.calls.length - 1][0];
};
const renderHookBody = () => {
    let create: any;
    const Probe = () => {
        create = useAssetOperations().createAsset;
        return null;
    };
    render(<Probe />);
    return (state: any) => create({ ...state, assetId: "a", description: "desc" });
};

beforeEach(() => {
    jest.clearAllMocks();
    mockCreate.mockResolvedValue({});
    fetchDatabase.mockResolvedValue(DB);
});

const radio = (name: RegExp) => screen.getByRole("radio", { name }) as HTMLInputElement;

describe("create-asset form capabilities", () => {
    it("starts on the database defaults, names them as information, and omits the field", async () => {
        const state = mount();
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        expect(radio(/Use .* defaults/).checked).toBe(true);
        expect(screen.getByText(/VAMS applies the ones that are eligible/)).toBeInTheDocument();
        expect(screen.getByText(/Label probeA/)).toBeInTheDocument();
        // Nothing is ticked and no list control is shown until the user chooses.
        expect(screen.queryByTestId("capability-probeA")).toBeNull();
        expect(state().assetCapabilities).toBeUndefined();
        expect(await createBody(state())).not.toHaveProperty("assetCapabilities");
    });

    it("Choose capabilities starts empty and sends the explicit list", async () => {
        const state = mount();
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        fireEvent.click(radio(/Choose capabilities/));
        expect(checkbox("probeA").checked).toBe(false);
        expect(checkbox("probeB").checked).toBe(false);
        expect(state().assetCapabilities).toEqual([]);
        fireEvent.click(checkbox("probeB"));
        expect(state().assetCapabilities).toEqual(["probeB"]);
        expect((await createBody(state())).assetCapabilities).toEqual(["probeB"]);
    });

    it("None sends an empty list", async () => {
        const state = mount();
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        fireEvent.click(radio(/^None/));
        expect(state().assetCapabilities).toEqual([]);
        expect(await createBody(state())).toHaveProperty("assetCapabilities", []);
    });

    it("going back to the defaults omits the field again", async () => {
        const state = mount();
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        fireEvent.click(radio(/Choose capabilities/));
        fireEvent.click(checkbox("probeA"));
        fireEvent.click(radio(/Use .* defaults/));
        expect(state().assetCapabilities).toBeUndefined();
        expect(await createBody(state())).not.toHaveProperty("assetCapabilities");
    });

    it("offers only the database's allowed ids, and only available ones", async () => {
        fetchDatabase.mockResolvedValue({
            ...DB,
            allowedAssetCapabilities: ["probeA", "gone"],
            defaultAssetCapabilities: ["gone"],
        });
        mount([cap("probeA"), cap("probeB"), cap("gone", false)]);
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        fireEvent.click(radio(/Choose capabilities/));
        expect(screen.getByTestId("capability-probeA")).toBeInTheDocument();
        expect(screen.queryByTestId("capability-probeB")).toBeNull();
        expect(screen.queryByTestId("capability-gone")).toBeNull();
    });

    it("reads the registry from the runtime config provider", async () => {
        fetchDatabase.mockResolvedValue({
            ...DB,
            allowedAssetCapabilities: ["probeCap"],
            defaultAssetCapabilities: [],
        });
        mount([cap("probeCap")]);
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        fireEvent.click(radio(/Choose capabilities/));
        expect(screen.getByTestId("capability-probeCap")).toBeInTheDocument();
    });

    it("drops the choice when the database changes", async () => {
        const state = mount();
        await waitFor(() =>
            expect(screen.getByTestId("asset-capabilities-choice")).toBeInTheDocument()
        );
        fireEvent.click(radio(/Choose capabilities/));
        fireEvent.click(checkbox("probeB"));
        expect(state().assetCapabilities).toEqual(["probeB"]);
        fetchDatabase.mockResolvedValue({ ...DB, databaseId: "db2" });
        fireEvent.click(screen.getByText("switch database"));
        await waitFor(() => expect(radio(/Use .* defaults/).checked).toBe(true));
        expect(state().assetCapabilities).toBeUndefined();
    });

    it("waits for the database read, and stays hidden when it fails", async () => {
        let resolve: (v: unknown) => void = () => undefined;
        fetchDatabase.mockReturnValue(new Promise((r) => (resolve = r)));
        const state = mount();
        await act(async () => {
            await new Promise((r) => setTimeout(r, 10));
        });
        expect(screen.queryByTestId("asset-capabilities-choice")).toBeNull();
        await act(async () => resolve("Not Authorized"));
        expect(screen.queryByTestId("asset-capabilities-choice")).toBeNull();
        expect(state().assetCapabilities).toBeUndefined();
        expect(await createBody(state())).not.toHaveProperty("assetCapabilities");
    });

    it("makes no database request and shows no choice for an empty registry", async () => {
        mount([]);
        await act(async () => {
            await new Promise((r) => setTimeout(r, 10));
        });
        expect(fetchDatabase).not.toHaveBeenCalled();
        expect(screen.queryByTestId("asset-capabilities-choice")).toBeNull();
    });
});
