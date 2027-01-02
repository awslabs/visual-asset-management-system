/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import JobsPage from "./JobsPage";

// The table is covered by its own tests; the page's layout is the subject here.
jest.mock("../components/jobs/JobsTable", () => ({
    __esModule: true,
    default: () => <div data-testid="jobs-table" />,
}));

describe("JobsPage", () => {
    it("opens with the page shell, an h1 and the document title, then the table", () => {
        const { container } = render(<JobsPage />);
        const heading = screen.getByRole("heading", { level: 1, name: "Jobs" });
        const shell = container.firstElementChild as HTMLElement;
        expect(shell).toContainElement(heading);
        expect(shell).toContainElement(screen.getByTestId("jobs-table"));
        expect(shell.className).toMatch(/\bawsui_p-top-m_/);
        expect(shell.className).toMatch(/\bawsui_p-horizontal-l_/);
        expect(document.title).toBe("VAMS - Jobs");
    });
});
