/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The code editor is a lazy download. A failed download retries once on its own; when it still fails
 * the form keeps its place and shows an inline "could not be loaded" notice with Retry, instead of the
 * error replacing the whole page.
 */

import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import ConfigEditor, { __resetMonaco } from "./ConfigEditor";

let mockFailures = 0;
jest.mock("./monacoSetup", () => ({}));
jest.mock("@monaco-editor/react", () => {
    const React2 = require("react");
    const Fake = ({ value }: any) =>
        React2.createElement("pre", { "data-testid": "editor" }, value);
    return {
        __esModule: true,
        get default() {
            return Fake;
        },
    };
});
jest.mock("../../../utils/chunkLoadRecovery", () => {
    const actual = jest.requireActual("../../../utils/chunkLoadRecovery");
    return {
        ...actual,
        // A load that fails `mockFailures` times with a plain error, then resolves.
        lazyWithRetry: (factory: () => Promise<any>) =>
            require("react").lazy(async () => {
                if (mockFailures > 0) {
                    mockFailures -= 1;
                    throw new Error("editor chunk failed");
                }
                return factory();
            }),
    };
});

describe("ConfigEditor download failure", () => {
    beforeEach(() => {
        __resetMonaco();
        jest.spyOn(console, "error").mockImplementation(() => undefined);
    });
    afterEach(() => jest.restoreAllMocks());

    it("renders the editor once the download works", async () => {
        mockFailures = 0;
        await act(async () => {
            render(<ConfigEditor value="x" language="plaintext" />);
        });
        expect(screen.getByTestId("editor")).toBeInTheDocument();
    });

    it("shows an inline notice with Retry when the download fails, and recovers on Retry", async () => {
        mockFailures = 1;
        await act(async () => {
            render(
                <div>
                    <h1>The form</h1>
                    <ConfigEditor value="x" language="plaintext" />
                </div>
            );
        });
        expect(screen.getByText("The editor could not be loaded")).toBeInTheDocument();
        // The rest of the page is still there.
        expect(screen.getByText("The form")).toBeInTheDocument();
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        });
        expect(screen.getByTestId("editor")).toBeInTheDocument();
        expect(screen.queryByText("The editor could not be loaded")).not.toBeInTheDocument();
    });

    it("keeps the notice when the download keeps failing", async () => {
        mockFailures = 5;
        await act(async () => {
            render(<ConfigEditor value="x" language="plaintext" />);
        });
        await act(async () => {
            fireEvent.click(screen.getByRole("button", { name: "Retry" }));
        });
        expect(screen.getByText("The editor could not be loaded")).toBeInTheDocument();
    });
});
