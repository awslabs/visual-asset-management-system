/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Per-registration asset layouts (#1979): configuration.
 *
 * Covers `assetLayoutOf()` (the layout a new registration row gets and whether the entry set it),
 * `validateAssetLayouts()` directly, the record the storage builder passes to the table populator, and the
 * ConfigBuilder rules hand-ported from the validation, which `configBuilderSync.test.ts` does not cover.
 */

import * as s3 from "aws-cdk-lib/aws-s3";
import * as cdk from "aws-cdk-lib";
import * as Config from "../../config/config";
import { addS3AssetBucket, s3AssetBucketRecords } from "../../lib/helper/s3AssetBuckets";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import type { ConfigShape } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/types";
import {
    evaluateRules,
    ASSET_LAYOUTS as BUILDER_ASSET_LAYOUTS,
    ASSET_LAYOUT_DATABASE_ASSET_ID as BUILDER_DATABASE_ASSET_ID,
} from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const entry = (extra: Record<string, unknown>): Config.ConfigPublicAssetS3Buckets =>
    ({
        bucketArn: "arn:aws:s3:::external",
        baseAssetsPrefix: "team1/",
        defaultSyncDatabaseId: "db1",
        ...extra,
    } as Config.ConfigPublicAssetS3Buckets);

describe("assetLayoutOf", () => {
    test("an unset layout is the default for a new row, not an explicit choice", () => {
        for (const value of [undefined, null, "", "UNDEFINED"]) {
            expect(Config.assetLayoutOf({ assetLayout: value })).toEqual({
                layout: "{databaseId}/{assetId}",
                explicit: false,
            });
        }
        expect(Config.assetLayoutOf(undefined)).toEqual({
            layout: "{databaseId}/{assetId}",
            explicit: false,
        });
    });

    test("a set layout is explicit", () => {
        expect(Config.assetLayoutOf({ assetLayout: "{assetId}" })).toEqual({
            layout: "{assetId}",
            explicit: true,
        });
        expect(Config.assetLayoutOf({ assetLayout: "{databaseId}/{assetId}" })).toEqual({
            layout: "{databaseId}/{assetId}",
            explicit: true,
        });
    });
});

describe("validateAssetLayouts", () => {
    test("accepts both layouts, unset values and the boolean settings", () => {
        expect(() =>
            Config.validateAssetLayouts({
                assetLayout: "{assetId}",
                autoCreateAssets: false,
                autoCreateDatabases: false,
                externalAssetBuckets: [
                    entry({ assetLayout: "{databaseId}/{assetId}", autoCreateDatabases: true }),
                    entry({ baseAssetsPrefix: "team2/" }),
                ],
            })
        ).not.toThrow();
        expect(() => Config.validateAssetLayouts({ externalAssetBuckets: null })).not.toThrow();
    });

    test("refuses any other layout, naming the entry", () => {
        expect(() =>
            Config.validateAssetLayouts({
                externalAssetBuckets: [entry({ assetLayout: "{databaseId}" })],
            })
        ).toThrow(
            'Configuration Error: app.assetBuckets.externalAssetBuckets[0].assetLayout must be "{assetId}" or "{databaseId}/{assetId}".'
        );
        expect(() => Config.validateAssetLayouts({ assetLayout: "projects/{assetId}" })).toThrow(
            "app.assetBuckets.assetLayout must be"
        );
    });

    test("refuses a string where a boolean belongs", () => {
        expect(() =>
            Config.validateAssetLayouts({
                externalAssetBuckets: [entry({ autoCreateAssets: "false" })],
            })
        ).toThrow(
            "app.assetBuckets.externalAssetBuckets[0].autoCreateAssets must be a boolean (true or false, not a string)."
        );
        expect(() =>
            Config.validateAssetLayouts({ autoCreateDatabases: "true" as unknown as boolean })
        ).toThrow("app.assetBuckets.autoCreateDatabases must be a boolean");
    });

    test("allows autoCreateDatabases only with an explicit {databaseId}/{assetId} layout", () => {
        expect(() =>
            Config.validateAssetLayouts({
                externalAssetBuckets: [entry({ autoCreateDatabases: true })],
            })
        ).toThrow(
            'app.assetBuckets.externalAssetBuckets[0].autoCreateDatabases is true, which needs app.assetBuckets.externalAssetBuckets[0].assetLayout set to "{databaseId}/{assetId}".'
        );
        expect(() =>
            Config.validateAssetLayouts({
                assetLayout: "{assetId}",
                autoCreateDatabases: true,
            })
        ).toThrow("app.assetBuckets.autoCreateDatabases is true");
    });
});

describe("the bucket record the populator reads", () => {
    beforeEach(() => {
        s3AssetBucketRecords.length = 0;
    });

    test("carries the layout, whether it was set, and the direct-write settings", () => {
        const stack = new cdk.Stack();
        const bucket = s3.Bucket.fromBucketArn(stack, "B", "arn:aws:s3:::bkt");
        const unset = addS3AssetBucket(bucket, "a/", "db1");
        const chosen = addS3AssetBucket(
            bucket,
            "b/",
            "db1",
            undefined,
            undefined,
            false,
            undefined,
            false,
            true,
            {
                assetLayout: "{assetId}",
                autoCreateAssets: false,
                autoCreateDatabases: false,
            }
        );
        expect(unset).toMatchObject({
            assetLayout: "{databaseId}/{assetId}",
            layoutExplicit: false,
            autoCreateAssets: true,
            autoCreateDatabases: false,
        });
        expect(chosen).toMatchObject({
            assetLayout: "{assetId}",
            layoutExplicit: true,
            autoCreateAssets: false,
            autoCreateDatabases: false,
        });
    });
});

describe("ConfigBuilder mirror", () => {
    const ruleIds = (config: ConfigShape) => evaluateRules(config).map((rule) => rule.id);

    test("the layout constants match config.ts", () => {
        expect(BUILDER_ASSET_LAYOUTS).toEqual(Config.ASSET_LAYOUTS);
        expect(BUILDER_DATABASE_ASSET_ID).toBe(Config.ASSET_LAYOUT_DATABASE_ASSET_ID);
    });

    test("the default configuration raises neither rule", () => {
        const ids = ruleIds(makeDefaultConfig("commercial"));
        expect(ids).not.toContain("assetbucket-layout-value");
        expect(ids).not.toContain("assetbucket-auto-create-databases-layout");
    });

    test("a string auto-create flag is an error, as getConfig() refuses it", () => {
        const cases: Array<[string, (config: ConfigShape) => void]> = [
            [
                "created bucket autoCreateAssets",
                (c) => (c.app.assetBuckets.autoCreateAssets = "false"),
            ],
            [
                "created bucket autoCreateDatabases",
                (c) => (c.app.assetBuckets.autoCreateDatabases = "true"),
            ],
            [
                "external autoCreateAssets",
                (c) =>
                    (c.app.assetBuckets.externalAssetBuckets = [
                        entry({ autoCreateAssets: "false" }),
                    ]),
            ],
            [
                "external autoCreateDatabases",
                (c) =>
                    (c.app.assetBuckets.externalAssetBuckets = [
                        entry({ autoCreateDatabases: "no" }),
                    ]),
            ],
        ];
        for (const [label, mutate] of cases) {
            const config = makeDefaultConfig("commercial");
            mutate(config);
            expect([label, ruleIds(config)]).toEqual([
                label,
                expect.arrayContaining(["assetbucket-auto-create-boolean"]),
            ]);
            expect(() => Config.validateAssetLayouts(config.app.assetBuckets)).toThrow(
                "must be a boolean"
            );
        }
        // [control] booleans and an unset flag raise neither side.
        const config = makeDefaultConfig("commercial");
        config.app.assetBuckets.externalAssetBuckets = [
            entry({ autoCreateAssets: false, autoCreateDatabases: false }),
        ];
        expect(ruleIds(config)).not.toContain("assetbucket-auto-create-boolean");
        expect(() => Config.validateAssetLayouts(config.app.assetBuckets)).not.toThrow();
    });

    test("an unknown layout and autoCreateDatabases without the layout are errors", () => {
        const config = makeDefaultConfig("commercial");
        config.app.assetBuckets.externalAssetBuckets = [entry({ assetLayout: "{databaseId}" })];
        expect(ruleIds(config)).toContain("assetbucket-layout-value");
        config.app.assetBuckets.externalAssetBuckets = [entry({ autoCreateDatabases: true })];
        expect(ruleIds(config)).toContain("assetbucket-auto-create-databases-layout");
        config.app.assetBuckets.externalAssetBuckets = [
            entry({ autoCreateDatabases: true, assetLayout: "{databaseId}/{assetId}" }),
        ];
        expect(ruleIds(config)).not.toContain("assetbucket-auto-create-databases-layout");
    });

    describe("the autoCreateDatabases message names the entry, as getConfig() does (D9)", () => {
        const RULE_ID = "assetbucket-auto-create-databases-layout";
        const builderMessage = (config: ConfigShape): string | undefined =>
            evaluateRules(config).find((rule) => rule.id === RULE_ID)?.message;
        const deployMessage = (config: ConfigShape): string => {
            try {
                Config.validateAssetLayouts(config.app.assetBuckets);
            } catch (error) {
                return (error as Error).message;
            }
            throw new Error("validateAssetLayouts accepted the configuration");
        };

        test.each([
            [
                "an external entry",
                "app.assetBuckets.externalAssetBuckets[1]",
                (c: ConfigShape) =>
                    (c.app.assetBuckets.externalAssetBuckets = [
                        entry({ baseAssetsPrefix: "other/" }),
                        entry({ autoCreateDatabases: true, assetLayout: "{assetId}" }),
                    ]),
            ],
            [
                "an external entry after an empty slot",
                "app.assetBuckets.externalAssetBuckets[1]",
                (c: ConfigShape) =>
                    (c.app.assetBuckets.externalAssetBuckets = [
                        null,
                        entry({ autoCreateDatabases: true }),
                    ]),
            ],
            [
                "the created bucket",
                "app.assetBuckets",
                (c: ConfigShape) => {
                    c.app.assetBuckets.autoCreateDatabases = true;
                    c.app.assetBuckets.assetLayout = "{assetId}";
                },
            ],
        ])("%s", (_label, path, mutate) => {
            const config = makeDefaultConfig("commercial");
            mutate(config);
            const message = builderMessage(config);
            expect(message).toContain(`${path}.autoCreateDatabases is true`);
            expect(`Configuration Error: ${message}`).toBe(deployMessage(config));
        });

        test("every entry it refuses is named", () => {
            const config = makeDefaultConfig("commercial");
            config.app.assetBuckets.externalAssetBuckets = [
                entry({ autoCreateDatabases: true }),
                entry({
                    baseAssetsPrefix: "ok/",
                    autoCreateDatabases: true,
                    assetLayout: "{databaseId}/{assetId}",
                }),
                entry({
                    baseAssetsPrefix: "two/",
                    autoCreateDatabases: true,
                    assetLayout: "{assetId}",
                }),
            ];
            const message = builderMessage(config) || "";
            expect(message).toContain(
                "app.assetBuckets.externalAssetBuckets[0].autoCreateDatabases"
            );
            expect(message).toContain(
                "app.assetBuckets.externalAssetBuckets[2].autoCreateDatabases"
            );
            expect(message).not.toContain("externalAssetBuckets[1]");
        });
    });
});
