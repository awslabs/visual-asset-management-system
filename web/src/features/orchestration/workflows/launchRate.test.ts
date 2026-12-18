/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { launchRateBody, parseLaunchRate } from "./launchRate";

describe("parseLaunchRate", () => {
    it("reads a whole number of at least 1", () => {
        expect(parseLaunchRate("10")).toBe(10);
        expect(parseLaunchRate(" 7 ")).toBe(7);
    });

    it.each(["", "0", "-3", "2.5", "abc", "1e3"])("reads %p as unlimited", (typed) => {
        expect(parseLaunchRate(typed)).toBeUndefined();
    });
});

describe("launchRateBody", () => {
    it("is empty when neither limit is set, so a stored limit is cleared on save", () => {
        expect(launchRateBody("", "")).toEqual({});
        expect(launchRateBody("0", "x")).toEqual({});
    });

    it("carries only the limits that are set", () => {
        expect(launchRateBody("5", "")).toEqual({ launchRate: { perAssetPerMinute: 5 } });
        expect(launchRateBody("", "120")).toEqual({ launchRate: { perWorkflowPerMinute: 120 } });
        expect(launchRateBody("5", "120")).toEqual({
            launchRate: { perAssetPerMinute: 5, perWorkflowPerMinute: 120 },
        });
    });
});
