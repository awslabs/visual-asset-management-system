/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "../services/apiClient";
import { fetchUploadIncomplete, uploadIncompleteText } from "./uploadIncomplete";

jest.mock("../services/apiClient", () => ({ apiClient: { get: jest.fn() } }));
const get = apiClient.get as jest.Mock;

describe("fetchUploadIncomplete", () => {
    beforeEach(() => jest.clearAllMocks());

    it.each(["CANCELLED", "EXPIRED", "EXPIRING", "FAILED", "COMPLETED_WITH_ERRORS"])(
        "reports a newest session in %s",
        async (status) => {
            get.mockResolvedValue({ sessions: [{ uploadId: "u1", status }] });
            expect(await fetchUploadIncomplete("db", "a")).toMatchObject({
                uploadId: "u1",
                status,
            });
            expect(get).toHaveBeenCalledWith("uploads/sessions", {
                queryStringParameters: { databaseId: "db", assetId: "a", pageSize: "1" },
            });
        }
    );

    it.each(["OPEN", "COMPLETING", "COMPLETED"])("reports nothing for %s", async (status) => {
        get.mockResolvedValue({ sessions: [{ uploadId: "u1", status }] });
        expect(await fetchUploadIncomplete("db", "a")).toBeNull();
    });

    it("reports nothing without sessions or when the call fails", async () => {
        get.mockResolvedValueOnce({ sessions: [] });
        expect(await fetchUploadIncomplete("db", "a")).toBeNull();
        get.mockRejectedValueOnce(new Error("403"));
        expect(await fetchUploadIncomplete("db", "a")).toBeNull();
    });

    it("words each status", () => {
        expect(uploadIncompleteText({ uploadId: "u", status: "CANCELLED" }, "asset")).toMatch(
            /cancelled/
        );
        expect(uploadIncompleteText({ uploadId: "u", status: "EXPIRED" }, "asset")).toMatch(
            /expired/
        );
    });
});
