/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { launchRateBody, launchRateProblem, parseLaunchRate } from "./launchRate";
import { validateWorkflow } from "./workflowValidation";

describe("parseLaunchRate", () => {
    it("reads a whole number from 1 to 6000", () => {
        expect(parseLaunchRate("10")).toEqual({ kind: "value", value: 10 });
        expect(parseLaunchRate(" 7 ")).toEqual({ kind: "value", value: 7 });
        expect(parseLaunchRate("6000")).toEqual({ kind: "value", value: 6000 });
    });

    it.each(["", "  ", "0"])("reads %p as no limit", (typed) => {
        expect(parseLaunchRate(typed)).toEqual({ kind: "unlimited" });
    });

    it.each(["-3", "2.5", "abc", "1e3", "6001", "10 0"])(
        "reads %p as invalid, not as no limit",
        (typed) => {
            expect(parseLaunchRate(typed)).toEqual({ kind: "invalid" });
        }
    );
});

describe("launchRateProblem", () => {
    it("is empty for empty and valid input and names the rule otherwise", () => {
        expect(launchRateProblem("")).toBe("");
        expect(launchRateProblem("30")).toBe("");
        expect(launchRateProblem("2.5")).toMatch(/whole number from 1 to 6000/);
    });
});

describe("launchRateBody", () => {
    it("is empty when neither limit is set, so a stored limit is cleared on save", () => {
        expect(launchRateBody("", "")).toEqual({});
        expect(launchRateBody("0", "  ")).toEqual({});
    });

    it("carries only the limits that are set", () => {
        expect(launchRateBody("5", "")).toEqual({ launchRate: { perAssetPerMinute: 5 } });
        expect(launchRateBody("", "120")).toEqual({ launchRate: { perWorkflowPerMinute: 120 } });
    });

    it("passes an invalid value through as typed, never as no limit", () => {
        expect(launchRateBody("2.5", "120")).toEqual({
            launchRate: { perAssetPerMinute: "2.5", perWorkflowPerMinute: 120 },
        });
        expect(launchRateBody("", "abc")).toEqual({ launchRate: { perWorkflowPerMinute: "abc" } });
    });
});

describe("the workflow validation refuses an invalid limit", () => {
    const base = {
        databaseId: "db1",
        workflowName: "W",
        specifiedPipelines: [{ pipelineDatabaseId: "GLOBAL", pipelineId: "p1" }],
    } as any;

    it.each(["2.5", "-3", "1e3", "abc", "6001"])("%p", (typed) => {
        const wf = { ...base, systemConfig: launchRateBody(typed, "") };
        const result = validateWorkflow({ ...wf, systemConfig: { ...wf.systemConfig } }, {});
        expect(result.errors.join(" ")).toMatch(/launch limit per asset must be a whole number/);
    });

    it("accepts no limit and valid limits", () => {
        for (const [a, w] of [
            ["", ""],
            ["5", "120"],
            ["0", "0"],
        ]) {
            const result = validateWorkflow({ ...base, systemConfig: launchRateBody(a, w) }, {});
            expect(result.errors.join(" ")).not.toMatch(/launch limit/);
        }
    });
});
