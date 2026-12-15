/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog add-on adds no source to the web Content Security Policy. Its viewers (the
 * Parquet Table, Time-Series Chart and Image Set viewers) read presigned S3 URLs, which the policy
 * already admits through the partition wildcard of the S3 DNS suffix. The whole policy is compared,
 * with the add-on on and off, in each partition, through the same `generateContentSecurityPolicy`
 * call the core CSP test makes; no synthesis is needed.
 */

import * as Config from "../../../config/config";
import { SetConfig } from "../../../lib/helper/service-helper";
import { generateContentSecurityPolicy } from "../../../lib/helper/security";
import { buildTemplateConfig, TemplateName } from "../../support/templateSynth";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

const API_HOST = "abcdefghij.execute-api.us-gov-west-1.amazonaws.com";
const ALB_ATTRIBUTE_CAP_BYTES = 1024;

function policy(name: TemplateName, mutate?: (c: Config.Config) => void): string {
    const config = buildTemplateConfig(name, mutate);
    SetConfig(config);
    return generateContentSecurityPolicy(
        {} as Parameters<typeof generateContentSecurityPolicy>[0],
        "",
        API_HOST,
        config
    );
}

describe("Asset Data Catalog add-on: web Content Security Policy", () => {
    it.each(["commercial", "govcloud", "eusovereign"] as TemplateName[])(
        "%s: the add-on leaves the policy unchanged",
        (name) => {
            expect(policy(name, enableAssetDataCatalog)).toBe(policy(name));
        }
    );

    it.each(["commercial", "govcloud", "eusovereign"] as TemplateName[])(
        "%s: the add-on adds no 'unsafe-eval' and no wildcard host of its own",
        (name) => {
            const on = policy(name, enableAssetDataCatalog);
            const off = policy(name);
            expect(on.includes("'unsafe-eval'")).toBe(off.includes("'unsafe-eval'"));
            expect(on.match(/https:\/\/\*\./g)?.length).toBe(off.match(/https:\/\/\*\./g)?.length);
        }
    );

    it.each(["govcloud", "eusovereign"] as TemplateName[])(
        "%s: the policy with the add-on stays under the 1 KB ALB listener-attribute cap",
        (name) => {
            const bytes = Buffer.byteLength(policy(name, enableAssetDataCatalog), "utf8");
            expect(bytes).toBeLessThan(ALB_ATTRIBUTE_CAP_BYTES);
        }
    );

    it("control: an add-on that adds a CSP source changes the policy", () => {
        const physna = policy("commercial", (c) => {
            c.app.addons.usePhysnaSync.enabled = true;
        });
        expect(physna).not.toBe(policy("commercial"));
        expect(physna).toContain("https://app-api.physna.com");
    });
});
