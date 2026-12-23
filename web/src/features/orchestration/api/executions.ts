/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { apiClient } from "../../../services/apiClient";
import { NETWORK_FAILURE_MESSAGE } from "../../../services/networkFailure";
import { toTuple, toTupleWithWarnings, toWriteTuple } from "./client";
import type { ResultWithWarnings } from "./client";
import type {
    ExecuteRequest,
    Execution,
    ExecutionDetail,
    ExecuteResponse,
    ExecutionQueueStatus,
} from "../types";

/**
 * Shown for a launch that got no response: the request may have reached the API, so the run may
 * have started, and launching again could start a second one.
 */
export const LAUNCH_OUTCOME_UNKNOWN_MESSAGE =
    "The launch request got no reply, so the run may have started. Check the Executions list before launching again.";

export async function executeWorkflow(
    workflowDatabaseId: string,
    workflowId: string,
    body: ExecuteRequest
): Promise<[boolean, ExecuteResponse | string]> {
    const result = await toTuple<ExecuteResponse>(() =>
        apiClient.post(`workflows/${workflowDatabaseId}/${workflowId}/execute`, { body })
    );
    if (!result[0] && result[1] === NETWORK_FAILURE_MESSAGE) {
        return [false, LAUNCH_OUTCOME_UNKNOWN_MESSAGE];
    }
    return result;
}

export async function listExecutionsGlobal(
    params?: Record<string, string>
): Promise<[boolean, { Items: Execution[]; NextToken?: string } | string]> {
    return toTuple(async () => {
        const opts = params ? { queryStringParameters: params } : {};
        return apiClient.get("workflows/executions", opts);
    });
}

/** The workflow execution queue's aggregate figures per lane (GET /workflows/executions/queue). */
export async function getExecutionQueueStatus(): Promise<[boolean, ExecutionQueueStatus | string]> {
    return toTuple(async () => apiClient.get("workflows/executions/queue", {}));
}

export async function listExecutionsForAsset(
    databaseId: string,
    assetId: string,
    params?: Record<string, string>
): Promise<[boolean, { Items: Execution[]; NextToken?: string } | string]> {
    return toTuple(async () => {
        const path = `database/${databaseId}/assets/${assetId}/workflows/executions`;
        const opts = params ? { queryStringParameters: params } : {};
        return apiClient.get(path, opts);
    });
}

/**
 * The execution's details. `includeSubExecutions: "true"` asks for each step's registered
 * sub-processes with their stage statuses; without it the read is the cheaper default.
 */
export async function getExecutionDetails(
    executionId: string,
    params?: Record<string, string>
): Promise<[boolean, ExecutionDetail | string]> {
    return toTuple(() => {
        const path = `workflows/executions/${executionId}/details`;
        return params
            ? apiClient.get(path, { queryStringParameters: params })
            : apiClient.get(path);
    });
}

/** The metadata collections the paged detail-metadata route serves, in its own vocabulary. */
export type DetailMetadataCollection = "input" | "inputDatabase" | "output";

/** One page of one detail metadata collection. NextToken is absent on the last page. */
export interface DetailMetadataPage {
    Items: any[];
    collection: string;
    NextToken?: string;
}

/**
 * One page of one of an execution's metadata collections.
 *
 * Rows carry the same scrubbed shape the details view returns (plus the producing pipelineId), so a
 * caller renders them with the details view's own columns. `collection` selects which one:
 * `input` (asset/file metadata), `inputDatabase`, `output`.
 */
export async function getExecutionDetailsMetadata(
    executionId: string,
    params?: Record<string, string>
): Promise<[boolean, DetailMetadataPage | string]> {
    return toTuple(() => {
        const opts = params ? { queryStringParameters: params } : {};
        return apiClient.get(`workflows/executions/${executionId}/details/metadata`, opts);
    });
}

/** The file collections the paged detail-files route serves (no inputDatabase — metadata-only split). */
export type DetailFileCollection = "input" | "output";

/** One page of one detail file collection. NextToken is absent on the last page. */
export interface DetailFilePage {
    Items: any[];
    collection: string;
    NextToken?: string;
}

/**
 * One page of one of an execution's FILE collections.
 *
 * Rows carry the same scrubbed shape the details view returns; output rows also carry the producing
 * pipelineId. `collection` selects which one: `input` (workflow-level input files) or `output`
 * (per-pipeline output files). `pipelineId` narrows the output collection to one step.
 */
export async function getExecutionDetailsFiles(
    executionId: string,
    params?: Record<string, string>
): Promise<[boolean, DetailFilePage | string]> {
    return toTuple(() => {
        const opts = params ? { queryStringParameters: params } : {};
        return apiClient.get(`workflows/executions/${executionId}/details/files`, opts);
    });
}

/**
 * One page of a run's concatenated result text, with its truncation flag and counts. `NextToken` is
 * present while more result rows remain.
 */
export interface ExecutionResults {
    resultContent: string;
    resultContentTruncated: boolean;
    resultRowCount: number;
    resultContentBytes: number;
    NextToken?: string;
}

/**
 * One page of an execution's concatenated result text (output-only; no collection). The service
 * returns as many result rows as fit its 5 MiB response budget and a `NextToken` while more remain;
 * pass it back as `startingToken`. `resultContentTruncated` means a row was stored cut or one row
 * alone exceeded the budget. An empty/legacy run returns the empty shape, never an error.
 */
export async function getExecutionResults(
    executionId: string,
    params?: Record<string, string>
): Promise<[boolean, ExecutionResults | string]> {
    return toTuple(() => {
        const opts = params ? { queryStringParameters: params } : {};
        return apiClient.get(`workflows/executions/${executionId}/details/results`, opts);
    });
}

export async function getExecutionLogs(
    executionId: string,
    params?: Record<string, string>
): Promise<[boolean, any]> {
    return toTuple(() => {
        const opts = params ? { queryStringParameters: params } : {};
        return apiClient.get(`workflows/executions/${executionId}/logs`, opts);
    });
}

/**
 * Abort an execution, or every active execution in a group. The abort itself always succeeds, but
 * the response carries a `warnings` array when a registered sub-process could not be stopped — a
 * Batch job or Deadline Cloud farm job left running after the execution is marked ABORTED — and a
 * `notAbortable` array naming each registered sub-process of a type VAMS cannot stop (a group
 * abort's entries carry the member `executionId`). Read with `toTupleWithWarnings` naming
 * `notAbortable` because the backend puts both arrays beside `message`, which the plain `toTuple`
 * reader would drop; they are the only signal the compute was not released.
 */
export async function abortExecution(
    executionId: string,
    groupId?: string
): Promise<[boolean, ResultWithWarnings | string]> {
    return toTupleWithWarnings(
        () => {
            const opts = groupId ? { queryStringParameters: { groupId } } : {};
            return apiClient.del(`workflows/executions/${executionId}`, opts);
        },
        ["notAbortable"],
        true
    );
}

export async function rerunExecution(
    executionId: string,
    executionGroupId?: string
): Promise<[boolean, any]> {
    return toWriteTuple(() => {
        const body = executionGroupId ? { executionGroupId } : {};
        return apiClient.post(`workflows/executions/${executionId}/rerun`, { body });
    });
}

export async function permanentDeleteExecution(executionId: string): Promise<[boolean, any]> {
    return toWriteTuple(() =>
        apiClient.del(`workflows/executions/${executionId}/permanent`, {
            body: { confirmDelete: true },
        })
    );
}
