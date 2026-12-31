/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { getDualAuthorizationHeader } from "../utils/authTokenUtils";
import { ensureValidSession, logoutExpired } from "../utils/sessionManager";

export class ApiError extends Error {
    status: number;
    body: any;
    /** The server's Retry-After, in milliseconds, when it sent one. */
    retryAfterMs?: number;
    constructor(message: string, status: number, body?: any) {
        super(message);
        this.name = "ApiError";
        this.status = status;
        this.body = body;
    }
}

/**
 * Whether an error is a request the deployment's AWS WAF web ACL blocked, rather than a permission
 * denial.
 */
export function isRequestBlocked(error: unknown): boolean {
    return error instanceof ApiError && error.status === 403 && error.body?.blockedBy === "waf";
}

/**
 * Thrown instead of a redirect to the sign-in page when a request opted in with `pauseOnSignIn` and the
 * session can no longer be refreshed. The caller keeps its work and asks the user to sign in.
 */
export class SignInRequiredError extends Error {
    constructor() {
        super("Sign in required");
        this.name = "SignInRequiredError";
    }
}

export { NETWORK_FAILURE_MESSAGE, isNetworkFailure } from "./networkFailure";

interface ApiClientOptions {
    queryStringParameters?: Record<string, string>;
    body?: any;
    headers?: Record<string, string>;
    /** Aborts the request in flight. */
    signal?: AbortSignal;
    /**
     * How many times a 503 is asked again, each time after the server's Retry-After (default 2s).
     * Only a request that names it waits: other 503s are surfaced at once.
     */
    retryUnavailable?: number;
    /**
     * Opt in to pausing on a dead session: the request throws SignInRequiredError instead of signing
     * the user out and redirecting. Used by the transfer queue, which must not lose a running upload.
     */
    pauseOnSignIn?: boolean;
}

type HttpMethod = "GET" | "POST" | "PUT" | "DELETE";

/**
 * Render a structured error `message` into a readable string. Handlers usually return a plain
 * string, but validation failures may return an object of string lists (e.g.
 * {"triggerTemplateErrors": ["...", "..."]}) or a bare list. Flatten those into newline-joined
 * lines so the UI shows the actual errors instead of "[object Object]".
 */
function flattenErrorMessage(message: any): string {
    if (typeof message === "string") return message;
    if (Array.isArray(message)) return message.map((item) => String(item)).join("\n");
    if (message && typeof message === "object") {
        const lines: string[] = [];
        for (const [key, value] of Object.entries(message)) {
            if (Array.isArray(value)) {
                value.forEach((item) => lines.push(String(item)));
            } else {
                lines.push(`${key}: ${String(value)}`);
            }
        }
        if (lines.length) return lines.join("\n");
    }
    try {
        return JSON.stringify(message);
    } catch {
        return String(message);
    }
}

/**
 * Parse error response body and extract the most useful error message.
 * API errors typically return {"message": "..."} in the response body. A request the AWS WAF web
 * ACL blocked returns {"message", "blockedBy": "waf", "requestId"}, and its message names the
 * request ID the administrator looks up.
 */
async function parseErrorResponse(response: Response): Promise<ApiError> {
    let body: any = null;
    let errorMessage = `HTTP ${response.status}: ${response.statusText}`;

    try {
        body = await response.json();
        if (
            response.status === 403 &&
            body?.blockedBy === "waf" &&
            typeof body.message === "string"
        ) {
            const requestId = typeof body.requestId === "string" ? body.requestId : "";
            errorMessage = requestId ? `${body.message} (request ID ${requestId})` : body.message;
        } else if (body?.message) {
            errorMessage = flattenErrorMessage(body.message);
        } else if (typeof body === "string") {
            errorMessage = body;
        }
    } catch {
        try {
            const text = await response.text();
            if (text) {
                errorMessage = text;
            }
        } catch {
            // Could not read body at all — use default HTTP status message
        }
    }

    const error = new ApiError(errorMessage, response.status, body);
    const retryAfter = response.headers?.get?.("Retry-After");
    if (retryAfter) error.retryAfterMs = parseRetryAfterMs(retryAfter);
    return error;
}

const delay = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * Parse a Retry-After header (delta-seconds or HTTP-date) into milliseconds, clamped to a
 * sane range. Defaults to 2s when absent/unparseable so a single 429 retries promptly. The
 * 60s ceiling covers the upload limiter's 60s window.
 */
function parseRetryAfterMs(headerValue: string | null): number {
    const DEFAULT_MS = 2000;
    const MAX_MS = 60000;
    if (!headerValue) return DEFAULT_MS;
    const seconds = Number(headerValue);
    if (Number.isFinite(seconds)) {
        return Math.min(Math.max(seconds * 1000, 0), MAX_MS);
    }
    const dateMs = Date.parse(headerValue);
    if (Number.isFinite(dateMs)) {
        return Math.min(Math.max(dateMs - Date.now(), 0), MAX_MS);
    }
    return DEFAULT_MS;
}

class ApiClient {
    private getBaseUrl(): string {
        return localStorage.getItem("api_path") || "/";
    }

    private async getAuthHeaders(): Promise<Record<string, string>> {
        const header = await getDualAuthorizationHeader();
        return { Authorization: header, "Content-Type": "application/json" };
    }

