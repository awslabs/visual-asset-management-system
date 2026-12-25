/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import DateInput from "./DateInput";

jest.mock("@cloudscape-design/components", () => ({
    FormField: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
    DatePicker: ({
        value,
        onChange,
    }: {
        value: string;
        onChange: (event: { detail: { value: string } }) => void;
    }) => (
        <input
            value={value}
            onChange={(event) => onChange({ detail: { value: event.target.value } })}
        />
    ),
}));

afterEach(() => {
    jest.restoreAllMocks();
});

it("keeps the UTC calendar day when the local date is in the previous year", () => {
    // Simulate a time zone west of UTC even on a UTC test runner.
    jest.spyOn(Date.prototype, "getFullYear").mockReturnValue(2025);
    jest.spyOn(Date.prototype, "getMonth").mockReturnValue(11);
    jest.spyOn(Date.prototype, "getDate").mockReturnValue(31);
    render(<DateInput value="2026-01-01T00:00:00.000Z" onChange={jest.fn()} />);
    expect(screen.getByRole("textbox")).toHaveValue("2026-01-01");
});

it("round-trips the selected date through midnight UTC and clears it", () => {
    const onChange = jest.fn();
    const { rerender } = render(<DateInput value="2026-03-15" onChange={onChange} />);
    const input = screen.getByRole("textbox");
    expect(input).toHaveValue("2026-03-15");

    fireEvent.change(input, { target: { value: "2026-03-18" } });
    expect(onChange).toHaveBeenCalledWith("2026-03-18T00:00:00.000Z");
    rerender(<DateInput value={onChange.mock.calls[0][0]} onChange={onChange} />);
    expect(input).toHaveValue("2026-03-18");

    fireEvent.change(input, { target: { value: "" } });
    expect(onChange).toHaveBeenLastCalledWith("");
});

it.each([
    ["2026-03-18T00:00:00+09:00", "2026-03-18"],
    ["2026-12-31T23:30:00-08:00", "2026-12-31"],
    ["2026-03-18T00:00:00", "2026-03-18"],
    ["2026-03-18Tinvalid", ""],
])("displays the written calendar date for %s", (value, expected) => {
    render(<DateInput value={value} onChange={jest.fn()} />);
    expect(screen.getByRole("textbox")).toHaveValue(expected);
});
