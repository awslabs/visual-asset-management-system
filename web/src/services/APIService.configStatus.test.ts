/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The configuration error screen names the HTTP status the config endpoint answered with. HTTP/2
 * carries no reason phrase, so an empty status text must not leave "()" after the status.
 */

jest.mock("../utils/sessionManager", () => ({
    ensureValidSession: jest.fn(),
    logoutExpired: jest.fn(),
}));
jest.mock("../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: jest.fn(),
}));

import { getAmplifyConfig } from "./APIService";

const answerWith = (status: number, statusText: string) => {
    (global as any).fetch = jest.fn().mockResolvedValue({ ok: false, status, statusText });
};

describe("getAmplifyConfig HTTP error message", () => {
    beforeEach(() => {
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    it("keeps the status text when the server sends one", async () => {
        answerWith(403, "Forbidden");
        const result: any = await getAmplifyConfig();
        expect(result._errorMessage).toContain("The server returned HTTP 403 (Forbidden).");
    });

    it("leaves out the parentheses when the status text is empty", async () => {
        answerWith(403, "");
        const result: any = await getAmplifyConfig();
        expect(result._errorMessage).toContain("The server returned HTTP 403.");
        expect(result._errorMessage).not.toContain("()");
    });
});
