/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The validation report (#1735) with checks that did not run: a check that did not run because an earlier
 * one failed is shown as Not run in a neutral pill and is no failure, whether the API answers it as `notRun`
 * or, from a server of an earlier version, as `fail` with the fixed not-run reason. A summary line above the
 * checks names the failed ones, so they are the first thing read also where the list runs below the fold,
 * and the run's toast counts only them. A run that stopped on an error names its one check.
 */

import React from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ValidationReport from "./ValidationReport";
import { ValidationRunOutcome, ValidationRunState } from "../useValidationRun";
import { BucketValidation } from "../bucketRegistrations";
import { CHECK_NOT_RUN_REASON } from "../constants";

const toastFlow = { success: jest.fn(), info: jest.fn(), warning: jest.fn(), error: jest.fn() };

const failedRun = (notRun: "notRun" | "fail"): BucketValidation => ({
    runId: "run-1",
    state: "failed",
    current: true,
    finishedAt: "2027-01-05T09:02:00Z",
    checks: [
        { check: "ownerAndRegion", result: "pass", reason: "The bucket belongs to this account" },
        { check: "layout", result: "fail", reason: "The bucket policy has no VamsList statement" },
        { check: "probeReadWrite", result: notRun, reason: CHECK_NOT_RUN_REASON },
        { check: "canaryDenied", result: notRun, reason: CHECK_NOT_RUN_REASON },
        { check: "events", result: notRun, reason: CHECK_NOT_RUN_REASON },
        { check: "accessLogging", result: "warn", reason: "Server access logging is off" },
    ],
});

const runState = (
    validation: BucketValidation | null,
    start?: ValidationRunState["start"]
): ValidationRunState => ({
    bucket: null,
    validation,
    polling: false,
    following: false,
    starting: false,
    error: null,
    note: null,
    start: start ?? jest.fn(async () => undefined),
    refresh: jest.fn(async () => undefined),
});

const pills = () =>
    screen.getAllByTestId("validation-check").map((item) => {
        const [, pill] = Array.from(item.children).map((part) => part.textContent ?? "");
        const name = within(item).getByTestId("validation-check-name").textContent ?? "";
        return `${name}: ${pill}`;
    });

beforeEach(() => jest.clearAllMocks());

describe.each(["notRun", "fail"] as const)(
    "a run with checks that did not run (%s)",
    (answered) => {
        it("shows them as Not run in a neutral pill and names only the failure first", () => {
            render(
                <ValidationReport
                    run={runState(failedRun(answered))}
                    location="scans/lidar/"
                    toastFlow={toastFlow}
                />
            );
            expect(pills()).toEqual([
                "Owner and Region: ✓Passed",
                "Layout: ✕Failed",
                "Read and write test: Not run",
                "Untagged role refused: Not run",
                "Events: Not run",
                "Access logging: !Warning",
            ]);
            const summary = screen.getByTestId("validation-summary");
            expect(summary).toHaveTextContent(
                "1 check failed: Layout. 3 checks did not run because of it."
            );
            // The summary comes before the list of checks.
            const list = screen.getByRole("list", { name: "Validation checks" });
            expect(
                summary.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING
            ).toBeTruthy();
            // The Not run pill is the neutral one, not the failure's.
            const notRunPill = within(screen.getAllByTestId("validation-check")[2]).getByText(
                "Not run"
            );
            expect(notRunPill.parentElement?.className).not.toMatch(/red/);
        });

        it("counts only the failed check in the toast of the run it started", async () => {
            const start = jest.fn(async (onOutcome?: (outcome: ValidationRunOutcome) => void) => {
                onOutcome?.({ kind: "finished", validation: failedRun(answered) });
            });
            const user = userEvent.setup();
            render(
                <ValidationReport
                    run={runState(null, start)}
                    location="scans/lidar/"
                    toastFlow={toastFlow}
                />
            );
            await user.click(screen.getByTestId("run-validation-button"));
            expect(toastFlow.warning).toHaveBeenCalledWith("Validation did not pass", {
                description: "scans/lidar/: 1 check failed: Layout",
            });
        });
    }
);

describe("the report's names", () => {
    it("names the one check of a run that stopped on an error", () => {
        render(
            <ValidationReport
                run={runState({
                    runId: "run-1",
                    state: "failed",
                    checks: [
                        {
                            check: "run",
                            result: "fail",
                            reason: "The validation stopped on an unexpected error; try again",
                        },
                    ],
                })}
                location="scans/lidar/"
                toastFlow={toastFlow}
            />
        );
        expect(pills()).toEqual(["Validation run: ✕Failed"]);
        expect(screen.getByTestId("validation-summary")).toHaveTextContent(
            "1 check failed: Validation run."
        );
    });

    it("shows no summary for a passed run, nor while a run is going", () => {
        const { rerender } = render(
            <ValidationReport
                run={runState({
                    runId: "run-1",
                    state: "passed",
                    checks: [{ check: "layout", result: "pass", reason: null }],
                })}
                location="scans/lidar/"
                toastFlow={toastFlow}
            />
        );
        expect(screen.queryByTestId("validation-summary")).not.toBeInTheDocument();
        rerender(
            <ValidationReport
                run={runState({ ...failedRun("notRun"), state: "running" })}
                location="scans/lidar/"
                toastFlow={toastFlow}
            />
        );
        expect(screen.queryByTestId("validation-summary")).not.toBeInTheDocument();
    });

    it("reads a failure whose reason only looks like the not-run reason as a failure", () => {
        render(
            <ValidationReport
                run={runState({
                    runId: "run-1",
                    state: "failed",
                    checks: [
                        { check: "events", result: "fail", reason: `${CHECK_NOT_RUN_REASON}.` },
                    ],
                })}
                location="scans/lidar/"
                toastFlow={toastFlow}
            />
        );
        expect(pills()).toEqual(["Events: ✕Failed"]);
    });
});
