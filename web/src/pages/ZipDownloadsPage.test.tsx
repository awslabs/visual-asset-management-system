/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { appCache } from "../services/appCache";
import ZipDownloadsPage, { PROCESSED_QUEUE_TARGET } from "./ZipDownloadsPage";

// The table is covered by its own tests; the page's layout is the subject here.
jest.mock("../components/zipDownloads/ZipDownloadsTable", () => ({
    __esModule: true,
    default: () => <div data-testid="download-queue-table" />,
}));

let mockRouteAnswer: "allow" | "deny" | "fail" = "deny";
const mockCheck = jest.fn();
jest.mock("../services/webRoutesCheck", () => ({
    checkWebRoutesAllowed: (routes: any[]) => {
        mockCheck(routes);
        if (mockRouteAnswer === "fail") return Promise.reject(new Error("no answer"));
        return Promise.resolve(mockRouteAnswer === "allow" ? routes : []);
    },
}));

jest.mock("../transfers", () => ({
    uploadSessionsEnabled: () =>
        (
            require("../services/appCache").appCache.getItem("config")?.featuresEnabled ?? []
        ).includes("UPLOADSESSIONS"),
}));

function mount() {
    return render(
        <MemoryRouter initialEntries={["/zipdownloads"]}>
            <Routes>
                <Route path="/zipdownloads" element={<ZipDownloadsPage />} />
                <Route path="/transfers" element={<div data-testid="transfers-target" />} />
            </Routes>
        </MemoryRouter>
    );
}

describe("ZipDownloadsPage (Processed Download Queue)", () => {
    afterEach(() => {
        localStorage.clear();
        mockRouteAnswer = "deny";
        mockCheck.mockClear();
    });

    it("opens with the page shell, an h1 and the document title, then the table", () => {
        appCache.setItem("config", { featuresEnabled: ["ZIPDOWNLOADS"] });
        const { container } = mount();

        const heading = screen.getByRole("heading", { level: 1, name: "Processed Download Queue" });
        const table = screen.getByTestId("download-queue-table");
        // The page's outermost element is the padded shell, and it holds both the h1 and the
        // table, so the table never sits flush against the side navigation.
        const shell = container.firstElementChild as HTMLElement;
        expect(shell).toContainElement(heading);
        expect(shell).toContainElement(table);
        expect(shell.className).toMatch(/\bawsui_p-top-m_/);
        expect(shell.className).toMatch(/\bawsui_p-horizontal-l_/);
        expect(document.title).toBe("VAMS - Processed Download Queue");
        expect(screen.queryByText(/zip downloads/i)).toBeNull();
        // Without upload sessions there is no Transfers page to move to: nothing is asked.
        expect(mockCheck).not.toHaveBeenCalled();
    });

    it("keeps the shell and heading when the deployment has the feature off", () => {
        appCache.setItem("config", { featuresEnabled: ["UPLOADSESSIONS"] });
        const { container } = mount();
        expect(
            screen.getByRole("heading", { level: 1, name: "Processed Download Queue" })
        ).toBeInTheDocument();
        expect(
            screen.getByText("The Processed Download Queue is not available")
        ).toBeInTheDocument();
        expect(screen.queryByTestId("download-queue-table")).toBeNull();
        expect((container.firstElementChild as HTMLElement).className).toMatch(
            /\bawsui_p-horizontal-l_/
        );
        expect(mockCheck).not.toHaveBeenCalled();
    });

    it("sends the visitor to the queue on the Transfers page when the API allows /transfers", async () => {
        appCache.setItem("config", { featuresEnabled: ["ZIPDOWNLOADS", "UPLOADSESSIONS"] });
        mockRouteAnswer = "allow";
        mount();
        expect(await screen.findByTestId("transfers-target")).toBeInTheDocument();
        expect(mockCheck).toHaveBeenCalledWith([{ method: "GET", route__path: "/transfers" }]);
        expect(PROCESSED_QUEUE_TARGET).toBe("/transfers?view=processed");
        // The table never rendered on the way.
        expect(screen.queryByTestId("download-queue-table")).toBeNull();
    });

    it.each(["deny", "fail"] as const)(
        "shows the queue here when the /transfers answer is %s, so no role loses it",
        async (answer) => {
            appCache.setItem("config", { featuresEnabled: ["ZIPDOWNLOADS", "UPLOADSESSIONS"] });
            mockRouteAnswer = answer;
            mount();
            expect(await screen.findByTestId("download-queue-table")).toBeInTheDocument();
            expect(screen.queryByTestId("transfers-target")).toBeNull();
        }
    );

    it("shows no table while the answer is pending", async () => {
        appCache.setItem("config", { featuresEnabled: ["ZIPDOWNLOADS", "UPLOADSESSIONS"] });
        mockRouteAnswer = "deny";
        mount();
        expect(screen.queryByTestId("download-queue-table")).toBeNull();
        await waitFor(() => expect(screen.getByTestId("download-queue-table")).toBeInTheDocument());
    });
});
