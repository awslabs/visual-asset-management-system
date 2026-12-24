/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The toasts of one flow (#1735) go through the app's `useToast()` provider, and each replaces the
 * flow's earlier toast, so a flow shows one toast at a time; other toasts are left alone. The real
 * provider and its Flashbar renderer are used.
 */

import React from "react";
import { act, render } from "@testing-library/react";
import { ToastProvider, useToast } from "../orchestration/components/ToastProvider";
import { ToastFlow, useToastFlow } from "./useToastFlow";

let flow: ToastFlow;
let other: ReturnType<typeof useToast>;
const Probe: React.FC = () => {
    flow = useToastFlow();
    other = useToast();
    return null;
};

// The provider's stack (Cloudscape keeps a removed toast's node on the page while it animates out, so
// the rendered list is not the stack).
const shown = () => other.toasts.map((toast) => toast.title);

beforeEach(() => {
    render(
        <ToastProvider>
            <Probe />
        </ToastProvider>
    );
});

describe("useToastFlow", () => {
    it("shows one toast of the flow at a time, the latest", () => {
        act(() => {
            flow.success("Bucket registered", { description: "photos/" });
        });
        act(() => {
            flow.info("Validation started", { description: "photos/" });
        });
        act(() => {
            flow.success("Validation passed", { description: "photos/" });
        });
        expect(shown()).toEqual(["Validation passed"]);
    });

    it("leaves the toasts other code raised", () => {
        act(() => {
            other.error("Search failed", { description: "x" });
        });
        act(() => {
            flow.success("Bucket registered");
        });
        act(() => {
            flow.warning("Validation did not pass");
        });
        expect(shown()).toEqual(["Search failed", "Validation did not pass"]);
    });

    it("keeps the toast on screen when the same one is raised again", () => {
        let first = "";
        let second = "";
        act(() => {
            first = flow.info("Validation started", { description: "photos/" });
        });
        act(() => {
            second = flow.info("Validation started", { description: "photos/" });
        });
        expect(second).toBe(first);
        expect(shown()).toHaveLength(1);
    });
});
