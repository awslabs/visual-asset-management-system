/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Stacking order of what a viewer draws over its scene, lowest first. A viewer with a side panel
 * takes the z-index of each element it positions over the scene from here, by what the element is,
 * and writes no number of its own: two elements given the same value are stacked by document order.
 *
 * DynamicViewer mounts every viewer inside `.visualizer-container-canvases`, whose transform makes it
 * a stacking context and the containing block of a panel's `position: fixed`. These values therefore
 * order one viewer's own elements against each other only. They cannot lift a viewer above the
 * application header, toasts or Cloudscape modals, and the host's wide and fullscreen controls
 * (`.visualizer-footer`, painted after that container) stay above the whole viewer.
 *
 * The canvas is not positioned and stays below every layer. The layers are 10 apart, so an element
 * that must sit between two of them takes a value in between. A panel is a stacking context of its
 * own, so a menu inside it is ordered within the panel and does not use this scale.
 */
export const VIEWER_LAYER = {
    /** Read-only boxes over the scene: the viewer name, the controls hint and the scene stats */
    info: 1000,
    /**
     * What the user works in: the side panel (its tabs, buttons, scene tree and resize handle, and the
     * menus opened inside it) and the button that shows the panel again after it is hidden
     */
    panel: 1010,
    /** Dismissible notices across the top of the viewer, such as files that failed to load */
    notice: 1020,
    /** A cover over the whole viewer: the loading spinner and a message that replaces the scene */
    cover: 1030,
} as const;

export type ViewerLayer = keyof typeof VIEWER_LAYER;

/**
 * Bottom offset of a viewer's fixed side panel (#1163). The panel keeps its 20px margin and adds the
 * room the host's wide and fullscreen buttons (`.visualizer-footer`) need, which is 0 unless the
 * viewer container is narrow: `styles/index.scss` sets `--vams-viewer-footer-reserve` on
 * `.visualizer-container-canvases` below 480px, where the panel would otherwise reach the buttons.
 * A new viewer panel uses this value for `bottom` and gets the same behaviour.
 */
export const PANEL_BOTTOM = "calc(20px + var(--vams-viewer-footer-reserve, 0px))";

/**
 * Height the host's wide and fullscreen buttons take in the bottom-right corner of the viewer
 * (`.visualizer-footer` in `styles/index.scss`: 15px from the bottom, 34px high, 5px of padding above
 * and below, so its top edge is 59px up). The footer has that geometry in the normal, wide and
 * fullscreen modes and at every container width.
 */
export const HOST_FOOTER_TOP_PX = 59;

/**
 * Bottom offset of a box a viewer anchors in the bottom-right corner (#2344). The host's buttons sit
 * in that corner above the whole viewer, so a box at a plain `bottom: 10px` is drawn under them.
 * `aboveHostFooter(gap)` places the box `gap` pixels above the buttons' top edge; boxes stacked in
 * that corner keep their own steps by passing the offset they would have from the bottom edge. A
 * viewer never writes a literal `bottom` for a box on the right side.
 */
export const aboveHostFooter = (gap: number): string => `${HOST_FOOTER_TOP_PX + gap}px`;

/**
 * How far in from the viewer's right edge the host's wide and fullscreen buttons reach (15px from the
 * edge, 10px of padding on each side and two 24px buttons with 10px between them).
 */
export const HOST_FOOTER_REACH_PX = 93;

/**
 * Max width of a box anchored in the bottom-left corner at `leftInset` pixels from the left edge, so its
 * right end stays clear of the host's buttons (`gap` pixels) at any viewer width (#2476). A viewer never
 * gives a bottom-left box a width that can reach the footer's corner.
 */
export const clearOfHostFooter = (preferredPx: number, leftInset: number, gap = 8): string =>
    `min(${preferredPx}px, calc(100% - ${leftInset + HOST_FOOTER_REACH_PX + gap}px))`;
