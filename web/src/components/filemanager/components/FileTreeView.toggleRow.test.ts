/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file tree's toggle row ("Show archived files", "Filter for non-included") wraps in a narrow
 * panel instead of clipping the first label (#2117). jsdom does no layout, so this pins the rule
 * itself; the live check is the 390 px Playwright case.
 */

import { readFileSync } from "fs";
import { join } from "path";

const css = readFileSync(join(__dirname, "FileTreeView.css"), "utf8");
const rule = (selector: string) => {
    const match = css.match(new RegExp(`${selector.replace(".", "\\.")}\\s*\\{([^}]*)\\}`));
    return match ? match[1] : "";
};

describe("file tree toggle row", () => {
    it("wraps its toggles", () => {
        expect(rule(".toggle-row")).toMatch(/flex-wrap:\s*wrap/);
    });
});
