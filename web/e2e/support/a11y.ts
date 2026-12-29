/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

/**
 * axe-core scan of the current page. Returns the serious and critical violations (rule id, impact,
 * the first targets), so a spec asserts the list is empty. `@axe-core/playwright` is a web
 * devDependency, so the scan runs wherever the web dependencies are installed.
 */
export async function seriousAxeViolations(
    page: Page,
    include?: string
): Promise<{ id: string; impact: string; nodes: string[] }[]> {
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
