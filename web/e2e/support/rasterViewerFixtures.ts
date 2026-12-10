/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** Helper for the GeoTIFF Map Viewer layout spec: reads pixels of a screenshot in the live app. */

import { Page } from "@playwright/test";

/**
 * The largest share of a frame's pixels that may match the backdrop's stripe colours. A backdrop that
 * shows through is a band at least one pixel wide along an edge (0.1% or more of the frame), while a
 * real photograph holds the odd pixel near those colours (well under 0.01%).
 */
export const STRIPE_SHARE_LIMIT = 0.0003;

/**
 * The share of a PNG screenshot's pixels that are one of the two stripe colours of the visualizer
 * frame's backdrop (`.visualizer-container`: #606dbc and #465298). A viewer that fills its frame and
 * paints its own background shows next to none, but content such as an aerial photograph can hold a
 * stray pixel of either colour, so the check is a share (STRIPE_SHARE_LIMIT), not zero pixels.
 */
export async function stripeShare(page: Page, png: Buffer): Promise<number> {
    return page.evaluate(async (b64: string) => {
        const bin = atob(b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const bmp = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
        const canvas = new OffscreenCanvas(bmp.width, bmp.height);
        const ctx = canvas.getContext("2d")!;
        ctx.drawImage(bmp, 0, 0);
        const d = ctx.getImageData(0, 0, bmp.width, bmp.height).data;
        const near = (i: number, r: number, g: number, b: number) =>
            Math.abs(d[i] - r) < 4 && Math.abs(d[i + 1] - g) < 4 && Math.abs(d[i + 2] - b) < 4;
        let n = 0;
        for (let i = 0; i < d.length; i += 4) {
            if (near(i, 0x60, 0x6d, 0xbc) || near(i, 0x46, 0x52, 0x98)) n++;
        }
        return n / (d.length / 4);
    }, png.toString("base64"));
}
