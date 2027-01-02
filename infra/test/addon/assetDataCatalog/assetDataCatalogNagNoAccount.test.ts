/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * CDK Nag over the Asset Data Catalog add-on in a synth that has no account.
 *
 * A `cdk synth` with no `env.account` renders `Stack.formatArn` ARNs with `<AWS::AccountId>` and
 * `IAMArn(...)` ARNs with an empty account field, and a scoped IAM5 `appliesTo` regex that expects an
 * account id then matches nothing and stops the synth. The synth is the widest add-on cell (the Fargate
 * extractor and the global VPC) with the account removed.
 */

import { SynthResult, synthTemplate } from "../../support/templateSynth";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(600_000);

const ADDON_PATH = /\/AddonBuilder\/AssetDataCatalogBuilderNestedStack\//;

const noAccountSynth = (): SynthResult =>
    synthTemplate("commercial", {
        mutate: (c: any) => {
            enableAssetDataCatalog(c);
            c.app.useGlobalVpc.enabled = true;
            c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
            delete c.env.account;
        },
        mutateKey: "assetDataCatalogNagNoAccount",
        nag: true,
    });

describe("CDK Nag over the Asset Data Catalog add-on in a synth with no account", () => {
    test("[control] the Glue table wildcard rendered with the account pseudo-parameter and was logged as suppressed", () => {
        const s = noAccountSynth();
        const pattern =
            /\[Resource::arn:<AWS::Partition>:glue:[^:\]]+:<AWS::AccountId>:table\/[a-z0-9_-]+\/\*\]: AwsSolutions-IAM5 was triggered but suppressed/;
        const logged = s.infos.filter((m) => ADDON_PATH.test(m.path) && pattern.test(m.message));
        expect(logged.length).toBeGreaterThan(0);
    });

    test("no error-level finding lands under the add-on's construct path", () => {
        const s = noAccountSynth();
        expect(
            s.errors.filter((m) => ADDON_PATH.test(m.path)).map((m) => `${m.path}: ${m.message}`)
        ).toEqual([]);
    });
});
