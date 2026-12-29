/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look-and-feel assertions for VAMS surfaces: computed type, spacing, overflow, overlap, focus and an
 * axe scan, checked against the transfers design scales (`TYPE` and `SPACING` below), which were
 * measured from the orchestration module. A surface that drifts from the scale fails here.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, Locator, Page } from "@playwright/test";

export interface TextScale {
    fontSize: string;
    lineHeight: string;
    fontWeight: string;
}

/** Type scale (size / line height / weight). */
export const TYPE = {
    /** The panel's heading. A page title is `pageTitle`. */
    title: { fontSize: "20px", lineHeight: "28px", fontWeight: "600" },
    /** The H1 of a page (Transfers, Executions, Pipelines, Workflows and Databases all measure this). */
    pageTitle: { fontSize: "24px", lineHeight: "30px", fontWeight: "700" },
    body: { fontSize: "14px", lineHeight: "20px", fontWeight: "400" },
    rowTitle: { fontSize: "14px", lineHeight: "20px", fontWeight: "600" },
    button: { fontSize: "14px", lineHeight: "20px", fontWeight: "700" },
    pill: { fontSize: "14px", lineHeight: "20px", fontWeight: "500" },
    pillSm: { fontSize: "12px", lineHeight: "16px", fontWeight: "500" },
    groupHeader: { fontSize: "12px", lineHeight: "16px", fontWeight: "600" },
    caption: { fontSize: "12px", lineHeight: "16px", fontWeight: "400" },
} as const satisfies Record<string, TextScale>;

/** The spacing scale in px. */
export const SPACING = [0, 2, 4, 6, 8, 10, 12, 16, 20, 24] as const;

export async function expectTextScale(locator: Locator, scale: TextScale): Promise<void> {
    const actual = await locator.evaluate((el) => {
        const cs = getComputedStyle(el);
        return { fontSize: cs.fontSize, lineHeight: cs.lineHeight, fontWeight: cs.fontWeight };
    });
    expect(actual).toEqual(scale);
}

export async function computed(locator: Locator, props: string[]): Promise<Record<string, string>> {
    return locator.evaluate((el, names) => {
        const cs = getComputedStyle(el) as unknown as Record<string, string>;
        return Object.fromEntries(names.map((name) => [name, cs[name]]));
    }, props);
}

/** Padding, margin and gap of an element are all on the spacing scale. */
export async function expectOnSpacingScale(locator: Locator, label: string): Promise<void> {
    const values = await computed(locator, [
        "paddingTop",
        "paddingRight",
        "paddingBottom",
        "paddingLeft",
        "marginTop",
        "marginBottom",
        "rowGap",
        "columnGap",
    ]);
    for (const [name, raw] of Object.entries(values)) {
        if (raw === "normal") continue;
        const px = parseFloat(raw);
        expect(
            (SPACING as readonly number[]).includes(px),
            `${label}: ${name} is ${raw}, not on the spacing scale ${SPACING.join("/")}`
        ).toBe(true);
    }
}

/** No horizontal scroll on the page, and none inside the element. */
export async function expectNoHorizontalOverflow(page: Page, inside?: Locator): Promise<void> {
    const page_ = await page.evaluate(
        () => document.documentElement.scrollWidth - document.documentElement.clientWidth
    );
    expect(page_, "the page scrolls horizontally").toBeLessThanOrEqual(0);
    if (inside) {
        const over = await inside.evaluate((el) => el.scrollWidth - el.clientWidth);
        expect(over, "the element scrolls horizontally").toBeLessThanOrEqual(0);
    }
}

/** Visible text is not clipped without a tooltip: a truncated element carries a title. */
export async function expectClippedTextHasTitle(root: Locator): Promise<void> {
    const offenders = await root.evaluate((el) => {
        const bad: string[] = [];
        el.querySelectorAll<HTMLElement>("*").forEach((node) => {
            if (
                node.scrollWidth > node.clientWidth + 1 &&
                getComputedStyle(node).overflowX !== "visible"
            ) {
                if (!node.getAttribute("title") && !node.closest("[title]")) {
                    bad.push(node.textContent?.slice(0, 40) ?? "");
                }
            }
        });
        return bad;
    });
    expect(offenders, "clipped text without a tooltip").toEqual([]);
}

/** No two sibling boxes of the list overlap. */
export async function expectNoOverlap(items: Locator): Promise<void> {
    const boxes = await items.evaluateAll((els) =>
        els.map((el) => {
            const r = el.getBoundingClientRect();
            return { top: r.top, bottom: r.bottom, left: r.left, right: r.right };
        })
    );
    for (let i = 0; i < boxes.length; i++) {
        for (let j = i + 1; j < boxes.length; j++) {
            const a = boxes[i];
            const b = boxes[j];
            const overlap =
                a.left < b.right - 0.5 &&
                b.left < a.right - 0.5 &&
                a.top < b.bottom - 0.5 &&
                b.top < a.bottom - 0.5;
            expect(overlap, `boxes ${i} and ${j} overlap`).toBe(false);
        }
    }
}

