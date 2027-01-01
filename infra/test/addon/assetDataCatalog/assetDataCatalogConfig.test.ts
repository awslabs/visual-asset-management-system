/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Configuration contract of the Asset Data Catalog add-on (`app.addons.useAssetDataCatalog`):
 *
 *  * the defaults `getConfig()` fills in, and the default-off rule (a configuration with no block, or no
 *    `enabled` key, deploys none of the add-on; the commercial template ships it on and the restricted
 *    templates off);
 *  * the range and cross-field checks, the two warnings and the VPC requirement of the Fargate extractor;
 *  * the ConfigBuilder mirror, whose rules are evaluated against the builder presets with the same inputs
 *    `getConfig()` is given;
 *  * that the default commercial configuration needs no VPC;
 *  * that core configuration files name no data catalog key.
 */

import * as fs from "fs";
import * as path from "path";
import * as Config from "../../../config/config";
import { addonVpcRequiringFeatures } from "../../../config/addon/addonConfig";
import {
    RESTRICTED_ASSET_SYNC_RESERVED_CONCURRENCY,
    RESTRICTED_MIN_LAUNCHER_CONCURRENCY,
    applyAssetDataCatalogDefaults,
    validateAssetDataCatalogConfig,
} from "../../../config/addon/assetDataCatalogConfig";
import { ASSET_SYNC_MAX_CONCURRENCY } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogBuilder-nestedStack";
import commercialTemplate from "../../../config/config.template.commercial.json";
import govcloudTemplate from "../../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../../config/config.template.eusovereign.json";
import { newTestApp } from "../../support/testApp";
import { applyAddonRestrictedPartitionDefaults } from "../../../../documentation/docusaurus-site/src/components/ConfigBuilder/addon";
import { makeDefaultConfig } from "../../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import {
    RULES,
    evaluateRules,
} from "../../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

/** The commercial template with `mutate` applied, as a thunk that calls getConfig() on it. */
function resolve(mutate: (c: any) => void): () => Config.Config {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = "us-east-1";
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    // The shipped template has the add-on off; the rules under test need it on, and a mutate may change that.
    config.app.addons.useAssetDataCatalog.enabled = true;
    mutate(config);
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

/** Everything a GovCloud-partition config needs to reach the rules under test; the Region carries the partition. */
function restrictedPartition(c: any) {
    c.env.region = "us-gov-west-1";
    c.app.govCloud.enabled = true;
    c.app.useGlobalVpc.enabled = true;
    c.app.useCloudFront.enabled = false;
    c.app.useAlb.enabled = true;
    c.app.useLocationService.enabled = false;
    c.app.openSearch.useServerless.enabled = false;
    c.app.openSearch.useServerless.nextGen = false;
    c.app.openSearch.useProvisioned.enabled = true;
    c.app.pipelines.useSystemGenAiMetadata.enabled = false;
    c.app.vectorSearch.enabled = false;
    c.app.useAlb.certificateArn =
        "arn:aws-us-gov:acm:us-gov-west-1:123456789012:certificate/00000000-0000-0000-0000-000000000000";
}

function setByPath(obj: any, p: string, value: unknown) {
    const parts = p.split(".");
    let cur = obj;
    for (const part of parts.slice(0, -1)) cur = cur[part];
    cur[parts[parts.length - 1]] = value;
}

afterEach(() => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
    jest.restoreAllMocks();
});

const DEFAULTS = {
    enabled: false,
    launcher: {
        maxConcurrency: 5,
        batchingWindowSeconds: 60,
        launchRate: { perAssetPerMinute: 6, perWorkflowPerMinute: 60 },
    },
    catalog: {
        distributedMapMaxConcurrency: 10,
        maxLambdaExtractFileSizeMb: 2048,
        useFargateExtractor: false,
        reconcileSweepIntervalHours: 24,
        useCodeBuild: false,
    },
    query: {
        bytesScannedCutoffPerQuery: 10737418240,
        maxConcurrentQueries: 5,
        maxConcurrentQueriesPerUser: 2,
        maxQueryRuntimeSeconds: 600,
        resultReuseMaxAgeMinutes: 0,
        resultsRetentionDays: 7,
        maxAssetsPerDatabaseQuery: 5000,
        maxBytesScannedPerUserPerHour: 107374182400,
    },
};

const block = (cfg: Config.Config) => cfg.app.addons.useAssetDataCatalog;

