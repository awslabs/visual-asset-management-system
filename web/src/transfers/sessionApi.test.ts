/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { createUploadSession } from "../services/UploadSessionService";
import { sessionApi } from "./sessionApi";

jest.mock("../services/UploadSessionService", () => ({
    createUploadSession: jest.fn(),
    getUploadSession: jest.fn(),
}));

const create = createUploadSession as jest.Mock;
const body = {
    databaseId: "db",
    assetId: "a",
    completionMode: "autoMove" as const,
    clientRequestId: "r1",
};
const unavailable = () =>
    [
        false,
        "The service is unavailable",
        503,
        Object.assign(new Error("busy"), { status: 503 }),
    ] as const;

describe("sessionApi.create (W6-D2)", () => {
    beforeEach(() => {
        jest.useFakeTimers();
        create.mockReset();
    });
    afterEach(() => jest.useRealTimers());

    it("gives up on a server that stays unavailable after 3 calls and about 10 seconds", async () => {
        create.mockResolvedValue(unavailable());
        const outcome = sessionApi.create(body).then(
            () => "created",
            (error) => error
        );
        // A bounded wait: far less than the 90 seconds the unbounded retries took.
        await jest.advanceTimersByTimeAsync(12_000);
        const error = await outcome;
        expect(error).toMatchObject({ status: 503 });
        expect(create).toHaveBeenCalledTimes(3);
    });

    it("leaves the retries to the bound: the service call retries nothing itself", async () => {
        create.mockResolvedValue([true, { sessionId: "s1" }]);
        const done = sessionApi.create(body);
        // The shared pacer may still be slowed by the case above: let its wait pass.
        await jest.advanceTimersByTimeAsync(30_000);
        await done;
        expect(create).toHaveBeenCalledWith(body, { retryUnavailable: 0 });
    });
});
