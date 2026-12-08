/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import { nodePolyfills } from "vite-plugin-node-polyfills";
import fs from "fs";

/**
 * Vite plugin to allow JSX syntax in .js files.
 * CRA allowed this but Vite/Rollup does not by default.
 * This plugin intercepts .js file loads in src/ and appends ?jsx to tell
 * esbuild to treat them as JSX.
 */
function jsxInJs(): Plugin {
    return {
        name: "jsx-in-js",
        enforce: "pre",
        async load(id) {
            // Only process .js files inside src/
            if (!id.endsWith(".js") || !id.replace(/\\/g, "/").includes("/src/")) {
                return null;
            }
            const code = await fs.promises.readFile(id, "utf-8");
            return {
                code,
                map: null,
            };
        },
        async transform(code, id) {
            if (!id.endsWith(".js") || !id.replace(/\\/g, "/").includes("/src/")) {
                return null;
            }
            // Use esbuild to transform .js files containing JSX and/or TypeScript
            const { transform } = await import("esbuild");
            const result = await transform(code, {
                loader: "tsx",
                jsx: "automatic",
                sourcefile: id,
                sourcemap: "inline",
            });
            return {
                code: result.code,
                map: result.map || null,
            };
        },
    };
}

export default defineConfig({
    plugins: [
        jsxInJs(),
        react(),
        nodePolyfills({
            include: ["buffer", "process", "stream"],
            globals: { Buffer: true, process: true },
        }),
    ],
    optimizeDeps: {
        // Vite 8 pre-bundles dependencies with Rolldown; `optimizeDeps.esbuildOptions` is deprecated
        // and its `target` is not carried over, so the target is set on the Rolldown transform.
        rolldownOptions: {
            transform: {
                // es2022 is required for native class-field syntax. Anything
                // lower lowers class fields to a `__publicField`-style
                // helper that does not always get injected into pre-bundled ESM
                // deps — and the bug is invisible until those deps' worker
                // bundles execute, which happens deep inside maplibre-gl when
                // setData/addLayer/etc. fire. Browser support for class fields
                // is universal across our prod target (>0.2%, not dead).
                target: "es2022",
            },
        },
        // Only scan the app entry point — prevents Vite from scanning viewer plugin HTML files
        // in customInstalls/ and public/viewers/ directories
        entries: ["index.html"],
        include: ["maplibre-gl"],
        exclude: ["maplibre-gl-js-amplify"],
    },
    server: {
        port: 3001,
        headers: {
            // COOP/COEP headers for SharedArrayBuffer support in local development.
            // These headers enable cross-origin isolation required by WASM-based viewer
            // plugins. In production, the COI service worker handles this, but during
            // local dev the service worker may not be active on the very first page load.
            "Cross-Origin-Embedder-Policy": "credentialless",
            "Cross-Origin-Opener-Policy": "same-origin",
        },
    },
    build: {
        outDir: "dist",
        // No source maps in the production bundle. The built output is published to the web app
        // bucket, which serves anonymous reads through both distributions (CloudFront and ALB), so
        // a `.map` emitted beside a chunk exposes the original TypeScript to anyone who can load
        // the page. Pass `--sourcemap` to `vite build` when a debuggable build is wanted locally.
        sourcemap: false,
        target: "es2022",
        chunkSizeWarningLimit: 1500, // Large third-party libs: maplibre-gl (~1MB), pdf.worker (~1MB), jodit (~870KB)
        rollupOptions: {
            // Stub out @aws-amplify/geo — it's a transitive dep from
            // @aws-amplify/ui-react v5's maplibre-gl-js-amplify that
            // doesn't exist in Amplify v6. VAMS doesn't use Amplify Geo.
            external: ["@aws-amplify/geo"],
            output: {
                // Every file under `assets/` is content-hashed and is uploaded as immutable, while
                // `.mjs` files need an upload of their own to carry a JavaScript Content-Type (see
                // ES_MODULE_CONTENT_TYPE in infra/lib/helper/webAppDeployment.ts). Emitting `.mjs`
                // assets — the pdf.js worker — as `.js` keeps the two upload sets disjoint.
                assetFileNames: (assetInfo) => {
                    const name = assetInfo.names?.[0] ?? assetInfo.name ?? "";
                    return name.endsWith(".mjs")
                        ? "assets/[name]-[hash].js"
                        : "assets/[name]-[hash][extname]";
                },
            },
        },
    },
    define: {
        global: "globalThis",
    },
    css: {
        preprocessorOptions: {
            scss: {},
        },
    },
});