// The optional fourth element is applied to the add-on block before the value under test is set.
const noPrep = (_a: any) => undefined;
const RANGES: [string, number, number, (a: any) => void][] = [
    ["launcher.maxConcurrency", 2, 1000, noPrep],
    ["launcher.batchingWindowSeconds", 0, 900, noPrep],
    ["launcher.launchRate.perAssetPerMinute", 0, 6000, noPrep],
    ["launcher.launchRate.perWorkflowPerMinute", 0, 6000, noPrep],
    ["catalog.distributedMapMaxConcurrency", 1, 100, noPrep],
    ["catalog.maxLambdaExtractFileSizeMb", 1, 8192, noPrep],
    ["catalog.reconcileSweepIntervalHours", 1, 168, noPrep],
    [
        "query.maxConcurrentQueries",
        1,
        200,
        (a) => {
            a.query.maxConcurrentQueriesPerUser = 1;
        },
    ],
    ["query.maxQueryRuntimeSeconds", 30, 1800, noPrep],
    ["query.resultReuseMaxAgeMinutes", 0, 60, noPrep],
    ["query.maxAssetsPerDatabaseQuery", 1, 5000, noPrep],
];

// A fractional value that satisfies the key's own bound, so only the integer check rejects it.
const FRACTIONAL: [string, number, string][] = [
    ["query.bytesScannedCutoffPerQuery", 10000000.5, "data-catalog-bytes-scanned-cutoff"],
    ["query.maxConcurrentQueriesPerUser", 1.5, "data-catalog-max-concurrent-queries-per-user"],
    ["query.resultsRetentionDays", 1.5, "data-catalog-results-retention"],
    [
        "query.maxBytesScannedPerUserPerHour",
        107374182400.5,
        "data-catalog-max-bytes-scanned-per-user-per-hour",
    ],
];

const A = (c: any) => c.app.addons.useAssetDataCatalog;
const BUILDER_CASES: [string, (c: any) => void][] = [
    [
        "data-catalog-launcher-max-concurrency",
        (c) => {
            A(c).launcher.maxConcurrency = 1;
        },
    ],
    [
        "data-catalog-distributed-map-max-concurrency",
        (c) => {
            A(c).catalog.distributedMapMaxConcurrency = 0;
        },
    ],
    [
        "data-catalog-max-lambda-extract-file-size",
        (c) => {
            A(c).catalog.maxLambdaExtractFileSizeMb = 8193;
        },
    ],
    [
        "data-catalog-reconcile-sweep-interval",
        (c) => {
            A(c).catalog.reconcileSweepIntervalHours = 169;
        },
    ],
    [
        "data-catalog-bytes-scanned-cutoff",
        (c) => {
            A(c).query.bytesScannedCutoffPerQuery = 9999999;
        },
    ],
    [
        "data-catalog-max-concurrent-queries",
        (c) => {
            A(c).query.maxConcurrentQueries = 201;
        },
    ],
    [
        "data-catalog-max-concurrent-queries-per-user",
        (c) => {
            A(c).query.maxConcurrentQueriesPerUser = 6;
        },
    ],
    [
        "data-catalog-max-query-runtime",
        (c) => {
            A(c).query.maxQueryRuntimeSeconds = 29;
        },
    ],
    [
        "data-catalog-result-reuse-max-age",
        (c) => {
            A(c).query.resultReuseMaxAgeMinutes = 61;
        },
    ],
    [
        "data-catalog-results-retention",
        (c) => {
            A(c).query.resultsRetentionDays = 0;
        },
    ],
    [
        "data-catalog-max-assets-per-database-query",
        (c) => {
            A(c).query.maxAssetsPerDatabaseQuery = 5001;
        },
    ],
    [
        "data-catalog-max-bytes-scanned-per-user-per-hour",
        (c) => {
            A(c).query.maxBytesScannedPerUserPerHour = 10737418239;
        },
    ],
    [
        "data-catalog-max-concurrent-queries-quota",
        (c) => {
            A(c).query.maxConcurrentQueries = 21;
        },
    ],
    [
        "data-catalog-restricted-launcher-min-concurrency",
        (c) => {
            c.app.govCloud.enabled = true;
            A(c).launcher.maxConcurrency = 4;
        },
    ],
    [
        "data-catalog-export-control-govcloud",
        (c) => {
            c.env.region = "us-gov-west-1";
        },
    ],
    [
        "data-catalog-partition",
        (c) => {
            c.env.region = "cn-north-1";
        },
    ],
    [
        "data-catalog-synth-verified-eusc",
        (c) => {
            c.env.region = "eusc-de-east-1";
        },
    ],
    [
        "data-catalog-fargate-extractor-unavailable",
        (c) => {
            A(c).catalog.useFargateExtractor = true;
        },
    ],
    [
        "vpc-required-asset-data-catalog-fargate-extractor",
        (c) => {
            A(c).catalog.useFargateExtractor = true;
            c.app.useGlobalVpc.enabled = false;
        },
    ],
];

