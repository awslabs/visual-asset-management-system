/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import HashLocationSync, { hashToPath } from "./HashLocationSync";

const Where = () => {
    const location = useLocation();
    return <div data-testid="where">{`${location.pathname}${location.search}`}</div>;
};

describe("hashToPath", () => {
    it("reads the route out of the hash", () => {
        expect(hashToPath("#/databases/db1/assets?x=1")).toBe("/databases/db1/assets?x=1");
        expect(hashToPath("#databases")).toBe("/databases");
        expect(hashToPath("")).toBe("/");
        expect(hashToPath("#")).toBe("/");
    });
});

describe("HashLocationSync", () => {
    afterEach(() => {
        window.location.hash = "";
    });

    it("moves a router that started on Home to the route the hash names", async () => {
        window.location.hash = "#/databases";
        render(
            <MemoryRouter initialEntries={["/"]}>
                <HashLocationSync />
                <Where />
            </MemoryRouter>
        );
        await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/databases"));
    });

    it("leaves a router that already shows the hash's route alone", () => {
        window.location.hash = "#/databases";
        render(
            <MemoryRouter initialEntries={["/databases"]}>
                <HashLocationSync />
                <Where />
            </MemoryRouter>
        );
        expect(screen.getByTestId("where")).toHaveTextContent("/databases");
    });
});
