/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React from "react";
import { act, render, screen } from "@testing-library/react";
import { createPlayheadClock, formatEpochNs } from "./playheadClock";
import { PlayheadProvider, usePlayhead, usePlayheadState } from "./playheadContext";

const SECOND = 1_000_000_000n;
const range = { start: 1_766_000_000n * SECOND, end: 1_766_000_010n * SECOND };

function Follower(): JSX.Element {
    const state = usePlayheadState();
    return <p data-testid="follower">{state ? formatEpochNs(state.time) : "no clock"}</p>;
}

/** A viewer written without the contract: it never calls the hooks. */
function IgnoringViewer(): JSX.Element {
    return <p data-testid="ignoring">rendered</p>;
}

describe("playhead context", () => {
    it("gives no clock outside a host, so a viewer without a host behaves as before", () => {
        let seen: unknown = "unset";
        function Probe(): JSX.Element {
            seen = usePlayhead();
            return <Follower />;
        }
        render(<Probe />);
        expect(seen).toBeNull();
        expect(screen.getByTestId("follower").textContent).toBe("no clock");
    });

    it("renders a viewer that ignores the contract unchanged inside a host", () => {
        render(
            <PlayheadProvider options={{ initialRange: range }}>
                <IgnoringViewer />
            </PlayheadProvider>
        );
        expect(screen.getByTestId("ignoring").textContent).toBe("rendered");
    });

    it("lets two panes follow one clock", () => {
        const clock = createPlayheadClock({ initialRange: range });
        render(
            <PlayheadProvider clock={clock}>
                <Follower />
                <span data-testid="second">
                    <Follower />
                </span>
            </PlayheadProvider>
        );
        act(() => clock.seek(range.start + 3n * SECOND));
        const texts = screen.getAllByTestId("follower").map((el) => el.textContent);
        expect(texts).toEqual([
            formatEpochNs(range.start + 3n * SECOND),
            formatEpochNs(range.start + 3n * SECOND),
        ]);
    });

    it("disposes a clock it made and leaves a host's clock alone", () => {
        const hostClock = createPlayheadClock({ initialRange: range });
        const listener = jest.fn();
        hostClock.subscribe(listener);
        const { unmount } = render(
            <PlayheadProvider clock={hostClock}>
                <Follower />
            </PlayheadProvider>
        );
        unmount();
        hostClock.seek(range.start + SECOND);
        expect(listener).toHaveBeenCalledTimes(1);
    });
});
