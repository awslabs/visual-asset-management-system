/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Harness stand-in for `src/services/apiClient.ts` (see vite.harness.config.ts). Every call is answered
 * by `window.__harness.api(method, path, options)`, which a spec sets; with none set a call answers
 * `{}`. A handler throws `new ApiError(message, status, body)` (exposed as `window.__harness.ApiError`)
 * to answer an error. Not app code.
 */
import { ApiError } from "../../../src/services/apiClient.ts?real";

export {
    ApiError,
    SignInRequiredError,
    isRequestBlocked,
    NETWORK_FAILURE_MESSAGE,
    isNetworkFailure,
} from "../../../src/services/apiClient.ts?real";

type Handler = (method: string, path: string, options?: any) => unknown | Promise<unknown>;

async function call(method: string, path: string, options?: any) {
    const harness = (window as any).__harness;
    harness.apiCalls = [...(harness.apiCalls ?? []), { method, path, options }];
    const handler: Handler | undefined = harness?.api;
    return handler ? await handler(method, path, options) : {};
}

(window as any).__harness = (window as any).__harness ?? {};
(window as any).__harness.ApiError = ApiError;

export const apiClient = {
    get: (path: string, options?: any) => call("GET", path, options),
    post: (path: string, options?: any) => call("POST", path, options),
    put: (path: string, options?: any) => call("PUT", path, options),
    patch: (path: string, options?: any) => call("PATCH", path, options),
    delete: (path: string, options?: any) => call("DELETE", path, options),
    del: (path: string, options?: any) => call("DELETE", path, options),
};
