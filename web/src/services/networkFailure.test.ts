/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A request that got no reply is worded by what it was. A read says the request could not reach
 * the service. A write says it may have been carried out, because the browser cannot tell a
 * request that never left it from one whose reply was lost after the API had answered.
 */

import {
    NETWORK_FAILURE_MESSAGE,
    WRITE_OUTCOME_UNKNOWN_MESSAGE,
    requestFailureMessage,
    writeFailureMessage,
} from "./networkFailure";

describe("writeFailureMessage", () => {
    it("says a write that got no reply may have been carried out", () => {
        expect(writeFailureMessage(new TypeError("Failed to fetch"), "Failed to copy file")).toBe(
            WRITE_OUTCOME_UNKNOWN_MESSAGE
        );
    });

    it("does not say the request could not reach the service", () => {
        expect(WRITE_OUTCOME_UNKNOWN_MESSAGE).not.toBe(NETWORK_FAILURE_MESSAGE);
        expect(WRITE_OUTCOME_UNKNOWN_MESSAGE).toBe(
            "The request got no reply, so it may have been carried out. Refresh before you try again."
        );
    });

    it("keeps the API's message for a refused write", () => {
        expect(writeFailureMessage(new Error("Not Authorized"), "Failed to copy file")).toBe(
            "Not Authorized"
        );
    });

    it("uses the fallback for a failure without a message", () => {
        expect(writeFailureMessage({}, "Failed to copy file")).toBe("Failed to copy file");
        expect(writeFailureMessage(undefined, "Failed to copy file")).toBe("Failed to copy file");
    });
});

describe("requestFailureMessage", () => {
    it("keeps the could-not-reach wording for a read that got no reply", () => {
        expect(requestFailureMessage(new TypeError("Failed to fetch"), "Failed to load")).toBe(
            NETWORK_FAILURE_MESSAGE
        );
    });
});
