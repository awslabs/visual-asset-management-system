/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Retry configuration for upload operations
 */
export const RETRY_CONFIG = {
    MAX_RETRIES: 3,
    RATE_LIMIT_BACKOFF_MS: 60000, // 1 minute for 429 errors
    STANDARD_BACKOFF_MS: 5000, // 5 seconds for other retryable errors
    RETRYABLE_STATUS_CODES: [429, 500, 502, 503, 504],
};

/**
 * Extract error message from various error formats
 */
export function extractErrorMessage(error: any): string {
    // Check for error.response.data.message (API response format) - check this first
    if (error.response?.data?.message) {
        return error.response.data.message;
    }

    // Check for error.response.data as JSON string (AWS Amplify format)
    if (error.response?.data && typeof error.response.data === "string") {
        try {
            const parsed = JSON.parse(error.response.data);
            if (parsed.message) {
                return parsed.message;
            }
        } catch (e) {
            // Not JSON, continue
        }
    }

    // Check for direct message property
    if (error.data?.message) {
        return error.data.message;
    }

    // Check for error.message (standard Error object)
    if (error.message) {
        // If message is a JSON string, try to parse it
        if (typeof error.message === "string" && error.message.includes("{")) {
            try {
                const parsed = JSON.parse(error.message);
                if (parsed.message) {
                    return parsed.message;
                }
            } catch (e) {
                // Not JSON, check if it contains "Request failed with status code"
                // and try to extract the actual error from the string
                if (error.message.includes("Request failed with status code")) {
                    // This is a generic Axios error, try to get more details
                    if (error.response?.data) {
                        if (typeof error.response.data === "string") {
                            try {
                                const parsed = JSON.parse(error.response.data);
                                if (parsed.message) {
                                    return parsed.message;
                                }
                            } catch (e2) {
                                return error.response.data;
                            }
                        } else if (error.response.data.message) {
                            return error.response.data.message;
                        }
                    }
                }
            }
        }
        return error.message;
    }

    // Check for error string
    if (typeof error === "string") {
        return error;
    }

    return "Unknown error occurred";
}

/** The prefix the API puts before a general error's text; each layer of a forwarded call adds one. */
const GENERAL_ERROR_PREFIX = /VAMS General Error:\s*/g;

/** `message` without its `VAMS General Error:` prefixes, however many layers added one. */
export function stripGeneralErrorPrefixes(message: string): string {
    return message.replace(GENERAL_ERROR_PREFIX, "").trim();
}

/**
 * Extract the HTTP status code from an error object, or null when it carries none
 */
export function extractStatusCode(error: any): number | null {
    if (error?.status) return error.status;
    if (error?.response?.status) return error.response.status;
    if (error?.statusCode) return error.statusCode;

    return null;
}

/**
 * Check if error is retryable
 */
export function isRetryableError(
    error: any,
    retryableStatusCodes: number[] = RETRY_CONFIG.RETRYABLE_STATUS_CODES
): boolean {
    const statusCode = extractStatusCode(error);
    if (statusCode === null) return false;

    return retryableStatusCodes.includes(statusCode);
}

/**
 * Check if error is a rate limit error (429)
 */
export function isRateLimitError(error: any): boolean {
    const statusCode = extractStatusCode(error);
    return statusCode === 429;
}

/**
 * Get backoff time for retry based on error type
 */
export function getBackoffTime(error: any, retryCount: number): number {
    if (isRateLimitError(error)) {
        // For rate limit errors, use 1 minute backoff
        return RETRY_CONFIG.RATE_LIMIT_BACKOFF_MS;
    }

    // For other retryable errors, use exponential backoff
    return RETRY_CONFIG.STANDARD_BACKOFF_MS * Math.pow(2, retryCount - 1);
}

/**
 * Sleep for specified milliseconds
 */