describe("defaults", () => {
    test("an absent block resolves to the defaults with the add-on off, so an upgrade deploys none of it", () => {
        const cfg = resolve((c) => {
            delete c.app.addons.useAssetDataCatalog;
        })();
        expect(block(cfg)).toEqual({ ...DEFAULTS, enabled: false });
    });

    test("an absent enabled key is off in the commercial partition", () => {
        const cfg = resolve((c) => {
            delete A(c).enabled;
        })();
        expect(block(cfg).enabled).toBe(false);
    });

    test("an absent enabled key in a partial block is off", () => {
        const cfg = resolve((c) => {
            c.app.addons.useAssetDataCatalog = { query: { maxConcurrentQueries: 8 } };
        })();
        expect(block(cfg).enabled).toBe(false);
        expect(block(cfg).query.maxConcurrentQueries).toBe(8);
    });

    test("an absent block is off in a restricted partition", () => {
        const cfg = resolve((c) => {
            restrictedPartition(c);
            delete c.app.addons.useAssetDataCatalog;
        })();
        expect(block(cfg)).toEqual({ ...DEFAULTS, enabled: false });
    });

    test("an explicit enabled value is kept in either partition", () => {
        expect(
            block(
                resolve((c) => {
                    A(c).enabled = false;
                })()
            ).enabled
        ).toBe(false);
        jest.spyOn(console, "warn").mockImplementation(() => undefined);
        expect(
            block(
                resolve((c) => {
                    restrictedPartition(c);
                    A(c).enabled = true;
                })()
            ).enabled
        ).toBe(true);
    });

    test("a partial block keeps its values and backfills the rest", () => {
        const cfg = resolve((c) => {
            c.app.addons.useAssetDataCatalog = {
                enabled: true,
                query: { maxConcurrentQueries: 8 },
            };
        })();
        expect(block(cfg)).toEqual({
            ...DEFAULTS,
            enabled: true,
            query: { ...DEFAULTS.query, maxConcurrentQueries: 8 },
        });
    });

    test("a launchRate with one field set keeps the default of the other", () => {
        const cfg = resolve((c) => {
            c.app.addons.useAssetDataCatalog = {
                enabled: true,
                launcher: { launchRate: { perWorkflowPerMinute: 0 } },
            };
        })();
        expect(block(cfg).launcher.launchRate).toEqual({
            perAssetPerMinute: 6,
            perWorkflowPerMinute: 0,
        });
    });

    test("an absent launcher block gets the launch limits the schema ships", () => {
        const cfg = resolve((c) => {
            c.app.addons.useAssetDataCatalog = { enabled: true };
        })();
        expect(block(cfg).launcher.launchRate).toEqual({
            perAssetPerMinute: 6,
            perWorkflowPerMinute: 60,
        });
    });

    test.each([
        [
            { perAssetPerMinute: 1, perWorkflowPerMinute: 2, perUserPerMinute: 3 },
            /perUserPerMinute/,
        ],
        [[], /launchRate must be an object/],
        [{ perAssetPerMinute: 2.5 }, /launchRate\.perAssetPerMinute/],
    ])("a malformed launchRate %j is refused", (value, message) => {
        expect(
            resolve((c) => {
                A(c).enabled = true;
                A(c).launcher.launchRate = value;
            })
        ).toThrow(message);
    });

    test("each shipped template carries the default block; the commercial one ships it on, the restricted ones off", () => {
        const of = (t: any) => t.app.addons.useAssetDataCatalog;
        expect(of(commercialTemplate)).toEqual(DEFAULTS);
        expect(of(govcloudTemplate)).toEqual({ ...DEFAULTS, enabled: false });
        expect(of(eusovereignTemplate)).toEqual({ ...DEFAULTS, enabled: false });
    });

    test("the ConfigBuilder presets carry the same blocks as the templates", () => {
        const of = (t: any) => t.app.addons.useAssetDataCatalog;
        expect(of(makeDefaultConfig("commercial"))).toEqual(of(commercialTemplate));
        expect(of(makeDefaultConfig("govcloud"))).toEqual(of(govcloudTemplate));
        expect(of(makeDefaultConfig("eusovereign"))).toEqual(of(eusovereignTemplate));
    });

    test("a non-boolean enabled is refused", () => {
        expect(
            resolve((c) => {
                A(c).enabled = "yes";
            })
        ).toThrow(/useAssetDataCatalog\.enabled must be true or false/);
    });
});

