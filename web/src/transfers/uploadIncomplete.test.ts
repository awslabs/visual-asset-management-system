/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { listUploadSessions } from "../services/UploadSessionService";
import {
    dismissUploadIncomplete,
    fetchUploadIncomplete,
    filesLandedAfter,
    isUploadIncompleteDismissed,
    uploadIncompleteText,
} from "./uploadIncomplete";

jest.mock("../services/UploadSessionService", () => ({ listUploadSessions: jest.fn() }));
let mockUser = "user-a";
jest.mock("./index", () => ({ currentUserKey: () => mockUser }));
const get = listUploadSessions as jest.Mock;

describe("fetchUploadIncomplete", () => {
    beforeEach(() => jest.clearAllMocks());

    it.each(["CANCELLED", "EXPIRED", "EXPIRING", "FAILED", "COMPLETED_WITH_ERRORS"])(
        "reports a newest session in %s",
        async (status) => {
            get.mockResolvedValue([true, { sessions: [{ uploadId: "u1", status }] }]);
            expect(await fetchUploadIncomplete("db", "a")).toMatchObject({
                uploadId: "u1",
                status,
            });
            expect(get).toHaveBeenCalledWith({ databaseId: "db", assetId: "a", pageSize: 1 });
        }
    );

    it.each(["OPEN", "COMPLETING", "COMPLETED"])("reports nothing for %s", async (status) => {
        get.mockResolvedValue([true, { sessions: [{ uploadId: "u1", status }] }]);
        expect(await fetchUploadIncomplete("db", "a")).toBeNull();
    });

    it("reports nothing without sessions or when the call fails", async () => {
        get.mockResolvedValueOnce([true, { sessions: [] }]);
        expect(await fetchUploadIncomplete("db", "a")).toBeNull();
        get.mockResolvedValueOnce([false, "The upload sessions could not be listed", 403]);
        expect(await fetchUploadIncomplete("db", "a")).toBeNull();
        get.mockRejectedValueOnce(new Error("boom"));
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

describe("dismissal and landed files", () => {
    beforeEach(() => {
        window.localStorage.clear();
        mockUser = "user-a";
    });

    it("keeps dismissals per user, so a second user on the browser still sees the warning", () => {
        dismissUploadIncomplete("u1");
        expect(isUploadIncompleteDismissed("u1")).toBe(true);
        mockUser = "user-b";
        expect(isUploadIncompleteDismissed("u1")).toBe(false);
        mockUser = "user-a";
        expect(isUploadIncompleteDismissed("u1")).toBe(true);
    });

    it("stores nothing when nobody is signed in, and never a token", () => {
        mockUser = "";
        dismissUploadIncomplete("u1");
        expect(window.localStorage.length).toBe(0);
        expect(isUploadIncompleteDismissed("u1")).toBe(false);
    });

    it("remembers dismissed session ids", () => {
        expect(isUploadIncompleteDismissed("u1")).toBe(false);
        dismissUploadIncomplete("u1");
        expect(isUploadIncompleteDismissed("u1")).toBe(true);
        expect(isUploadIncompleteDismissed("u2")).toBe(false);
    });

    it("keeps at most 100 ids", () => {
        for (let i = 0; i < 105; i++) dismissUploadIncomplete(`u${i}`);
        expect(isUploadIncompleteDismissed("u0")).toBe(false);
        expect(isUploadIncompleteDismissed("u104")).toBe(true);
    });

    it("compares the session end with the current version time", () => {
        const base = {
            uploadId: "u",
            status: "CANCELLED" as const,
            endedAt: "2026-12-01T10:00:00Z",
        };
        expect(filesLandedAfter(base, "2026-12-01T10:00:01Z")).toBe(true);
        expect(filesLandedAfter(base, "2026-12-01T09:59:59Z")).toBe(false);
        expect(filesLandedAfter(base, undefined)).toBe(false);
        expect(filesLandedAfter({ ...base, endedAt: undefined }, "2026-12-01T10:00:01Z")).toBe(
            false
        );
    });

    it("reads the end time from the session view", async () => {
        get.mockResolvedValue([
            true,
            {
                sessions: [
                    { uploadId: "u1", status: "CANCELLED", cancelledAt: "2026-12-01T10:00:00Z" },
                ],
            },
        ]);
        expect((await fetchUploadIncomplete("db", "a"))?.endedAt).toBe("2026-12-01T10:00:00Z");
    });
});