/** The control shows a focus indicator (outline or ring shadow) once focused by keyboard. */
export async function expectVisibleFocus(page: Page, control: Locator): Promise<void> {
    await control.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    const style = await control.evaluate((el) => {
        const cs = getComputedStyle(el);
        return {
            outline: cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0,
            shadow: cs.boxShadow !== "none",
        };
    });
    expect(style.outline || style.shadow, "no visible focus indicator").toBe(true);
}

/** The element's box height is within [min, max] px. */
export async function expectHeightBetween(
    locator: Locator,
    min: number,
    max: number,
    label: string
) {
    const box = (await locator.boundingBox())!;
    expect(box.height, `${label} is ${box.height}px high`).toBeGreaterThanOrEqual(min);
    expect(box.height, `${label} is ${box.height}px high`).toBeLessThanOrEqual(max);
}

/** The control is at least `size` px wide and high (a touch and pointer target). */
export async function expectTargetSize(locator: Locator, size: number, label: string) {
    const box = (await locator.boundingBox())!;
    expect(
        Math.min(box.width, box.height),
        `${label} target is ${box.width}x${box.height}`
    ).toBeGreaterThanOrEqual(size);
}

/** The text sits on one line: its box is no taller than one line of its own line height. */
export async function expectSingleLine(locator: Locator, label: string) {
    const fits = await locator.evaluate((el) => {
        const cs = getComputedStyle(el);
        const line = parseFloat(cs.lineHeight);
        const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
        return el.getBoundingClientRect().height <= line + pad + 1;
    });
    expect(fits, `${label} wraps onto a second line`).toBe(true);
}

/** WCAG contrast ratio of the element's text over its own background blended onto `under`. */
export async function contrastRatio(locator: Locator, under: Locator): Promise<number> {
    return locator.evaluate((el, underSelectorHandle) => {
        const parse = (value: string): [number, number, number, number] => {
            const m = value.match(/[\d.]+/g)!.map(Number);
            return [m[0], m[1], m[2], m.length > 3 ? m[3] : 1];
        };
        const lum = ([r, g, b]: number[]) => {
            const f = (c: number) => {
                const s = c / 255;
                return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
            };
            return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
        };
        const base = parse(getComputedStyle(underSelectorHandle as Element).backgroundColor);
        const bg = parse(getComputedStyle(el).backgroundColor);
        const a = bg[3];
        const blended = [0, 1, 2].map((i) => bg[i] * a + base[i] * (1 - a));
        const fg = parse(getComputedStyle(el).color);
        const l1 = lum(fg);
        const l2 = lum(blended);
        return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
    }, await under.elementHandle());
}

/**
 * An axe scan of the element: no serious or critical violation.
 *
 * Firefox runs axe in legacy mode. The default mode runs axe in every frame of the page and then opens a
 * blank second page to merge the partial results; on the deployed app that crashed Firefox's page (a
 * large document with the viewer frames, then a merge of its results in a new tab). Legacy mode runs
 * one `axe.run` in the page, which is what these scans need: they are scoped to the transfers surfaces,
 * which hold no frame. Chromium keeps the default mode.
 */
export async function expectNoSeriousA11yViolations(page: Page, selector: string): Promise<void> {
    const builder = new AxeBuilder({ page }).include(selector);
    if (page.context().browser()?.browserType().name() === "firefox") builder.setLegacyMode(true);
    const result = await builder.analyze();
    const bad = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(
        bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`),
        "axe serious or critical violations"
    ).toEqual([]);
}

/**
 * The page background reaches the bottom of the window: walking up from the element under the bottom
 * edge to the first painted background gives the shell's own colour, at the middle and at the right edge.
 * A darker body colour showing below a short page fails this.
 */
export async function expectNoBackgroundSeam(page: Page, shellTestId: string): Promise<void> {
    const result = await page.evaluate((id) => {
        const paint = (el: Element | null) => {
            for (let node = el; node; node = node.parentElement) {
                const bg = getComputedStyle(node).backgroundColor;
                if (bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent") return bg;
            }
            return "none";
        };
        const shell = document.querySelector(`[data-testid="${id}"]`)!;
        // Sample just above the app's footer bar when there is one: on the real app the last
        // pixels of the window are the footer, not the page surface.
        const footer = document.querySelector("footer") as HTMLElement | null;
        // A page taller than the window has its footer below the fold; a point below the window has no
        // element, so the point is kept inside the window.
        const y =
            Math.min(
                footer ? footer.getBoundingClientRect().top : window.innerHeight,
                window.innerHeight
            ) - 2;
        return {
            shell: paint(shell),
            edge: paint(document.elementFromPoint(window.innerWidth - 8, y)),
            middle: paint(document.elementFromPoint(window.innerWidth / 2, y)),
        };
    }, shellTestId);
    expect(result.edge, "background at the bottom right").toBe(result.shell);
    expect(result.middle, "background at the bottom middle").toBe(result.shell);
}
