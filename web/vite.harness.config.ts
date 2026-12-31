/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import path from "path";
import { defineConfig, mergeConfig, type Plugin } from "vite";
import base from "./vite.config";

/**
 * Vite config of the Playwright harness pages (`e2e/harness/*.html`, run by
 * `playwright.harness.config.ts`). It is the app's config plus one plugin: every import of
 * `src/services/apiClient.ts` is answered by `e2e/harness/stubs/apiClient.ts`, whose calls go to the
 * spec (`window.__harness.api`), so a page that fetches (the Transfers page, the asset page) renders
 * with no sign-in and no deployment. The real module stays reachable as `apiClient.ts?real`.
 * Never used by `vite build`.
 */
const STUB = path.resolve(__dirname, "e2e/harness/stubs/apiClient.ts");

function harnessApiStub(): Plugin {
    return {
        name: "harness-api-client-stub",
        enforce: "pre",
        async resolveId(source, importer, options) {
            if (!importer || importer === STUB || !/apiClient(\.ts)?$/.test(source)) return null;
            const resolved = await this.resolve(source, importer, { ...options, skipSelf: true });
            if (
                resolved &&
                resolved.id.replace(/\\/g, "/").endsWith("/src/services/apiClient.ts")
            ) {
                return STUB;
            }
            return null;
        },
    };
}

export default mergeConfig(base, defineConfig({ plugins: [harnessApiStub()] }));
