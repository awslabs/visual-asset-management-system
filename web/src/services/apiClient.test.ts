/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient, ApiError, isRequestBlocked } from "./apiClient";

const mockEnsure = jest.fn();
const mockLogout = jest.fn();
jest.mock("../utils/sessionManager", () => ({
    ensureValidSession: (...a: any[]) => mockEnsure(...a),
    logoutExpired: (...a: any[]) => mockLogout(...a),
}));
const mockHeader = jest.fn();
jest.mock("../utils/authTokenUtils", () => ({
    getDualAuthorizationHeader: (...a: any[]) => mockHeader(...a),
}));

function jsonResponse(status: number, body: any, headers: Record<string, string> = {}): Response {
    return {
        ok: status >= 200 && status < 300,
        status,
        statusText: `HTTP ${status}`,
        headers: { get: (k: string) => headers[k] ?? null },
        json: async () => body,
        text: async () => JSON.stringify(body),
    } as unknown as Response;
}

describe("apiClient backstop", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        localStorage.setItem("api_path", "https://api.example.test/");
        mockHeader.mockResolvedValue("Bearer good");
    });

    it("returns JSON on success", async () => {
        (global.fetch as any) = jest.fn().mockResolvedValue(jsonResponse(200, { ok: 1 }));
        await expect(apiClient.get("thing")).resolves.toEqual({ ok: 1 });
    });

    it("on 403 with a DEAD session: logs out and throws", async () => {
        (global.fetch as any) = jest
            .fn()
            .mockResolvedValue(jsonResponse(403, { message: "Not Authorized" }));
        mockEnsure.mockResolvedValue(false);
        await expect(apiClient.get("thing")).rejects.toBeInstanceOf(ApiError);
        expect(mockLogout).toHaveBeenCalledTimes(1);
    });

    it("on 403 with an ALIVE session: surfaces error, no logout, no refresh, no retry", async () => {
        // Negative control for the 401 retry below: a Casbin denial is a decision on an
        // accepted token, so it must never be refreshed or double-sent.
        const fetchMock = jest
            .fn()
            .mockResolvedValue(jsonResponse(403, { message: "Not Authorized" }));
        (global.fetch as any) = fetchMock;
        mockEnsure.mockResolvedValue(true);
        await expect(apiClient.get("thing")).rejects.toMatchObject({ status: 403 });
        expect(mockLogout).not.toHaveBeenCalled();
        expect(mockEnsure).toHaveBeenCalledWith(false); // no forced refresh
        expect(fetchMock).toHaveBeenCalledTimes(1); // surfaced, not retried
    });

    it("treats 401 the same as 403 (dead → logout)", async () => {
        (global.fetch as any) = jest.fn().mockResolvedValue(jsonResponse(401, {}));
        mockEnsure.mockResolvedValue(false);
        await expect(apiClient.get("thing")).rejects.toBeInstanceOf(ApiError);
        expect(mockLogout).toHaveBeenCalledTimes(1);
    });

    it("when the token fetch throws and session is alive: retries once and succeeds", async () => {
        mockHeader
            .mockRejectedValueOnce(new Error("no token"))
            .mockResolvedValueOnce("Bearer refreshed");
        mockEnsure.mockResolvedValue(true);
        (global.fetch as any) = jest.fn().mockResolvedValue(jsonResponse(200, { ok: 2 }));
        await expect(apiClient.get("thing")).resolves.toEqual({ ok: 2 });
    });

    it("when the token fetch throws and session is dead: logs out and throws", async () => {
        mockHeader.mockRejectedValue(new Error("no token"));
        mockEnsure.mockResolvedValue(false);
        (global.fetch as any) = jest.fn();
        await expect(apiClient.get("thing")).rejects.toBeTruthy();
        expect(mockLogout).toHaveBeenCalledTimes(1);
    });

    it("non-auth errors (500) surface without touching the session", async () => {
        (global.fetch as any) = jest.fn().mockResolvedValue(jsonResponse(500, { message: "boom" }));
        await expect(apiClient.get("thing")).rejects.toMatchObject({ status: 500 });
        expect(mockEnsure).not.toHaveBeenCalled();
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("token fetch throws twice with an ALIVE session: retries once then throws (no third attempt)", async () => {
        mockHeader.mockRejectedValue(new Error("no token"));
        mockEnsure.mockResolvedValue(true);
        (global.fetch as any) = jest.fn();
        await expect(apiClient.get("thing")).rejects.toThrow("no token");
        expect(mockHeader).toHaveBeenCalledTimes(2); // initial attempt + exactly one retry
        expect(global.fetch as any).not.toHaveBeenCalled(); // never reached fetch
    });

    it("on 401 with an ALIVE session: forces a refresh and retries once with a rebuilt header", async () => {
        // The token was valid when the header was built and expired by the time the
        // authorizer validated it. ensureValidSession must be asked to FORCE a refresh
        // (the stored expiry still reads valid), and the retry must carry the new token.
        mockHeader.mockReset();
        mockHeader
            .mockResolvedValueOnce("Bearer stale")
            .mockResolvedValueOnce("Bearer fresh")
            .mockResolvedValue("Bearer fresh");
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(jsonResponse(401, { message: "Unauthorized" }))
            .mockResolvedValueOnce(jsonResponse(200, { ok: 4 }));
        (global.fetch as any) = fetchMock;
        mockEnsure.mockResolvedValue(true);

        await expect(apiClient.get("thing")).resolves.toEqual({ ok: 4 });
        expect(mockEnsure).toHaveBeenCalledWith(true); // forced refresh, not a plain check
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(fetchMock.mock.calls[0][1].headers.Authorization).toBe("Bearer stale");
        expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer fresh");
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on 401 for a POST: re-sends the same body once after the refresh (#1212)", async () => {
        // The authorizer answers an expired token with 401 before the handler runs, so a
        // write is safe to re-send exactly once with its original body.
        mockHeader.mockReset();
        mockHeader.mockResolvedValueOnce("Bearer stale").mockResolvedValue("Bearer fresh");
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(jsonResponse(401, { message: "Unauthorized" }))
            .mockResolvedValueOnce(jsonResponse(200, { created: true }));
        (global.fetch as any) = fetchMock;
        mockEnsure.mockResolvedValue(true);

        await expect(apiClient.post("thing", { body: { name: "n1" } })).resolves.toEqual({
            created: true,
        });
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(fetchMock.mock.calls[1][1].method).toBe("POST");
        expect(fetchMock.mock.calls[1][1].body).toBe(JSON.stringify({ name: "n1" }));
        expect(fetchMock.mock.calls[1][1].headers.Authorization).toBe("Bearer fresh");
    });

    it("on the authorizer's 403 deny (e.g. an IP restriction): no refresh, no re-send (#1212)", async () => {
        // From 2.7.0 the authorizer's Deny means the credential was accepted and refused
        // (IP not allowed, no roles); a new token cannot change it.
        const fetchMock = jest.fn().mockResolvedValue(
            jsonResponse(403, {
                message: "User is not authorized to access this resource with an explicit deny",
            })
        );
        (global.fetch as any) = fetchMock;
        mockEnsure.mockResolvedValue(true);
        await expect(apiClient.get("thing")).rejects.toMatchObject({ status: 403 });
        expect(mockEnsure).toHaveBeenCalledWith(false);
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on a repeated 401 with an ALIVE session: surfaces after exactly one retry", async () => {
        const fetchMock = jest.fn().mockResolvedValue(jsonResponse(401, { message: "Expired" }));
        (global.fetch as any) = fetchMock;
        mockEnsure.mockResolvedValue(true);
        await expect(apiClient.get("thing")).rejects.toMatchObject({ status: 401 });
        expect(fetchMock).toHaveBeenCalledTimes(2); // initial + one retry, then surfaced
        // The second pass must not force another refresh — that would be one refresh per
        // attempt on a genuinely unauthorized request.
        expect(mockEnsure).toHaveBeenNthCalledWith(2, false);
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on 429 (WAF/API-GW throttle): retries once after Retry-After, never touches the session", async () => {
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(
                jsonResponse(429, { message: "Rate limit exceeded" }, { "Retry-After": "0" })
            )
            .mockResolvedValueOnce(jsonResponse(200, { ok: 3 }));
        (global.fetch as any) = fetchMock;
        await expect(apiClient.get("thing")).resolves.toEqual({ ok: 3 });
        expect(fetchMock).toHaveBeenCalledTimes(2); // throttled once, retried, succeeded
        expect(mockEnsure).not.toHaveBeenCalled(); // NOT treated as an auth failure
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on 429: waits out a 60s Retry-After before the single retry", async () => {
        const waits: number[] = [];
        const timeoutSpy = jest.spyOn(global, "setTimeout").mockImplementation(((
            fn: () => void,
            ms?: number
        ) => {
            waits.push(ms ?? 0);
            fn();
            return 0;
        }) as any);
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(
                jsonResponse(429, { message: "Rate limit exceeded" }, { "Retry-After": "60" })
            )
            .mockResolvedValueOnce(jsonResponse(200, { ok: 4 }));
        (global.fetch as any) = fetchMock;
        try {
            await expect(apiClient.get("thing")).resolves.toEqual({ ok: 4 });
        } finally {
            timeoutSpy.mockRestore();
        }
        expect(fetchMock).toHaveBeenCalledTimes(2);
        expect(waits).toContain(60000);
    });

    it("on repeated 429: surfaces a 429 ApiError after the single retry, no logout", async () => {
        const fetchMock = jest
            .fn()
            .mockResolvedValue(
                jsonResponse(429, { message: "Rate limit exceeded" }, { "Retry-After": "0" })
            );
        (global.fetch as any) = fetchMock;
        await expect(apiClient.get("thing")).rejects.toMatchObject({ status: 429 });
        expect(fetchMock).toHaveBeenCalledTimes(2); // initial + one retry, then surfaced
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on 429 with retryOnThrottle: false: throws the 429 ApiError at once, never touches the session", async () => {
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(
                jsonResponse(429, { message: "Too many queries" }, { "Retry-After": "0" })
            );
        (global.fetch as any) = fetchMock;
        await expect(
            apiClient.post("thing", { body: {}, retryOnThrottle: false })
        ).rejects.toMatchObject({ status: 429, body: { message: "Too many queries" } });
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(mockEnsure).not.toHaveBeenCalled();
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on 429 with retryOnThrottle: true: keeps the single retry", async () => {
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(
                jsonResponse(429, { message: "Rate limit exceeded" }, { "Retry-After": "0" })
            )
            .mockResolvedValueOnce(jsonResponse(200, { ok: 5 }));
        (global.fetch as any) = fetchMock;
        await expect(apiClient.post("thing", { body: {}, retryOnThrottle: true })).resolves.toEqual(
            { ok: 5 }
        );
        expect(fetchMock).toHaveBeenCalledTimes(2);
    });

    it("does not send retryOnThrottle to the service", async () => {
        const fetchMock = jest.fn().mockResolvedValueOnce(jsonResponse(200, { ok: 6 }));
        (global.fetch as any) = fetchMock;
        await apiClient.post("thing", { body: { a: 1 }, retryOnThrottle: false });
        const [url, init] = fetchMock.mock.calls[0];
        expect(String(url)).not.toContain("retryOnThrottle");
        expect(JSON.stringify(init)).not.toContain("retryOnThrottle");
    });

    it("on 503 with retryUnavailable: asks again after Retry-After, a bounded number of times", async () => {
        const unavailable = () =>
            jsonResponse(503, { message: "Being prepared" }, { "Retry-After": "0" });
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(unavailable())
            .mockResolvedValueOnce(unavailable())
            .mockResolvedValueOnce(jsonResponse(200, { ok: 5 }));
        (global.fetch as any) = fetchMock;
        await expect(apiClient.get("thing", { retryUnavailable: 2 })).resolves.toEqual({ ok: 5 });
        expect(fetchMock).toHaveBeenCalledTimes(3);

        const stuck = jest.fn().mockResolvedValue(unavailable());
        (global.fetch as any) = stuck;
        await expect(apiClient.get("thing", { retryUnavailable: 2 })).rejects.toMatchObject({
            status: 503,
        });
        expect(stuck).toHaveBeenCalledTimes(3); // the first send and two retries
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("on 503 with retryUnavailable: a 429 retry in between does not restart the count", async () => {
        const fetchMock = jest
            .fn()
            .mockResolvedValueOnce(
                jsonResponse(503, { message: "Being prepared" }, { "Retry-After": "0" })
            )
            .mockResolvedValueOnce(
                jsonResponse(429, { message: "Rate limit exceeded" }, { "Retry-After": "0" })
            )
            .mockResolvedValue(
                jsonResponse(503, { message: "Being prepared" }, { "Retry-After": "0" })
            );
        (global.fetch as any) = fetchMock;
        await expect(apiClient.get("thing", { retryUnavailable: 2 })).rejects.toMatchObject({
            status: 503,
        });
        // 503 (first retry), 429 (its one retry), 503 (second retry), 503 (surfaced)
        expect(fetchMock).toHaveBeenCalledTimes(4);
    });

    it("on 503 with retryUnavailable: adds up to 10 percent jitter to the Retry-After wait", async () => {
        const waits: number[] = [];
        const timeoutSpy = jest.spyOn(global, "setTimeout").mockImplementation(((
            fn: () => void,
            ms?: number
        ) => {
            waits.push(ms ?? 0);
            fn();
            return 0 as any;
        }) as any);
        const randomSpy = jest.spyOn(Math, "random").mockReturnValue(1);
        try {
            (global.fetch as any) = jest
                .fn()
                .mockResolvedValueOnce(
                    jsonResponse(503, { message: "Being prepared" }, { "Retry-After": "10" })
                )
                .mockResolvedValueOnce(jsonResponse(200, { ok: 1 }));
            await expect(apiClient.get("thing", { retryUnavailable: 1 })).resolves.toEqual({
                ok: 1,
            });
            expect(waits).toContain(11000);
        } finally {
            timeoutSpy.mockRestore();
            randomSpy.mockRestore();
        }
    });

    it("on 503 without retryUnavailable: surfaces at once", async () => {
        const fetchMock = jest
            .fn()
            .mockResolvedValue(
                jsonResponse(503, { message: "Unavailable" }, { "Retry-After": "0" })
            );
        (global.fetch as any) = fetchMock;
        await expect(apiClient.get("thing")).rejects.toMatchObject({ status: 503 });
        expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it("flattens a structured 400 message (triggerTemplateErrors) into readable lines", async () => {
        const body = {
            message: {
                triggerTemplateErrors: [
                    "template 'X' (pipeline 'Y') is chosen as a trigger default but has required tag(s) with no default value: q.",
                ],
            },
        };
        (global.fetch as any) = jest.fn().mockResolvedValue(jsonResponse(400, body));
        mockEnsure.mockResolvedValue(true);
        await expect(apiClient.post("thing", { body: {} })).rejects.toMatchObject({
            status: 400,
            message: expect.stringContaining("required tag"),
        });
        // The raw structured body is preserved on the error for callers that want it.
        await apiClient
            .post("thing", { body: {} })
            .catch((e: ApiError) => expect(e.message).not.toContain("[object Object]"));
    });
});

describe("a request the deployment's AWS WAF web ACL blocked", () => {
    // The body of the REST API's WAF_FILTERED gateway response.
    const BLOCKED = {
        message: "Request blocked by the deployment's AWS WAF web ACL",
        blockedBy: "waf",
        requestId: "r-1",
    };

    beforeEach(() => {
        jest.clearAllMocks();
        localStorage.setItem("api_path", "https://api.example.test/");
        mockHeader.mockResolvedValue("Bearer good");
        mockEnsure.mockResolvedValue(true);
    });

    it("names the web ACL and the request ID, after one send and no refresh", async () => {
        const fetchMock = jest.fn().mockResolvedValue(jsonResponse(403, BLOCKED));
        (global.fetch as any) = fetchMock;
        const error = await apiClient.get("thing").catch((e) => e);
        expect(error).toBeInstanceOf(ApiError);
        expect(error.status).toBe(403);
        expect(error.message).toBe(
            "Request blocked by the deployment's AWS WAF web ACL (request ID r-1)"
        );
        expect(isRequestBlocked(error)).toBe(true);
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(mockEnsure).toHaveBeenCalledWith(false);
        expect(mockLogout).not.toHaveBeenCalled();
    });

    it("keeps the message alone when the body names no request ID", async () => {
        for (const requestId of [undefined, "", 7]) {
            (global.fetch as any) = jest
                .fn()
                .mockResolvedValue(jsonResponse(403, { ...BLOCKED, requestId }));
            const error = await apiClient.get("thing").catch((e) => e);
            expect(error.message).toBe(BLOCKED.message);
            expect(isRequestBlocked(error)).toBe(true);
        }
    });

    it("reads the marker only on a 403", async () => {
        (global.fetch as any) = jest.fn().mockResolvedValue(jsonResponse(400, BLOCKED));
        const error = await apiClient.get("thing").catch((e) => e);
        expect(error.message).toBe(BLOCKED.message);
        expect(isRequestBlocked(error)).toBe(false);
    });

    it("is not a block for a Casbin denial, or for an error that is not an ApiError", async () => {
        (global.fetch as any) = jest
            .fn()
            .mockResolvedValue(jsonResponse(403, { message: "Not Authorized" }));
        const denial = await apiClient.get("thing").catch((e) => e);
        expect(denial.message).toBe("Not Authorized");
        expect(isRequestBlocked(denial)).toBe(false);
        expect(isRequestBlocked({ status: 403, body: BLOCKED, message: "x" })).toBe(false);
        expect(isRequestBlocked(new Error(BLOCKED.message))).toBe(false);
        expect(isRequestBlocked(undefined)).toBe(false);
        expect(isRequestBlocked(null)).toBe(false);
    });
});