describe("validation", () => {
    test.each(RANGES)("%s accepts both bounds and throws outside them", (key, min, max, prep) => {
        const set = (value: number) =>
            resolve((c) => {
                A(c).enabled = true;
                prep(A(c));
                setByPath(A(c), key, value);
            });
        jest.spyOn(console, "warn").mockImplementation(() => undefined);
        expect(set(min)).not.toThrow();
        expect(set(max)).not.toThrow();
        expect(set(min - 1)).toThrow(
            new RegExp(`useAssetDataCatalog\\.${key.replace(".", "\\.")}`)
        );
        expect(set(max + 1)).toThrow(
            new RegExp(`useAssetDataCatalog\\.${key.replace(".", "\\.")}`)
        );
    });

    test("launcher.maxConcurrency must be an integer", () => {
        expect(
            resolve((c) => {
                A(c).launcher.maxConcurrency = 2.5;
            })
        ).toThrow(/launcher\.maxConcurrency/);
    });

    test("bytesScannedCutoffPerQuery has a 10 MB floor", () => {
        const set = (v: number) =>
            resolve((c) => {
                A(c).query.bytesScannedCutoffPerQuery = v;
                A(c).query.maxBytesScannedPerUserPerHour = 0;
            });
        expect(set(10000000)).not.toThrow();
        expect(set(9999999)).toThrow(/bytesScannedCutoffPerQuery/);
    });

    test("the per-user query slots cannot exceed the deployment's", () => {
        const set = (v: number) =>
            resolve((c) => {
                A(c).query.maxConcurrentQueries = 5;
                A(c).query.maxConcurrentQueriesPerUser = v;
            });
        expect(set(5)).not.toThrow();
        expect(set(6)).toThrow(/maxConcurrentQueriesPerUser/);
        expect(set(0)).toThrow(/maxConcurrentQueriesPerUser/);
    });

    test("resultsRetentionDays must be at least one day", () => {
        expect(
            resolve((c) => {
                A(c).query.resultsRetentionDays = 0;
            })
        ).toThrow(/resultsRetentionDays/);
    });

    test("the per-user scan budget is off or at least the per-query cutoff", () => {
        const cutoff = DEFAULTS.query.bytesScannedCutoffPerQuery;
        const set = (v: number) =>
            resolve((c) => {
                A(c).query.maxBytesScannedPerUserPerHour = v;
            });
        expect(set(0)).not.toThrow();
        expect(set(cutoff)).not.toThrow();
        expect(set(cutoff - 1)).toThrow(/maxBytesScannedPerUserPerHour/);
    });

    test.each(FRACTIONAL)("%s must be an integer", (key, value, ruleId) => {
        expect(
            resolve((c) => {
                setByPath(A(c), key, value);
            })
        ).toThrow(new RegExp(`useAssetDataCatalog\\.${key.replace(".", "\\.")}`));
        const control = makeDefaultConfig("commercial");
        A(control).enabled = true;
        expect(evaluateRules(control).map((r) => r.id)).not.toContain(ruleId);
        setByPath(A(control), key, value);
        expect(evaluateRules(control).map((r) => r.id)).toContain(ruleId);
    });

    test("range rules apply only while the add-on is enabled", () => {
        expect(
            resolve((c) => {
                A(c).enabled = false;
                A(c).launcher.maxConcurrency = 0;
            })
        ).not.toThrow();
    });

    test("more than 20 concurrent queries warns about the Athena DML quota", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        resolve((c) => {
            A(c).query.maxConcurrentQueries = 21;
        })();
        expect(warn.mock.calls.some(([m]) => /maxConcurrentQueries/.test(String(m)))).toBe(true);
        warn.mockClear();
        resolve((c) => {
            A(c).query.maxConcurrentQueries = 20;
        })();
        expect(warn.mock.calls.some(([m]) => /maxConcurrentQueries/.test(String(m)))).toBe(false);
    });

    test("GovCloud warns about export-controlled data", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        resolve((c) => {
            restrictedPartition(c);
            A(c).enabled = true;
        })();
        expect(warn.mock.calls.some(([m]) => /export-controlled/.test(String(m)))).toBe(true);
        warn.mockClear();
        resolve((c) => {
            A(c).enabled = true;
        })();
        expect(warn.mock.calls.some(([m]) => /export-controlled/.test(String(m)))).toBe(false);
    });

    test("the Fargate extractor is refused while it is not supported in the release", () => {
        const set = (vpc: boolean, enabled = true) =>
            resolve((c) => {
                A(c).enabled = enabled;
                A(c).catalog.useFargateExtractor = true;
                c.app.useGlobalVpc.enabled = vpc;
            });
        const refusal = /useFargateExtractor cannot be true in this release/;
        expect(set(true)).toThrow(refusal);
        expect(set(false)).toThrow();
        // The setting is not read while the add-on is off.
        expect(set(false, false)).not.toThrow();
    });

    test("the lane reports the Fargate extractor as a VPC-requiring feature", () => {
        const stub: any = JSON.parse(JSON.stringify(commercialTemplate));
        stub.app.addons.useAssetDataCatalog.enabled = true;
        stub.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
        expect(addonVpcRequiringFeatures(stub)).toContain(
            "addons.useAssetDataCatalog.catalog.useFargateExtractor"
        );
        const cfgOff = resolve(() => undefined)();
        expect(addonVpcRequiringFeatures(cfgOff)).not.toContain(
            "addons.useAssetDataCatalog.catalog.useFargateExtractor"
        );
    });
});

