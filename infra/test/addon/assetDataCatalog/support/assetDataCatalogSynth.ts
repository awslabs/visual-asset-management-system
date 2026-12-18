/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset Data Catalog helpers for the T1 synth harness (test/support/templateSynth.ts): a config
 * hybrid that turns the add-on on in any shipped template (the commercial template ships it on, the
 * GovCloud and EU Sovereign templates off), and a synth wrapper that composes a further mutation with it.
 */

import { SynthResult, TemplateName, synthTemplate } from "../../../support/templateSynth";

/** Turns the add-on on and leaves every other setting of the template as shipped. */
export function enableAssetDataCatalog(c: any): void {
    c.app.addons.useAssetDataCatalog.enabled = true;
}

/** Turns the add-on off, for the control cells. */
export function disableAssetDataCatalog(c: any): void {
    c.app.addons.useAssetDataCatalog.enabled = false;
}

/**
 * Synthesizes `name` with the add-on on. A further `mutate` runs after the hybrid and needs its own
 * `mutateKey`, so two mutations never share a cache entry.
 */
export function assetDataCatalogSynth(
    name: TemplateName,
    opts: { mutate?: (c: any) => void; mutateKey?: string } = {}
): SynthResult {
    if (opts.mutate && !opts.mutateKey) {
        throw new Error("assetDataCatalogSynth(): pass mutateKey alongside mutate");
    }
    return synthTemplate(name, {
        mutate: (c: any) => {
            enableAssetDataCatalog(c);
            opts.mutate?.(c);
        },
        mutateKey: `assetDataCatalog${opts.mutateKey ? `::${opts.mutateKey}` : ""}`,
    });
}
