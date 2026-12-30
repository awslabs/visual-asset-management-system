/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file step of Create Asset has one Next and one Cancel (the action bar above the list), so the
 * wizard footer there offers only Previous (#1528). Every other step keeps the wizard's own footer.
 */
import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { wizardFooterActions } from "./AssetUpload";

jest.mock("../../services/APIService", () => ({}));
jest.mock("../../services/ComplianceService", () => ({}));
jest.mock("./onSubmit", () => ({
    __esModule: true,
    default: () => () => undefined,
    onUploadRetry: jest.fn(),
}));
jest.mock("localforage", () => ({ setItem: jest.fn(), getItem: jest.fn() }));

describe("wizardFooterActions", () => {
    it.each([0, 1, 2, 4])("leaves the wizard's own footer on step %i", (step) => {
        expect(wizardFooterActions(step, jest.fn())).toBeUndefined();
    });

    it("empties the footer on the file step: Cancel, Previous and Next are in the action row", () => {
        const { container } = render(<>{wizardFooterActions(3, jest.fn())}</>);
        expect(screen.queryAllByRole("button")).toHaveLength(0);
        expect(container).toBeEmptyDOMElement();
    });
});
