/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { render, screen } from "@testing-library/react";
import PointCloudLabelsPanel, { MAX_CLASS_ROWS } from "./PointCloudLabelsPanel";

const baseProps = {
    hiddenLabels: new Set<string>(),
    onToggleLabel: jest.fn(),
    minConfidence: 0.5,
    onMinConfidence: jest.fn(),
    boxes: [],
    totalBoxes: 0,
    selectedId: null,
    onSelectBox: jest.fn(),
    colorModes: ["rgb" as const],
    colorMode: "rgb" as const,
    onColorMode: jest.fn(),
    pointSize: 2,
    onPointSize: jest.fn(),
    onResetView: jest.fn(),
    onHide: jest.fn(),
};

const classes = (count: number) =>
    Array.from({ length: count }, (_, position) => ({ label: `class_${position}`, count: 1 }));

describe("PointCloudLabelsPanel class list", () => {
    it("lists every class when there are few", () => {
        render(<PointCloudLabelsPanel {...baseProps} labels={classes(3)} />);
        expect(screen.getAllByRole("checkbox").length).toBeGreaterThanOrEqual(3);
        expect(screen.getByText("class_2")).toBeInTheDocument();
        expect(screen.queryByText(/more classes are not listed/)).toBeNull();
    });

    it("renders at most MAX_CLASS_ROWS class rows and says how many are not listed", () => {
        render(<PointCloudLabelsPanel {...baseProps} labels={classes(MAX_CLASS_ROWS + 25)} />);
        expect(screen.getByText(`class_${MAX_CLASS_ROWS - 1}`)).toBeInTheDocument();
        expect(screen.queryByText(`class_${MAX_CLASS_ROWS}`)).toBeNull();
        expect(screen.getByText("25 more classes are not listed.")).toBeInTheDocument();
    });
});
