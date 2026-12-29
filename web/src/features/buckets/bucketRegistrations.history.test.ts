/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The history line of the page and of `vamscli bucket get` / `bucket list` (#1735) is one rule written
 * twice (TypeScript here, Python in the CLI). The shared cases in backend/tests/fixtures/bucketHistoryLines.json
 * hold both to the same answer: this suite asserts the web's line for each, the CLI suite
 * (tools/VamsCLI/tests/test_bucket_cli_contract.py) the CLI's.
 */

import fs from "fs";
import path from "path";
import { BucketRegistration, historyLine, transitionStepKinds } from "./bucketRegistrations";

const FIXTURE = path.resolve(
    __dirname,
    "../../../../backend/tests/fixtures/bucketHistoryLines.json"
);

const cases: {
    name: string;
    row: BucketRegistration;
    line: string | null;
    steps: (string | null)[];
}[] = JSON.parse(fs.readFileSync(FIXTURE, "utf8")).cases;

describe("the shared history line cases", () => {
    it("holds enough cases to cover every step kind", () => {
        expect(cases.length).toBeGreaterThanOrEqual(10);
    });

    it.each(cases.map((entry) => [entry.name, entry]))("%s", (_name, entry) => {
        expect(historyLine(entry.row)).toBe(entry.line);
    });
});

// The step each entry names is the rule the API trims a history by (the backend suite asserts the same
// steps for transition_steps), so the line and the trim cannot drift apart.
describe("the step each history entry names", () => {
    it("names at least one step of every kind the cases hold", () => {
        const kinds = new Set(cases.flatMap((entry) => entry.steps).filter(Boolean));
        expect(Array.from(kinds).sort()).toEqual([
            "adopted",
            "created",
            "enabled",
            "left",
            "registration",
            "returned",
            "rolledBack",
        ]);
    });

    it.each(cases.map((entry) => [entry.name, entry]))("%s", (_name, entry) => {
        expect(transitionStepKinds(entry.row)).toEqual(entry.steps);
    });
});
