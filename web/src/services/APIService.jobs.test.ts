/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

jest.mock("./apiClient", () => ({
    ...jest.requireActual("./apiClient"),
    apiClient: { get: jest.fn(), post: jest.fn() },
}));

import { apiClient } from "./apiClient";
import {
    cancelJob,
    JOB_NOT_AVAILABLE_MESSAGE,
    getJobOutputUrl,
    fetchJob,
    fetchJobKinds,
    fetchJobs,
    fetchJobsAllUsers,
} from "./APIService";

const get = apiClient.get as jest.Mock;
const post = apiClient.post as jest.Mock;

describe("Jobs service calls", () => {
    beforeEach(() => jest.clearAllMocks());

    it("lists own jobs with only the filters given", async () => {
        get.mockResolvedValue({ Items: [{ jobId: "1" }], NextToken: "t" });
        const result = await fetchJobs({ kind: "core.X", state: "RUNNING", pageSize: 50 });
        expect(get).toHaveBeenCalledWith("jobs", {
            queryStringParameters: { kind: "core.X", state: "RUNNING", pageSize: "50" },
        });
        expect(result).toEqual([true, { Items: [{ jobId: "1" }], NextToken: "t" }]);
    });

    it("scopes a list to an asset with both ids", async () => {
        get.mockResolvedValue({ Items: [] });
        await fetchJobs({ databaseId: "db", assetId: "a", startingToken: "tok" });
        expect(get.mock.calls[0][1].queryStringParameters).toEqual({
            databaseId: "db",
            assetId: "a",
            startingToken: "tok",
        });
    });

    it("reads the shared view from /jobs/all-users", async () => {
        get.mockResolvedValue({ Items: [] });
        await fetchJobsAllUsers({ databaseId: "db", assetId: "a" });
        expect(get.mock.calls[0][0]).toBe("jobs/all-users");
    });

    it("reads kinds and one job, encoding the id", async () => {
        get.mockResolvedValueOnce({ Items: [{ kind: "core.X" }] });
        expect(await fetchJobKinds()).toEqual([true, { Items: [{ kind: "core.X" }] }]);
        get.mockResolvedValueOnce({ jobId: "a/b" });
        await fetchJob({ jobId: "a/b" });
        expect(get).toHaveBeenLastCalledWith("jobs/a%2Fb");
    });

    it("cancels through POST and reports the status of a refusal", async () => {
        post.mockResolvedValueOnce({ jobId: "1", state: "CANCELLED" });
        expect(await cancelJob({ jobId: "1" })).toEqual([true, { jobId: "1", state: "CANCELLED" }]);
        expect(post.mock.calls[0][0]).toBe("jobs/1/cancel");
        post.mockRejectedValueOnce({ status: 409, response: { data: { message: "x" } } });
        const failed: any = await cancelJob({ jobId: "1" });
        expect(failed[0]).toBe(false);
        expect(failed[2]).toBe(409);
    });

    it("lists database-level jobs with a database id alone", async () => {
        get.mockResolvedValue({ Items: [] });
        await fetchJobs({ databaseId: "db" });
        expect(get.mock.calls[0][1].queryStringParameters).toEqual({ databaseId: "db" });
        await fetchJobsAllUsers({ databaseId: "db" });
        expect(get.mock.calls[1][0]).toBe("jobs/all-users");
        expect(get.mock.calls[1][1].queryStringParameters).toEqual({ databaseId: "db" });
    });

    it("requests an output link through POST with both ids encoded", async () => {
        post.mockResolvedValueOnce({
            jobId: "j",
            outputId: "o",
            url: "https://x",
            expiresInSeconds: 60,
        });
        const ok: any = await getJobOutputUrl({ jobId: "j/1", outputId: "o 2" });
        expect(ok[0]).toBe(true);
        expect(post.mock.calls[0][0]).toBe("jobs/j%2F1/outputs/o%202/url");
        post.mockResolvedValueOnce({ jobId: "j" });
        expect(((await getJobOutputUrl({ jobId: "j", outputId: "o" })) as any)[0]).toBe(false);
        post.mockRejectedValueOnce({ status: 404, response: { data: { message: "x" } } });
        const failed: any = await getJobOutputUrl({ jobId: "j", outputId: "o" });
        expect(failed[0]).toBe(false);
        expect(failed[2]).toBe(404);
    });
});

describe("Jobs service failures", () => {
    beforeEach(() => jest.clearAllMocks());

    it("words a 403 on a read as not available to the role", async () => {
        get.mockRejectedValueOnce({ status: 403, message: "Not Authorized" });
        const result: any = await fetchJobsAllUsers({ databaseId: "db", assetId: "a" });
        expect(result[0]).toBe(false);
        expect(result[1]).toBe(JOB_NOT_AVAILABLE_MESSAGE);
        expect(result[2]).toBe(403);
    });

    it("carries the code and wait of a refusal", async () => {
        get.mockRejectedValueOnce({
            status: 429,
            message: "The queue is full",
            body: { code: "QUEUE_FULL", retryAfterSeconds: 30 },
        });
        const result: any = await fetchJobs();
        expect(result.slice(0, 3)).toEqual([false, "The queue is full", 429]);
        expect(result[3]).toEqual({ code: "QUEUE_FULL", retryAfterSeconds: 30 });
    });

    it("leaves an ordinary failure as three elements", async () => {
        get.mockRejectedValueOnce({ status: 500, message: "boom" });
        expect(((await fetchJob({ jobId: "j" })) as any).length).toBe(3);
    });
});