describe("the default commercial configuration needs no VPC", () => {
    test("the shipped add-on setting is off, the global VPC is off, and no VPC-requiring feature is reported", () => {
        const cfg = resolve((c) => {
            A(c).enabled = commercialTemplate.app.addons.useAssetDataCatalog.enabled;
        })();
        expect(block(cfg).enabled).toBe(false);
        expect(block(cfg).catalog.useFargateExtractor).toBe(false);
        expect(cfg.app.useGlobalVpc.enabled).toBe(false);
        expect(addonVpcRequiringFeatures(cfg)).toEqual([]);
    });

    test("the commercial template leaves the global VPC off", () => {
        expect((commercialTemplate as any).app.useGlobalVpc.enabled).toBe(false);
        expect((commercialTemplate as any).app.useGlobalVpc.useForAllLambdas).toBe(false);
    });
});

describe("partitions", () => {
    // getConfig() stops on other partition rules (model ids, certificates) before it reaches the add-on in
    // aws-cn and the ISO partitions, so the add-on's own validation is called directly with a stub.
    const stub = (partition: string, enabled: boolean): any => ({
        env: { partition },
        app: {
            addons: { useAssetDataCatalog: { ...JSON.parse(JSON.stringify(DEFAULTS)), enabled } },
        },
    });
    const warnings = (fn: () => void): string[] => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        fn();
        const messages = warn.mock.calls.map(([m]) => String(m));
        warn.mockRestore();
        return messages;
    };

    test.each(["aws-cn", "aws-iso", "aws-iso-b", "aws-iso-e", "aws-iso-f"])(
        "an explicit enabled in %s is refused",
        (partition) => {
            expect(() => validateAssetDataCatalogConfig(stub(partition, true))).toThrow(
                new RegExp(`useAssetDataCatalog is not available in the '${partition}' partition`)
            );
        }
    );

    test.each(["aws-cn", "aws-iso"])("%s accepts the add-on while it is off", (partition) => {
        expect(() => validateAssetDataCatalogConfig(stub(partition, false))).not.toThrow();
    });

    test("aws, aws-us-gov and aws-eusc accept it, each with its own warning", () => {
        const aws = warnings(() => validateAssetDataCatalogConfig(stub("aws", true)));
        expect(aws).toEqual([]);
        const gov = warnings(() => validateAssetDataCatalogConfig(stub("aws-us-gov", true)));
        expect(gov.some((m) => /export-controlled/.test(m))).toBe(true);
        expect(gov.some((m) => /synth-verified only/.test(m))).toBe(false);
        const eu = warnings(() => validateAssetDataCatalogConfig(stub("aws-eusc", true)));
        expect(eu.some((m) => /synth-verified only/.test(m))).toBe(true);
        expect(eu.some((m) => /export-controlled/.test(m))).toBe(false);
    });

    test("an absent block resolves to off in aws-cn and the ISO partitions", () => {
        for (const partition of ["aws-cn", "aws-iso"]) {
            const cfg: any = { env: { partition }, app: { govCloud: {}, addons: {} } };
            applyAssetDataCatalogDefaults(cfg);
            expect(cfg.app.addons.useAssetDataCatalog.enabled).toBe(false);
        }
    });

    test("the ConfigBuilder refuses and warns by the Region's partition", () => {
        const cfg = makeDefaultConfig("commercial");
        A(cfg).enabled = true;
        const fired = (region: string) => {
            cfg.env.region = region;
            return evaluateRules(cfg).map((r) => r.id);
        };
        expect(fired("us-east-1")).not.toContain("data-catalog-partition");
        expect(fired("cn-north-1")).toContain("data-catalog-partition");
        expect(fired("us-iso-east-1")).toContain("data-catalog-partition");
        expect(fired("us-gov-west-1")).not.toContain("data-catalog-partition");
        expect(fired("eusc-de-east-1")).not.toContain("data-catalog-partition");
        expect(fired("eusc-de-east-1")).toContain("data-catalog-synth-verified-eusc");
        expect(fired("us-east-1")).not.toContain("data-catalog-synth-verified-eusc");
    });

    test("the restricted-partition hook leaves a preset without the block alone", () => {
        const cfg: any = { app: { addons: {} } };
        expect(() => applyAddonRestrictedPartitionDefaults(cfg)).not.toThrow();
        expect(cfg.app.addons.useAssetDataCatalog).toBeUndefined();
    });
});