export function sleep(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Retry an async operation with backoff. `retryableStatusCodes` defaults to
 * RETRY_CONFIG.RETRYABLE_STATUS_CODES.
 */
export async function retryWithBackoff<T>(
    operation: () => Promise<T>,
    operationName: string,
    onRetry?: (retryCount: number, error: any, backoffMs: number) => void,
    retryableStatusCodes: number[] = RETRY_CONFIG.RETRYABLE_STATUS_CODES
): Promise<T> {
    let lastError: any;

    for (let attempt = 1; attempt <= RETRY_CONFIG.MAX_RETRIES + 1; attempt++) {
        try {
            return await operation();
        } catch (error: any) {
            lastError = error;
            const statusCode = extractStatusCode(error);
            const errorMessage = extractErrorMessage(error);

            console.error(
                // Console logging only: a % specifier in the interpolated value can at most garble
                // this one log line; nothing is executed, stored or returned from it.
                // nosemgrep: javascript.lang.security.audit.unsafe-formatstring.unsafe-formatstring
                `${operationName} attempt ${attempt} failed:`,
                `Status: ${statusCode}, Message: ${errorMessage}`
            );

            // Check if we should retry
            if (
                attempt <= RETRY_CONFIG.MAX_RETRIES &&
                isRetryableError(error, retryableStatusCodes)
            ) {
                const backoffMs = getBackoffTime(error, attempt);
                const backoffSeconds = Math.round(backoffMs / 1000);

                console.log(
                    `${operationName} will retry in ${backoffSeconds} seconds (attempt ${attempt}/${RETRY_CONFIG.MAX_RETRIES})`
                );

                // Call retry callback if provided
                if (onRetry) {
                    onRetry(attempt, error, backoffMs);
                }

                // Wait before retrying
                await sleep(backoffMs);
            } else {
                // No more retries or non-retryable error
                if (attempt > RETRY_CONFIG.MAX_RETRIES) {
                    console.error(
                        `${operationName} failed after ${RETRY_CONFIG.MAX_RETRIES} retries`
                    );
                } else {
                    console.error(`${operationName} failed with non-retryable error`);
                }
                throw error;
            }
        }
    }

    // Should never reach here, but TypeScript needs it
    throw lastError;
}

/**
 * Format retry message for UI display
 */
export function formatRetryMessage(
    operationName: string,
    retryCount: number,
    error: any,
    backoffMs: number
): { message: string; isRateLimit: boolean } {
    const statusCode = extractStatusCode(error);
    const errorMessage = extractErrorMessage(error);
    const backoffSeconds = Math.round(backoffMs / 1000);

    if (isRateLimitError(error)) {
        return {
            message: `Upload processing is taking longer due to normal throttle controls. Your upload of this size requires pacing. Waiting ${backoffSeconds} seconds before continuing...`,
            isRateLimit: true,
        };
    }

    return {
        message: `${operationName} encountered an error (${statusCode}): ${errorMessage}. Retrying in ${backoffSeconds} seconds (attempt ${retryCount}/${RETRY_CONFIG.MAX_RETRIES})...`,
        isRateLimit: false,
    };
}

/**
 * Manual part-upload retries (UploadManager Retry button) are capped separately
 * from the automatic HTTP backoff in RETRY_CONFIG.MAX_RETRIES.
 */
export const MANUAL_PART_RETRY_LIMIT = 5;

export type RetryablePart = {
    status: string;
    retryCount: number;
    fileIndex?: number;
};

/**
 * Parts that the Retry button may re-queue. Failed parts at or above
 * MANUAL_PART_RETRY_LIMIT stay failed so an empty queue is not treated as success.
 */
export function partsEligibleForManualRetry<T extends RetryablePart>(
    parts: T[],
    fileIndex?: number
): T[] {
    return parts.filter((part) => {
        if (part.status !== "failed") return false;
        if (part.retryCount >= MANUAL_PART_RETRY_LIMIT) return false;
        if (fileIndex !== undefined && part.fileIndex !== fileIndex) return false;
        return true;
    });
}

/**
 * Failed parts that have already used every manual retry.
 */
export function partsExhaustedManualRetries<T extends RetryablePart>(
    parts: T[],
    fileIndex?: number
): T[] {
    return parts.filter((part) => {
        if (part.status !== "failed") return false;
        if (part.retryCount < MANUAL_PART_RETRY_LIMIT) return false;
        if (fileIndex !== undefined && part.fileIndex !== fileIndex) return false;
        return true;
    });
}