    private buildUrl(path: string, queryParams?: Record<string, string>): string {
        const base = this.getBaseUrl();
        const fullBase = base.startsWith("http") ? base : window.location.origin + base;
        // Resolve every path relative to the stage-inclusive base (e.g. ".../api/").
        // A leading "/" would make new URL() treat the path as origin-absolute and drop
        // the base's stage segment, so strip it and always resolve relative to fullBase.
        // A '#' or '?' in the path can only come from a value placed in it (an asset id may end
        // in '#'): new URL() would read it as the start of a fragment or a query and the request
        // would address another resource. No API path carries either delimiter, because query
        // parameters go in queryParams, so both are percent-encoded here. So is a '%' that does
        // not start an escape (an asset id may also end in '%'). A '%' followed by two hex digits
        // is kept: callers pass segments they already encoded (EDH ids, workflow trigger types).
        // shortcut: a raw value holding '%' and two hex digits is sent as that escape; no id the
        // backend accepts has one ('%' only as an asset id's last character). If one ever can,
        // encode that value in its service instead.
        const relativePath = path
            .replace(/^\/+/, "")
            .replace(/[#?]/g, (c) => encodeURIComponent(c))
            .replace(/%(?![0-9A-Fa-f]{2})/g, "%25");
        const url = new URL(relativePath, fullBase.endsWith("/") ? fullBase : fullBase + "/");
        if (queryParams) {
            Object.entries(queryParams).forEach(([key, value]) => {
                if (value !== null && value !== undefined) {
                    url.searchParams.append(key, String(value));
                }
            });
        }
        return url.toString();
    }

    /**
     * Single request path for all verbs. On an auth-looking failure (a 401/403, or a
     * pre-request token fetch that threw) it asks the auth layer whether a valid token
     * can still be produced: dead session -> forced logout; alive session -> a token fetch
     * that threw is retried once, a 401 (the API's authorizer did not accept the token:
     * expired, invalid or missing) forces one refresh and one re-send, and a 403 (an
     * authorizer deny such as an IP restriction, a Casbin decision, or a request the AWS WAF
     * web ACL blocked) is surfaced without a refresh. `retried` guards against loops /
     * double-sends.
     */
    private async request(
        method: HttpMethod,
        path: string,
        options?: ApiClientOptions,
        retried = false,
        unavailableRetries = 0
    ): Promise<any> {
        let headers: Record<string, string>;
        try {
            headers = { ...(await this.getAuthHeaders()), ...options?.headers };
        } catch (tokenError) {
            const alive = await ensureValidSession();
            if (!alive) {
                if (options?.pauseOnSignIn) throw new SignInRequiredError();
                void logoutExpired();
                throw tokenError;
            }
            if (!retried) {
                return this.request(method, path, options, true, unavailableRetries);
            }
            throw tokenError;
        }

        const url = this.buildUrl(path, options?.queryStringParameters);
        const init: RequestInit = { method, headers };
        if (options?.signal) {
            init.signal = options.signal;
        }
        if (method !== "GET" && options?.body !== undefined) {
            init.body = JSON.stringify(options.body);
        }

        const response = await fetch(url, init);
        if (!response.ok) {
            // 429 = WAF/API-Gateway rate limiting. This is NOT an auth failure — never touch
            // the session. Retry once after the server's Retry-After (or a short default),
            // then surface a clear, retryable error so the UI can tell the user to slow down.
            if (response.status === 429) {
                if (!retried) {
                    const retryAfterMs = parseRetryAfterMs(response.headers.get("Retry-After"));
                    await delay(retryAfterMs);
                    return this.request(method, path, options, true, unavailableRetries);
                }
                throw await parseErrorResponse(response);
            }
            if (response.status === 503 && unavailableRetries < (options?.retryUnavailable ?? 0)) {
                const waitMs = parseRetryAfterMs(response.headers.get("Retry-After"));
                // Up to 10 percent extra so tabs that hit the same 503 do not all ask again at once.
                await delay(waitMs + Math.random() * waitMs * 0.1);
                return this.request(method, path, options, retried, unavailableRetries + 1);
            }
            if (response.status === 401 || response.status === 403) {
                // The REST authorizer answers a token it does not accept (expired, invalid or
                // missing) with a 401, so force a refresh before judging the session and
                // re-send once. A 403 (an authorizer deny such as an IP restriction, a Casbin
                // decision, or a request the AWS WAF web ACL blocked) is never refreshed: a
                // new token does not change it. Deployments older than 2.7.0 answered a
                // rejected token with a 403 too; ensureValidSession still logs a dead session
                // out on either status.
                const forceRefresh = response.status === 401 && !retried;
                const alive = await ensureValidSession(forceRefresh);
                if (!alive) {
                    if (options?.pauseOnSignIn) throw new SignInRequiredError();
                    void logoutExpired();
                } else if (forceRefresh) {
                    // Re-issue once through request() so the Authorization header is rebuilt
                    // from the refreshed token rather than replaying the rejected one. Safe to
                    // repeat any verb: a 401 means the handler never ran.
                    return this.request(method, path, options, true, unavailableRetries);
                }
                // Alive: a denial or a block, not an expired session — surface it.
            }
            throw await parseErrorResponse(response);
        }
        return response.json();
    }

    async get(path: string, options?: ApiClientOptions): Promise<any> {
        return this.request("GET", path, options);
    }

    async post(path: string, options?: ApiClientOptions): Promise<any> {
        return this.request("POST", path, options);
    }

    async put(path: string, options?: ApiClientOptions): Promise<any> {
        return this.request("PUT", path, options);
    }

    async del(path: string, options?: ApiClientOptions): Promise<any> {
        return this.request("DELETE", path, options);
    }
}

export const apiClient = new ApiClient();
