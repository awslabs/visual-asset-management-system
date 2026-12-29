/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
    createPlayheadClock,
    type PlayheadClock,
    type PlayheadClockOptions,
    type PlayheadState,
} from "./playheadClock";

/**
 * The clock of the page a viewer sits on, or null when the page has none. A viewer that does not
 * call `usePlayhead` never sees it, so a page without a host and a viewer without the contract
 * both work as before.
 */
const PlayheadContext = createContext<PlayheadClock | null>(null);

export interface PlayheadProviderProps {
    /** A clock the host made; when absent the provider makes and disposes its own. */
    clock?: PlayheadClock;
    options?: PlayheadClockOptions;
    children?: React.ReactNode;
}

export function PlayheadProvider({ clock, options, children }: PlayheadProviderProps): JSX.Element {
    const optionsRef = useRef(options);
    const own = useMemo(() => (clock ? null : createPlayheadClock(optionsRef.current)), [clock]);
    useEffect(
        () => () => {
            own?.dispose();
        },
        [own]
    );
    return <PlayheadContext.Provider value={clock ?? own}>{children}</PlayheadContext.Provider>;
}

/** The page's clock, or null. */
export function usePlayhead(): PlayheadClock | null {
    return useContext(PlayheadContext);
}

/** The clock's state, re-rendering on every change; null when there is no clock. */
export function usePlayheadState(clock?: PlayheadClock | null): PlayheadState | null {
    const fromContext = useContext(PlayheadContext);
    const source = clock === undefined ? fromContext : clock;
    const [state, setState] = useState<PlayheadState | null>(source ? source.getState() : null);
    useEffect(() => {
        if (!source) {
            setState(null);
            return undefined;
        }
        setState(source.getState());
        return source.subscribe((next) => setState(next));
    }, [source]);
    return state;
}
