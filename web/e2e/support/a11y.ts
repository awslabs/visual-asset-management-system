/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Page } from "@playwright/test";
import { createRequire } from "module";

/**
 * axe-core scan of the current page. Returns the serious and critical violations (rule id, impact,
 * the first targets), so a spec asserts the list is empty. `@axe-core/playwright` is resolved from
 * `E2E_AXE_DIR` (a directory holding it in node_modules) or the web package; the caller skips the
 * case with a reason when neither has it.
 */
export function axeAvailable(): boolean {
    return loadAxe() !== null;
}

function loadAxe(): any | null {
    const dirs = [process.env.E2E_AXE_DIR, process.cwd()].filter(Boolean) as string[];
    for (const dir of dirs) {
        try {
            const req = createRequire(`${dir.replace(/\/$/, "")}/package.json`);
            return req("@axe-core/playwright");
        } catch {
            /* try the next directory */
        }
    }
    return null;
}

export async function seriousAxeViolations(
    page: Page,
    include?: string
): Promise<{ id: string; impact: string; nodes: string[] }[]> {
    const mod = loadAxe();
    if (!mod) throw new Error("@axe-core/playwright is not installed");
    const AxeBuilder = mod.default ?? mod.AxeBuilder ?? mod;
    let builder = new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]);
    if (include) builder = builder.include(include);
    const results = await builder.analyze();
    return results.violations
        .filter((v: any) => v.impact === "serious" || v.impact === "critical")
        .map((v: any) => ({
            id: v.id,
            impact: v.impact,
            nodes: v.nodes.slice(0, 3).map((n: any) => n.target.join(" ")),
        }));
}
