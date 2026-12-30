/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every step before the review has one action row at its top (Cancel, Previous, Skip, Next), so the
 * wizard footer is empty there; the review step keeps the wizard's footer, whose last button submits
 * (#1528). The skip target follows the wizard's own rule.
 */
import React from "react";
import { render, screen } from "@testing-library/react";
import { wizardFooterActions, wizardSkipTarget } from "./AssetUpload";

jest.mock("../../services/APIService", () => ({}));
jest.mock("../../services/ComplianceService", () => ({}));
jest.mock("./onSubmit", () => ({
    __esModule: true,
    default: () => () => undefined,
    onUploadRetry: jest.fn(),
}));
jest.mock("localforage", () => ({ setItem: jest.fn(), getItem: jest.fn() }));

describe("wizardFooterActions", () => {
    it("leaves the wizard's own footer on the review step", () => {
        expect(wizardFooterActions(4)).toBeUndefined();
    });

    it.each([0, 1, 2, 3])(
        "empties the footer on step %i: the action row has the buttons",
        (step) => {
            const { container } = render(<>{wizardFooterActions(step)}</>);
            expect(screen.queryAllByRole("button")).toHaveLength(0);
            expect(container).toBeEmptyDOMElement();
        }
    );
});

describe("wizardSkipTarget", () => {
    it("offers a skip to the review from the metadata and relationships steps only", () => {
        expect(wizardSkipTarget(0)).toBe(-1);
        expect(wizardSkipTarget(1)).toBe(4);
        expect(wizardSkipTarget(2)).toBe(4);
        expect(wizardSkipTarget(3)).toBe(-1);
        expect(wizardSkipTarget(4)).toBe(-1);
    });
});
