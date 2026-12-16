// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * An orchestration write whose reply was lost may have been carried out, so it says so instead of
 * saying the request could not reach the service. Reads keep the could-not-reach wording.
 */

jest.mock("../../../services/apiClient", () => ({
    apiClient: { get: jest.fn(), post: jest.fn(), put: jest.fn(), del: jest.fn() },
}));

import { apiClient } from "../../../services/apiClient";
import {
    NETWORK_FAILURE_MESSAGE,
    WRITE_OUTCOME_UNKNOWN_MESSAGE,
} from "../../../services/networkFailure";
import { abortExecution, permanentDeleteExecution, rerunExecution } from "./executions";
import {
    archivePipeline,
    createPipeline,
    createTemplate,
    deleteTemplate,
    getPipeline,
    setTagSchema,
    updatePipeline,
    updateTemplate,
} from "./pipelines";
import {
    archiveWorkflow,
    createWorkflow,
    deleteTrigger,
    getWorkflow,
    setTrigger,
    updateWorkflow,
} from "./workflows";

const mockApi = apiClient as unknown as Record<"get" | "post" | "put" | "del", jest.Mock>;

const WRITES: [string, () => Promise<any>][] = [
    ["createWorkflow", () => createWorkflow({ databaseId: "db1" } as any)],
    ["updateWorkflow", () => updateWorkflow("db1", "w1", {} as any)],
    ["archiveWorkflow", () => archiveWorkflow("db1", "w1")],
    ["setTrigger", () => setTrigger("db1", "w1", "fileUploaded", {} as any)],
    ["deleteTrigger", () => deleteTrigger("db1", "w1", "fileUploaded")],
    ["createPipeline", () => createPipeline({ databaseId: "db1" } as any)],
    ["updatePipeline", () => updatePipeline("db1", "p1", {})],
    ["archivePipeline", () => archivePipeline("db1", "p1")],
    ["createTemplate", () => createTemplate("db1", "p1", {} as any)],
    ["updateTemplate", () => updateTemplate("db1", "p1", "t1", {} as any)],
    ["deleteTemplate", () => deleteTemplate("db1", "p1", "t1")],
    ["setTagSchema", () => setTagSchema("db1", "p1", "t1", [])],
    ["abortExecution", () => abortExecution("e1")],
    ["rerunExecution", () => rerunExecution("e1")],
    ["permanentDeleteExecution", () => permanentDeleteExecution("e1")],
];

describe("orchestration writes that got no reply", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        jest.spyOn(console, "log").mockImplementation(() => undefined);
        for (const verb of ["get", "post", "put", "del"] as const) {
            mockApi[verb].mockRejectedValue(new TypeError("Failed to fetch"));
        }
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    it.each(WRITES)("%s says the request may have been carried out", async (_name, call) => {
        expect(await call()).toEqual([false, WRITE_OUTCOME_UNKNOWN_MESSAGE]);
        expect(mockApi.get).not.toHaveBeenCalled();
    });

    it.each(WRITES)("%s keeps the API's message when it is refused", async (_name, call) => {
        const refused = Object.assign(new Error("Not Authorized"), { status: 403 });
        for (const verb of ["post", "put", "del"] as const) {
            mockApi[verb].mockRejectedValue(refused);
        }
        expect(await call()).toEqual([false, "Not Authorized"]);
    });

    it("reads keep the could-not-reach wording", async () => {
        expect(await getWorkflow("db1", "w1")).toEqual([false, NETWORK_FAILURE_MESSAGE]);
        expect(await getPipeline("db1", "p1")).toEqual([false, NETWORK_FAILURE_MESSAGE]);
    });
});
