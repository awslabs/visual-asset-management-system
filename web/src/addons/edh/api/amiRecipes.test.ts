/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "../../../services/apiClient";
import * as api from "./amiRecipes";
import {
    NETWORK_FAILURE_MESSAGE,
    WRITE_OUTCOME_UNKNOWN_MESSAGE,
} from "../../../services/networkFailure";

jest.mock("../../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
}));

describe("amiRecipes service", () => {
    beforeEach(() => jest.clearAllMocks());

    it("lists recipes and unwraps Items", async () => {
        (apiClient.get as jest.Mock).mockResolvedValue({ Items: [{ recipeId: "r" }] });
        expect(await api.listAmiRecipes()).toEqual([true, { Items: [{ recipeId: "r" }] }]);
        expect(apiClient.get).toHaveBeenCalledWith("addon/edh/admin/ami-recipes");
    });

    it("encodes the recipe id and version in every path", async () => {
        (apiClient.post as jest.Mock).mockResolvedValue({ version: 2 });
        (apiClient.del as jest.Mock).mockResolvedValue({ status: "RETIRED" });
        (apiClient.put as jest.Mock).mockResolvedValue({ recipeId: "a b" });
        await api.startAmiBuild("a b");
        expect(apiClient.post).toHaveBeenCalledWith("addon/edh/admin/ami-recipes/a%20b/builds", {});
        await api.registerAmiBuild("a b", 2);
        expect(apiClient.post).toHaveBeenCalledWith(
            "addon/edh/admin/ami-recipes/a%20b/builds/2/register",
            {}
        );
        await api.retireAmiBuild("a b", 2);
        expect(apiClient.del).toHaveBeenCalledWith(
            "addon/edh/admin/ami-recipes/a%20b/builds/2",
            {}
        );
        await api.updateAmiRecipe("a b", { recipeId: "a b" } as any);
        expect(apiClient.put).toHaveBeenCalledWith("addon/edh/admin/ami-recipes/a%20b", {
            body: { recipeId: "a b" },
        });
    });

    it("reports a failed call as [false, message]", async () => {
        (apiClient.get as jest.Mock).mockRejectedValue(new Error("boom"));
        expect(await api.listAmiRecipes()).toEqual([false, "boom"]);
    });
});

describe("amiRecipes service: a request that got no response", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    it.each([
        ["createAmiRecipe", "post", () => api.createAmiRecipe({ recipeId: "r" } as any)],
        ["updateAmiRecipe", "put", () => api.updateAmiRecipe("r", { recipeId: "r" } as any)],
        ["deleteAmiRecipe", "del", () => api.deleteAmiRecipe("r")],
        ["startAmiBuild", "post", () => api.startAmiBuild("r")],
        ["registerAmiBuild", "post", () => api.registerAmiBuild("r", 2)],
        ["retireAmiBuild", "del", () => api.retireAmiBuild("r", 2)],
    ] as const)("%s says the change may have been carried out", async (_name, verb, call) => {
        (apiClient[verb] as jest.Mock).mockRejectedValue(new TypeError("Failed to fetch"));
        expect(await call()).toEqual([false, WRITE_OUTCOME_UNKNOWN_MESSAGE]);
    });

    it("the recipe and build lists keep the network message", async () => {
        (apiClient.get as jest.Mock).mockRejectedValue(new TypeError("Failed to fetch"));
        expect(await api.listAmiRecipes()).toEqual([false, NETWORK_FAILURE_MESSAGE]);
        expect(await api.listAmiBuilds("r")).toEqual([false, NETWORK_FAILURE_MESSAGE]);
    });
});
