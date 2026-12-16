/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * A field's hint and validation message are tied to it with aria-describedby, and a field that
 * failed validation reports aria-invalid, so a screen reader announces them with the field.
 */

import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import PipelineForm from "./PipelineForm";

jest.mock("../api/queries", () => ({
    useCreatePipeline: jest.fn(() => ({ mutateAsync: jest.fn() })),
    useUpdatePipeline: jest.fn(() => ({ mutateAsync: jest.fn() })),
}));
jest.mock("../../../services/appCache", () => ({
    appCache: { getItem: jest.fn(() => ({ featuresEnabled: [] })) },
}));

const renderForm = () =>
    render(
        <QueryClientProvider client={new QueryClient()}>
            <PipelineForm mode="create" databaseId="db1" onDone={jest.fn()} />
        </QueryClientProvider>
    );

describe("PipelineForm field descriptions", () => {
    it("points the Lambda field at its hint while the hint is shown", () => {
        renderForm();
        const field = screen.getByLabelText(/Lambda Resource ID/);
        const hint = screen.getByText("Leave blank to auto-provision a new Lambda");
        expect(hint.id).toBeTruthy();
        expect(field.getAttribute("aria-describedby")).toContain(hint.id);
        expect(field).toHaveAttribute("aria-invalid", "false");
    });

    it("links each failed field to its message and marks it invalid after a failed submit", async () => {
        renderForm();
        fireEvent.submit(document.getElementById("pipeline-form")!);
        const name = screen.getByLabelText(/Pipeline Name/);
        await waitFor(() => expect(name).toHaveAttribute("aria-invalid", "true"));
        const describedBy = name.getAttribute("aria-describedby") || "";
        expect(describedBy).not.toBe("");
        const message = document.getElementById(describedBy.split(" ").pop()!);
        expect(message).not.toBeNull();
        expect(message!.textContent).toMatch(/\S/);
    });

    it("gives every error paragraph an id that a field names", async () => {
        renderForm();
        fireEvent.submit(document.getElementById("pipeline-form")!);
        await waitFor(() =>
            expect(screen.getByLabelText(/Pipeline Name/)).toHaveAttribute("aria-invalid", "true")
        );
        const errors = Array.from(document.querySelectorAll("p.text-vams-error"));
        expect(errors.length).toBeGreaterThan(0);
        for (const paragraph of errors) {
            expect(paragraph.id).toBeTruthy();
            expect(document.querySelector(`[aria-describedby~="${paragraph.id}"]`)).not.toBeNull();
        }
    });
});