describe("reserved concurrency where app.govCloud.enabled", () => {
    // The shipped templates: each restricted one with the add-on switched on, its own block and partition.
    const TEMPLATES: [string, any, string][] = [
        ["commercial", commercialTemplate, "aws"],
        ["govcloud", govcloudTemplate, "aws-us-gov"],
        ["eusovereign", eusovereignTemplate, "aws-eusc"],
    ];
    const fromTemplate = (template: any, partition: string, maxConcurrency: number): any => {
        const t = JSON.parse(JSON.stringify(template));
        const block = { ...t.app.addons.useAssetDataCatalog, enabled: true };
        block.launcher = { ...block.launcher, maxConcurrency };
        return {
            env: { partition },
            app: {
                govCloud: { enabled: t.app.govCloud.enabled === true },
                addons: { useAssetDataCatalog: block },
            },
        };
    };
    const warned = (fn: () => void): string[] => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            fn();
            return warn.mock.calls.map(([m]) => String(m));
        } finally {
            warn.mockRestore();
        }
    };

    test("the restricted minimum matches the five SQS pollers and the asset-sync reservation the stack sets", () => {
        expect(RESTRICTED_MIN_LAUNCHER_CONCURRENCY).toBe(5);
        expect(RESTRICTED_ASSET_SYNC_RESERVED_CONCURRENCY).toBe(ASSET_SYNC_MAX_CONCURRENCY);
    });

    test.each(TEMPLATES)("%s: the shipped value passes", (name, template, partition) => {
        const shipped = (template as any).app.addons.useAssetDataCatalog.launcher.maxConcurrency;
        expect(() =>
            warned(() => validateAssetDataCatalogConfig(fromTemplate(template, partition, shipped)))
        ).not.toThrow();
    });

    test.each(TEMPLATES)("%s: a launcher concurrency of 4", (name, template, partition) => {
        const config = fromTemplate(template, partition, 4);
        if (config.app.govCloud.enabled) {
            expect(() => warned(() => validateAssetDataCatalogConfig(config))).toThrow(
                /launcher\.maxConcurrency must be at least 5 when app\.govCloud\.enabled is true/
            );
        } else {
            expect(() => warned(() => validateAssetDataCatalogConfig(config))).not.toThrow();
        }
    });

    test.each(TEMPLATES)("%s: the unreserved-concurrency warning", (name, template, partition) => {
        const messages = warned(() =>
            validateAssetDataCatalogConfig(fromTemplate(template, partition, 7))
        );
        const reserved = messages.filter((m) =>
            /reserves Lambda concurrency: 7 for the launcher and 5/.test(m)
        );
        expect(reserved).toHaveLength((template as any).app.govCloud.enabled ? 1 : 0);
    });

    test("control: the restricted templates set app.govCloud.enabled and the commercial one does not", () => {
        expect((govcloudTemplate as any).app.govCloud.enabled).toBe(true);
        expect((eusovereignTemplate as any).app.govCloud.enabled).toBe(true);
        expect((commercialTemplate as any).app.govCloud.enabled).toBe(false);
    });

    test("getConfig() refuses 4 in a GovCloud configuration", () => {
        const load = resolve((c) => {
            restrictedPartition(c);
            A(c).enabled = true;
            A(c).launcher.maxConcurrency = 4;
        });
        expect(() => warned(load)).toThrow(/at least 5 when app\.govCloud\.enabled is true/);
    });
});

