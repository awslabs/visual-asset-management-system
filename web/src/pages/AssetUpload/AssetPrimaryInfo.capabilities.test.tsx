/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The capability control of the create-asset form. The registry comes from the runtime config, the
 * allowed and default ids from the chosen database's API record. The control waits for that read,
 * preselects the database's defaults, leaves the choice out of the create body until the user changes
 * it, and drops the choice when the database changes.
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

describe("create-asset form capabilities", () => {
    it("offers the database's allowed ids, preselects its defaults and omits the choice until changed", async () => {
        const state = mount();
        await waitFor(() => expect(screen.getByTestId("capability-probeA")).toBeInTheDocument());
        expect(checkbox("probeA").checked).toBe(true);
        expect(checkbox("probeB").checked).toBe(false);
        const body = await createBody(state());
        expect(body).not.toHaveProperty("assetCapabilities");
    });

    it("lists a registry entry from the runtime config even when the cache holds none", async () => {
        fetchDatabase.mockResolvedValue({
            ...DB,
            allowedAssetCapabilities: ["probeCap"],
            defaultAssetCapabilities: [],
        });
        mount([cap("probeCap")]);
        await waitFor(() => expect(screen.getByTestId("capability-probeCap")).toBeInTheDocument());
    });

    it("sends the explicit list, including an empty one, once changed", async () => {
        const state = mount();
        await waitFor(() => expect(screen.getByTestId("capability-probeA")).toBeInTheDocument());
        fireEvent.click(checkbox("probeB"));
        expect(state().assetCapabilities).toEqual(["probeA", "probeB"]);
        fireEvent.click(checkbox("probeA"));
        fireEvent.click(checkbox("probeB"));
        expect(state().assetCapabilities).toEqual([]);
        expect((await createBody(state())).assetCapabilities).toEqual([]);
    });

    it("drops the choice when the database changes", async () => {
        const state = mount();
        await waitFor(() => expect(screen.getByTestId("capability-probeA")).toBeInTheDocument());
        fireEvent.click(checkbox("probeB"));
        expect(state().assetCapabilities).toEqual(["probeA", "probeB"]);
        fetchDatabase.mockResolvedValue({
            ...DB,
            databaseId: "db2",
            defaultAssetCapabilities: ["probeB"],
        });
        fireEvent.click(screen.getByText("switch database"));
        await waitFor(() => expect(checkbox("probeB").checked).toBe(true));
        expect(checkbox("probeA").checked).toBe(false);
        expect(state().assetCapabilities).toBeUndefined();
    });

    it("waits for the database read, and stays hidden when it fails", async () => {
        let resolve: (v: unknown) => void = () => undefined;
        fetchDatabase.mockReturnValue(new Promise((r) => (resolve = r)));
        const state = mount();
        await act(async () => {
            await new Promise((r) => setTimeout(r, 10));
        });
        expect(screen.queryByTestId("asset-capabilities-control")).toBeNull();
        await act(async () => resolve("Not Authorized"));
        expect(screen.queryByTestId("asset-capabilities-control")).toBeNull();
        expect(state().assetCapabilities).toBeUndefined();
        expect(await createBody(state())).not.toHaveProperty("assetCapabilities");
    });

    it("makes no database request and shows no control for an empty registry", async () => {
        mount([]);
        await act(async () => {
            await new Promise((r) => setTimeout(r, 10));
        });
        expect(fetchDatabase).not.toHaveBeenCalled();
        expect(screen.queryByTestId("asset-capabilities-control")).toBeNull();
    });
});
