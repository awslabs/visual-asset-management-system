/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** A request that opts in pauses on a dead session instead of redirecting to the sign-in page (#2930). */

import { SignInRequiredError, apiClient } from "./apiClient";
import { getDualAuthorizationHeader } from "../utils/authTokenUtils";
import { logoutExpired } from "../utils/sessionManager";

jest.mock("../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(() => Promise.resolve("Bearer t")),
    ensureSessionValid: jest.fn(() => Promise.resolve(false)),
    getCurrentTokenExpiryMs: jest.fn(),
    MISSING_USER_ID_CLAIM_KEY: "auth_missing_user_id_claim",
}));
jest.mock("./appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ api: "https://api.example.test/" })) },
}));
jest.mock("../utils/sessionManager", () => ({
    ensureValidSession: jest.fn(() => Promise.resolve(false)),
    logoutExpired: jest.fn(() => Promise.resolve()),
}));

describe("apiClient pauseOnSignIn", () => {
    const originalFetch = global.fetch;
    afterEach(() => {
        global.fetch = originalFetch;
        jest.clearAllMocks();
    });

    it("throws SignInRequiredError and does not log out when the token fetch fails on a dead session", async () => {
        (getDualAuthorizationHeader as jest.Mock).mockRejectedValueOnce(new Error("no token"));
        global.fetch = jest.fn() as any;
        await expect(
            apiClient.get("uploads/sessions", { pauseOnSignIn: true })
        ).rejects.toBeInstanceOf(SignInRequiredError);
        expect(logoutExpired).not.toHaveBeenCalled();
        expect(global.fetch).not.toHaveBeenCalled();
    });

    it("throws SignInRequiredError on a 401 the refresh cannot fix", async () => {
        global.fetch = jest.fn(async () => ({
            ok: false,
            status: 401,
            headers: new Headers(),
            json: async () => ({ message: "expired" }),
        })) as any;
        await expect(
            apiClient.get("uploads/sessions", { pauseOnSignIn: true })
        ).rejects.toBeInstanceOf(SignInRequiredError);
        expect(logoutExpired).not.toHaveBeenCalled();
    });

    it("still signs the user out for a request that did not opt in", async () => {
        global.fetch = jest.fn(async () => ({
            ok: false,
            status: 401,
            headers: new Headers(),
            json: async () => ({ message: "expired" }),
        })) as any;
        await expect(apiClient.get("assets")).rejects.toThrow("expired");
        expect(logoutExpired).toHaveBeenCalled();
    });
});