describe("ConfigBuilder mirror", () => {
    const ids = BUILDER_CASES.map(([id]) => id);

    test("every data catalog builder rule is registered", () => {
        const registered = RULES.map((r) => r.id);
        for (const id of ids) expect(registered).toContain(id);
        expect(new Set(ids).size).toBe(19);
    });

    test.each(BUILDER_CASES)(
        "builder rule %s fires on the input getConfig() rejects or warns on",
        (id, mutate) => {
            const cfg = makeDefaultConfig("commercial");
            A(cfg).enabled = true;
            expect(evaluateRules(cfg).map((r) => r.id)).not.toContain(id);
            mutate(cfg);
            expect(evaluateRules(cfg).map((r) => r.id)).toContain(id);
        }
    );

    test("the export-control builder rule keys on the Region's partition", () => {
        const cfg = makeDefaultConfig("commercial");
        A(cfg).enabled = true;
        cfg.app.govCloud.enabled = true;
        cfg.env.region = "us-east-1";
        expect(evaluateRules(cfg).map((r) => r.id)).not.toContain(
            "data-catalog-export-control-govcloud"
        );
        cfg.env.region = "us-gov-west-1";
        expect(evaluateRules(cfg).map((r) => r.id)).toContain(
            "data-catalog-export-control-govcloud"
        );
    });

    test("no data catalog rule fires on a shipped preset", () => {
        for (const profile of ["commercial", "govcloud", "eusovereign"] as const) {
            const fired = evaluateRules(makeDefaultConfig(profile)).map((r) => r.id);
            expect(
                fired.filter(
                    (id) =>
                        id.startsWith("data-catalog-") ||
                        id === "vpc-required-asset-data-catalog-fargate-extractor"
                )
            ).toEqual([]);
        }
    });

    test("the builder VPC label is the string getConfig() pushes", () => {
        const label = "addons.useAssetDataCatalog.catalog.useFargateExtractor";
        const cfg = makeDefaultConfig("commercial");
        A(cfg).enabled = true;
        A(cfg).catalog.useFargateExtractor = true;
        cfg.app.useGlobalVpc.enabled = false;
        const rule = evaluateRules(cfg).find(
            (r) => r.id === "vpc-required-asset-data-catalog-fargate-extractor"
        );
        expect(JSON.stringify(rule)).toContain(label);
        // getConfig() refuses the setting before it reaches the VPC check, so the label is checked on the
        // lane's own report.
        const stub: any = JSON.parse(JSON.stringify(commercialTemplate));
        stub.app.addons.useAssetDataCatalog.enabled = true;
        stub.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
        expect(addonVpcRequiringFeatures(stub)).toContain(label);
    });
});

describe("core configuration files name no data catalog key", () => {
    const root = path.resolve(__dirname, "../../../..");
    const builder = "documentation/docusaurus-site/src/components/ConfigBuilder";
    const read = (p: string) => realReadFileSync(path.join(root, p), "utf8") as string;
    const NAMES = /useAssetDataCatalog|ASSET_DATA_CATALOG/;

    test.each([
        "infra/config/config.ts",
        `${builder}/schema.ts`,
        `${builder}/defaults.ts`,
        `${builder}/validation.ts`,
        `${builder}/derived.ts`,
    ])("%s", (file) => {
        expect(read(file)).not.toMatch(NAMES);
    });

    test("the add-on's own ConfigBuilder module names it (control)", () => {
        expect(read(`${builder}/addon/assetDataCatalog.ts`)).toMatch(NAMES);
    });
});
