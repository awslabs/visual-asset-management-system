/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type React from "react";
import {
    colorBackgroundContainerContent,
    colorBackgroundInputDefault,
    colorBorderDividerDefault,
    colorBorderInputDefault,
    colorChartsPaletteCategorical1,
    colorTextBodyDefault,
} from "@cloudscape-design/design-tokens";

/**
 * The chart's colours come from the Cloudscape design tokens, so the text, grid and plot meet the
 * contrast the design system sets in the light and the dark theme, and follow the theme when it
 * changes. The viewer paints its own opaque surface: the striped viewer background behind it is not
 * a place to draw text.
 */
export const CHART_TOKENS = {
    surface: colorBackgroundContainerContent,
    text: colorTextBodyDefault,
    grid: colorBorderDividerDefault,
    line: colorChartsPaletteCategorical1,
    inputBackground: colorBackgroundInputDefault,
    inputBorder: colorBorderInputDefault,
} as const;

const COLOUR = /^(#|rgb|hsl)/i;

/** The fallback colour inside a `var(--name, #fallback)` token value. */
function fallbackOf(token: string): string | undefined {
    const match = /,\s*([^)]+)\)\s*$/.exec(token);
    return match?.[1]?.trim();
}

/**
 * A token as a colour a canvas can draw with. A canvas cannot read a CSS variable, so the token is
 * resolved through the page's computed style under `element` (which follows the active theme); where
 * the style cannot resolve it, the token's own fallback colour is used.
 */
export function resolveColor(token: string, element: HTMLElement): string {
    const probe = document.createElement("span");
    probe.style.color = token;
    probe.style.display = "none";
    element.appendChild(probe);
    try {
        const computed = window.getComputedStyle(probe).color;
        if (computed && COLOUR.test(computed)) return computed;
    } finally {
        probe.remove();
    }
    return fallbackOf(token) ?? token;
}

export const CHART_SURFACE_STYLE: React.CSSProperties = {
    background: CHART_TOKENS.surface,
    color: CHART_TOKENS.text,
};

/** The row of pickers above a plot: wraps, never clipped, on the chart's own surface. */
export const CHART_CONTROLS_STYLE: React.CSSProperties = {
    ...CHART_SURFACE_STYLE,
    flex: "none",
    display: "flex",
    flexWrap: "wrap",
    alignItems: "center",
    gap: "8px 16px",
    padding: "8px 12px",
    lineHeight: 1.5,
    boxSizing: "border-box",
};

export const CHART_SELECT_STYLE: React.CSSProperties = {
    marginLeft: "6px",
    padding: "2px 6px",
    minHeight: "28px",
    color: CHART_TOKENS.text,
    background: CHART_TOKENS.inputBackground,
    border: `1px solid ${CHART_TOKENS.inputBorder}`,
    borderRadius: "4px",
};
