/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { defineConfig, devices } from "@playwright/test";

/**
 * The look-and-feel and functional run of the Transfers panel (#1528). It needs no deployment and no
 * sign-in: it starts the Vite dev server and drives the harness page `e2e/harness/transfers.html`,
 * which mounts the real panel and engine over an in-memory session server.
 *
 *   npx playwright test -c playwright.harness.config.ts
 *
 * `E2E_HARNESS_PORT` picks the port (default 3011). Screenshots go to `E2E_SHOT_DIR` when it is set.
 */
const PORT = Number(process.env.E2E_HARNESS_PORT || 3011);

export default defineConfig({
    testDir: "./e2e",
    testMatch: /\.lookandfeel\.spec\.ts$/,
    fullyParallel: false,
    forbidOnly: !!process.env.CI,
    retries: 0,
    workers: 1,
    reporter: [["list"]],
    timeout: 60_000,
    expect: { timeout: 10_000 },
    use: { baseURL: `http://localhost:${PORT}`, actionTimeout: 10_000 },
    webServer: {
        command: `npx vite --config vite.harness.config.ts --port ${PORT} --strictPort`,
        url: `http://localhost:${PORT}/e2e/harness/transfers.html`,
        reuseExistingServer: true,
        timeout: 120_000,
    },
    projects: [
        { name: "chromium", use: { ...devices["Desktop Chrome"] } },
        { name: "firefox", use: { ...devices["Desktop Firefox"] } },
        { name: "webkit", use: { ...devices["Desktop Safari"] } },
    ],
});
