/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Look-and-feel assertions for VAMS surfaces: computed type, spacing, overflow, overlap, focus and an
 * axe scan, checked against the scales of the design spec
 * (planning/feature-1528-upload-sessions-resume/specs/2026-12-23-transfers-design-spec.md), which were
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
    title: { fontSize: "20px", lineHeight: "28px", fontWeight: "600" },
    body: { fontSize: "14px", lineHeight: "20px", fontWeight: "400" },
    rowTitle: { fontSize: "14px", lineHeight: "20px", fontWeight: "600" },
    button: { fontSize: "14px", lineHeight: "20px", fontWeight: "700" },
    pill: { fontSize: "14px", lineHeight: "20px", fontWeight: "500" },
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

/** An axe scan of the element: no serious or critical violation. */
export async function expectNoSeriousA11yViolations(page: Page, selector: string): Promise<void> {
    const result = await new AxeBuilder({ page }).include(selector).analyze();
    const bad = result.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
    expect(
        bad.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`),
        "axe serious or critical violations"
    ).toEqual([]);
}
