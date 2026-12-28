/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The validation report explains each check (#1735): an information control beside every check's name
 * says what the check verifies ("Checks:") and what the bucket needs to pass it ("To pass:"), from
 * `CHECK_HELP`. Every check id the backend defines has a label and a help entry: the ids are read from
 * the backend's own files (handlers/buckets/bucketValidation.py, whose `CHECK_*` constants name every
 * check of a run and the `run` check of a run that stopped on an error, and bucketService.py, whose
 * not-started check is `start`), so a check added there without a text here fails this test. The control
 * opens on keyboard focus, on hover and on a touch tap, and the trigger is described by the text while
 * it is open (Radix sets `aria-describedby`), so a screen reader reads it.
 */

import fs from "fs";
import path from "path";
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ValidationReport from "./ValidationReport";
import { ValidationRunState } from "../useValidationRun";
import { BucketValidation } from "../bucketRegistrations";
import { CHECK_HELP, CHECK_LABELS, VALIDATION_TEXT } from "../constants";

const BUCKET_HANDLERS = path.resolve(__dirname, "../../../../../backend/backend/handlers/buckets");

/** The check ids the backend answers: every `CHECK_<NAME> = "<id>"` of the validation function, and `start`. */
const backendCheckIds = (): string[] => {
    const validation = fs.readFileSync(path.join(BUCKET_HANDLERS, "bucketValidation.py"), "utf8");
    const ids = Array.from(validation.matchAll(/^CHECK_[A-Z_]+ = "([A-Za-z]+)"$/gm), (m) => m[1]);
    const service = fs.readFileSync(path.join(BUCKET_HANDLERS, "bucketService.py"), "utf8");
    const notStarted = service.match(/^VALIDATION_NOT_STARTED_CHECK = \{"check": "([A-Za-z]+)"/m);
    if (notStarted) ids.push(notStarted[1]);
    return ids;
};

const runState = (validation: BucketValidation): ValidationRunState => ({
    bucket: null,
    validation,
    polling: false,
    following: false,
    starting: false,
    error: null,
    note: null,
    start: jest.fn(async () => undefined),
    refresh: jest.fn(async () => undefined),
});

const toastFlow = { success: jest.fn(), info: jest.fn(), warning: jest.fn(), error: jest.fn() };

const everyCheckRun = (ids: string[]): BucketValidation => ({
    runId: "run-1",
    state: "failed",
    current: true,
    finishedAt: "2027-01-05T09:02:00Z",
    checks: ids.map((check) => ({ check, result: "fail", reason: "A fixed reason" })),
});

/** The explanation on screen, and the live region that reads its text once it is in place. */
const shownBody = async () => {
    const tip = await screen.findByRole("tooltip");
    const body = within(tip).getByTestId("info-tooltip-body");
    const announcement = within(tip).getByRole("status");
    await waitFor(() => expect(announcement).not.toBeEmptyDOMElement());
    return { body, announcement };
};

describe("check help constants", () => {
    const ids = backendCheckIds();

    it("reads the backend's check ids", () => {
        // The thirteen checks of a run, `run` and `start`; a parse that found none would pass vacuously.
        expect(ids).toEqual(
            expect.arrayContaining(["ownerAndRegion", "bucketPolicy", "run", "start"])
        );
        expect(ids.length).toBeGreaterThanOrEqual(15);
    });

    it.each(backendCheckIds())("has a label and both help parts for %s", (id) => {
        expect(CHECK_LABELS[id]).toBeTruthy();
        expect(CHECK_HELP[id]?.checks).toMatch(/\.$/);
        expect(CHECK_HELP[id]?.toPass).toMatch(/\.$/);
    });

    it("has no help entry for a check the backend does not define", () => {
        expect(Object.keys(CHECK_HELP).sort()).toEqual([...ids].sort());
    });
});

describe("the report's check help", () => {
    const ids = backendCheckIds();

    it("puts one information control beside every check's name", () => {
        render(
            <ValidationReport
                run={runState(everyCheckRun(ids))}
                location="scans/"
                toastFlow={toastFlow}
            />
        );
        const rows = screen.getAllByTestId("validation-check");
        expect(rows).toHaveLength(ids.length);
        rows.forEach((row, index) => {
            const label = CHECK_LABELS[ids[index]];
            const name = within(row).getByTestId("validation-check-name");
            expect(name).toHaveTextContent(label);
            // The control is in the name's cell, right after the name.
            const control = within(row).getByRole("button", {
                name: VALIDATION_TEXT.checkHelpLabel(label),
            });
            expect(name.nextElementSibling).toBe(control);
            expect(control).toHaveAttribute("tabindex", "0");
        });
    });

    it("opens on keyboard focus with both parts of the check's text and announces them", async () => {
        render(
            <ValidationReport
                run={runState(everyCheckRun(["events"]))}
                location="scans/"
                toastFlow={toastFlow}
            />
        );
        const control = screen.getByRole("button", {
            name: VALIDATION_TEXT.checkHelpLabel(CHECK_LABELS.events),
        });
        // The run button and refresh come first in the tab order; tab until the control has focus.
        for (let i = 0; i < 5 && document.activeElement !== control; i += 1) {
            await userEvent.tab();
        }
        expect(control).toHaveFocus();
        const { body, announcement } = await shownBody();
        expect(body).toHaveTextContent(
            `${VALIDATION_TEXT.checkHelpChecks} ${CHECK_HELP.events.checks}`
        );
        expect(body).toHaveTextContent(
            `${VALIDATION_TEXT.checkHelpToPass} ${CHECK_HELP.events.toPass}`
        );
        expect(announcement).toHaveTextContent(CHECK_HELP.events.toPass);
        expect(control).toHaveFocus();
        await userEvent.keyboard("{Escape}");
        expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    });

    it("opens on a touch tap and closes on a second tap", async () => {
        render(
            <ValidationReport
                run={runState(everyCheckRun(["cors"]))}
                location="scans/"
                toastFlow={toastFlow}
            />
        );
        const control = screen.getByRole("button", {
            name: VALIDATION_TEXT.checkHelpLabel(CHECK_LABELS.cors),
        });
        const user = userEvent.setup();
        await user.pointer({ keys: "[TouchA]", target: control });
        const { body } = await shownBody();
        expect(body).toHaveTextContent(CHECK_HELP.cors.toPass);
        await user.pointer({ keys: "[TouchA]", target: control });
        expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();
    });

    it("shows no control for a check id the page does not know", () => {
        render(
            <ValidationReport
                run={runState(everyCheckRun(["someFutureCheck"]))}
                location="scans/"
                toastFlow={toastFlow}
            />
        );
        const row = screen.getByTestId("validation-check");
        expect(within(row).getByTestId("validation-check-name")).toHaveTextContent(
            "someFutureCheck"
        );
        expect(within(row).queryByRole("button")).not.toBeInTheDocument();
    });
});
