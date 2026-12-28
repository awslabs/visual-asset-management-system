/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The access policy panel and the validation report of Bucket Management (#1735), on their own.
 * The panel shows every note the API answers, as the API words them, and none of its own; the report
 * shows each check with its label, the API's result and reason, says a stale run no longer enables
 * the bucket and greys Run validation with the reason it is given. Notices follow the Callout rules:
 * only a failure the user must see now is an alert.
 */

import React from "react";
import { render, screen, within } from "@testing-library/react";
import { AccessPolicyDetails } from "./AccessPolicyPanel";
import ValidationReport from "./ValidationReport";
import { BucketAccessPolicy } from "../bucketRegistrations";
import { accessPolicyOf, FAILED_RUN, PASSED_RUN } from "../bucketRegistrations.testdata";

jest.mock("../../../services/APIService", () => ({
    fetchBucketAccessPolicy: jest.fn(),
}));

const OMITTED =
    "This deployment's additional bucket policy statement (infra/config/policy/s3AdditionalBucketPolicyConfig.json) is too large to include; add it to the bucket policy yourself.";
const NO_PREFIX =
    "This deployment sets no IAM role name prefix, so the statements admit any role of the account that carries this deployment's tags. Reserve the vams: tag keys with a service control policy so only VAMS can set them.";
const REMOVE =
    "Disabling or deleting the registration stops VAMS from using the bucket; the bucket policy keeps its access until these statements are removed.";

describe("Access policy notes", () => {
    it("shows every note the API answers, as the API words them, in an info notice", () => {
        render(
            <AccessPolicyDetails
                policy={
                    accessPolicyOf("photos", {
                        notes: [NO_PREFIX, OMITTED, REMOVE],
                    }) as unknown as BucketAccessPolicy
                }
            />
        );
        const notes = screen.getByTestId("access-policy-notes");
        for (const note of [NO_PREFIX, OMITTED, REMOVE]) {
            expect(within(notes).getByText(note)).toBeInTheDocument();
        }
        expect(within(notes).getAllByRole("listitem")).toHaveLength(3);
        expect(within(notes).getByText("Notes")).toBeInTheDocument();
        // A notice, not an alert: nothing failed.
        expect(within(notes).queryByRole("alert")).not.toBeInTheDocument();
        expect(screen.getByTestId("access-policy-panel")).not.toHaveTextContent("nothing else");
    });

    it("shows no notes panel when the answer has none", () => {
        render(
            <AccessPolicyDetails
                policy={accessPolicyOf("photos") as unknown as BucketAccessPolicy}
            />
        );
        expect(screen.queryByTestId("access-policy-notes")).not.toBeInTheDocument();
    });

    it("makes each generated block a labelled region a keyboard user can scroll", () => {
        render(
            <AccessPolicyDetails
                policy={accessPolicyOf("photos") as unknown as BucketAccessPolicy}
            />
        );
        for (const name of ["Bucket policy", "Amazon EventBridge notifications", "CORS rule"]) {
            expect(screen.getByRole("region", { name })).toHaveAttribute("tabindex", "0");
        }
    });

    it("says the key statements are shared by the registrations on the key", () => {
        const statement = { Sid: "VamsKeyRead0a1b2c3d", Effect: "Allow", Action: "kms:Decrypt" };
        render(
            <AccessPolicyDetails
                policy={
                    accessPolicyOf("photos", {
                        keyPolicyStatements: [statement],
                        keyPolicySteps: ["Save the key policy as key-policy.json"],
                    }) as unknown as BucketAccessPolicy
                }
            />
        );
        expect(screen.getByRole("region", { name: "Key policy" })).toHaveTextContent(
            "VamsKeyRead0a1b2c3d"
        );
        expect(
            screen.getByText(
                "Add these statements to the key policy. Every registration of this deployment on this key uses the same two, so they are already in place when another registration on the key added them. The key needs no IAM grant."
            )
        ).toBeInTheDocument();
    });
});

describe("ValidationReport", () => {
    const run = (patch: any = {}) => ({
        bucket: null,
        validation: PASSED_RUN,
        polling: false,
        following: false,
        starting: false,
        error: null,
        note: null,
        start: jest.fn(),
        refresh: jest.fn(),
        ...patch,
    });

    it("shows each check with its label, result and the API's reason", () => {
        render(<ValidationReport run={run()} location="scans/lidar/" />);
        const checks = screen.getByRole("list", { name: "Validation checks" });
        expect(within(checks).getByText("Versioning")).toBeInTheDocument();
        expect(within(checks).getByText("Access logging")).toBeInTheDocument();
        // Every check the API runs has a label; no raw id is shown.
        expect(within(checks).getByText("Bucket policy")).toBeInTheDocument();
        expect(screen.queryByText("bucketPolicy")).not.toBeInTheDocument();
        expect(within(checks).getByText("Server access logging is off")).toBeInTheDocument();
        expect(within(checks).getByText("Warning")).toBeInTheDocument();
        expect(screen.getByTestId("validation-state")).toHaveTextContent("Passed");
        expect(screen.getByText("Finished 2027-01-05 09:02:00 UTC.")).toBeInTheDocument();
        expect(screen.queryByTestId("validation-stale")).not.toBeInTheDocument();
    });

    it("sets each check's name, pill and reason on one baseline where they share a row", () => {
        render(<ValidationReport run={run()} location="scans/lidar/" />);
        const rows = screen.getAllByTestId("validation-check");
        expect(rows.length).toBe(PASSED_RUN.checks.length);
        for (const row of rows) {
            // The name, the pill and the reason; that they share one baseline from `sm` is measured in
            // the browser by the tracked e2e/buckets.spec.ts dialog case.
            expect(row.children).toHaveLength(3);
        }
    });

    it("shows a failed run's failed checks", () => {
        render(<ValidationReport run={run({ validation: FAILED_RUN })} location="scans/lidar/" />);
        expect(screen.getByTestId("validation-state")).toHaveTextContent("Failed");
        expect(screen.getByText("Owner and Region")).toBeInTheDocument();
        expect(screen.getAllByText("Failed").length).toBeGreaterThanOrEqual(2);
        expect(screen.getByText("Not run because an earlier check failed")).toBeInTheDocument();
    });

    it("says a run of older settings no longer enables the bucket, as a warning", () => {
        render(
            <ValidationReport
                run={run({ validation: { ...PASSED_RUN, current: false } })}
                location="scans/lidar/"
            />
        );
        const stale = screen.getByTestId("validation-stale");
        expect(stale).toHaveTextContent("The settings changed after this run.");
        expect(within(stale).queryByRole("alert")).not.toBeInTheDocument();
    });

    it("announces a refused run as an alert", () => {
        render(
            <ValidationReport
                run={run({ error: "A validation run is already running" })}
                location="scans/lidar/"
            />
        );
        expect(within(screen.getByTestId("validation-error")).getByRole("alert")).toHaveTextContent(
            "A validation run is already running"
        );
    });

    it("says no run has happened yet", () => {
        render(<ValidationReport run={run({ validation: null })} location="scans/lidar/" />);
        expect(screen.getByText("No validation has run for this bucket yet.")).toBeInTheDocument();
        expect(screen.getByText("No checks to show.")).toBeInTheDocument();
    });

    it("greys Run validation with the reason it is given, and keeps it focusable", () => {
        render(
            <ValidationReport
                run={run()}
                location="scans/lidar/"
                runDisabledReason="Your role does not allow validating buckets."
            />
        );
        const button = screen.getByTestId("run-validation-button");
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).not.toBeDisabled();
        expect(button).toHaveAttribute(
            "aria-description",
            "Your role does not allow validating buckets."
        );
    });

    it("keeps Run validation busy while a run is read, with what it does", () => {
        render(<ValidationReport run={run({ polling: true })} location="scans/lidar/" />);
        const button = screen.getByTestId("run-validation-button");
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).toHaveTextContent("Running...");
    });

    it("greys Run validation with the reason while it follows a run started elsewhere", () => {
        const going = { runId: "run-x", state: "running", checks: [] };
        const { rerender } = render(
            <ValidationReport
                run={run({ following: true, validation: going })}
                location="scans/lidar/"
            />
        );
        const button = screen.getByTestId("run-validation-button");
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).toHaveTextContent("Run validation");
        expect(button).toHaveAttribute(
            "aria-description",
            "A validation run is going. Its result shows here when it ends."
        );
        expect(screen.getByTestId("validation-state")).toHaveTextContent("Running");
        expect(screen.getByTestId("validation-report")).toHaveAttribute("aria-busy", "true");
        // The caller's reason (the route listing, the row) comes first.
        rerender(
            <ValidationReport
                run={run({ following: true, validation: going })}
                location="scans/lidar/"
                runDisabledReason="Your role does not allow validating buckets."
            />
        );
        expect(screen.getByTestId("run-validation-button")).toHaveAttribute(
            "aria-description",
            "Your role does not allow validating buckets."
        );
        // Once the run ended the button takes a run again.
        rerender(<ValidationReport run={run({ following: false })} location="scans/lidar/" />);
        expect(screen.getByTestId("run-validation-button")).not.toHaveAttribute("aria-disabled");
    });
});

describe("Access setup steps", () => {
    it("sets each command of a step in the site's code element, and the rest as text", () => {
        render(<AccessPolicyDetails policy={accessPolicyOf("scans") as BucketAccessPolicy} />);
        const steps = screen.getByTestId("bucket-policy-steps");
        const command = within(steps).getByTestId("step-command");
        expect(command.tagName).toBe("CODE");
        expect(command).toHaveTextContent(
            "aws s3api get-bucket-policy --bucket scans --expected-bucket-owner 111122223333 --query Policy --output text > policy.json"
        );
        expect(steps).toHaveTextContent(
            "Save the bucket policy as policy.json: aws s3api get-bucket-policy --bucket scans"
        );
        expect(steps).toHaveTextContent("(NoSuchBucketPolicy means there is none).");
        // A step without a command has no code element.
        expect(within(screen.getByTestId("cors-steps")).queryByTestId("step-command")).toBeNull();
    });
});
