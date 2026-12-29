/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The `getConfig()` validations that depend on the resolved AWS partition.
 *
 * **Serverless availability.** Amazon OpenSearch Serverless is not offered in the AWS European
 * Sovereign Cloud, and `aoss` has no entry for the `aws-eusc` partition in SERVICE_LOOKUP. Without a
 * configuration check, enabling Serverless there fails mid-synth with `Service AOSS not found in
 * partition aws-eusc` — a message that names the service rather than the configuration field that
 * caused it, sending the operator to the wrong file. The check is keyed on the resolved partition,
 * NOT on `app.govCloud.enabled`: GovCloud does have an `aoss` entry, so gating on the shared
 * restricted-partition flag would wrongly block Serverless there. The GovCloud case is the control
 * that proves the distinction is real.
 *
 * **Restricted-partition flag agreement.** `app.govCloud.enabled` is the restricted-partition switch
 * (GovCloud, EU Sovereign, and ISO all set it), and every capability downgrade keyed on it is skipped
 * when it is left false — most consequentially stripping Tags from each
 * `AWS::Lambda::EventSourceMapping`, which those partitions reject. Nothing downstream detects the
 * mismatch, so the deployment synthesizes cleanly and then fails partway through creating the core
 * stack. `getConfig()` asserts the flag against the partition so the failure is a config error.
 *
 * **FIPS in the EU Sovereign Cloud.** The AWS European Sovereign Cloud offers FIPS endpoints for
 * only four services (AWS KMS, Amazon EFS, Amazon ElastiCache and AWS WAF), so `app.useFips` gives
 * the services VAMS calls no FIPS transport there. `getConfig()` warns rather than rejects, so the
 * positive case is paired with a does-not-throw case, and the GovCloud template, which ships
 * `useFips: true`, is the control that proves the rule is keyed on the partition. The
 * ConfigBuilder's hand-ported rule is asserted from the same cases, because
 * `configBuilderSync.test.ts` covers only `schema.ts` and `defaults.ts`.
 *
 * **Rekognition availability.** The GenAI metadata labeling pipeline calls Amazon Rekognition
 * `DetectLabels` on every rendered image, and Rekognition is not offered in the AWS European
 * Sovereign Cloud or in AWS GovCloud (US-East), so every execution there fails at that call. Under
 * `useGlobalVpc.useForAllLambdas` with `addVpcEndpoints` the VPC builder also requests a
 * Rekognition interface endpoint the Region does not offer. `getConfig()` rejects that combination
 * and warns for every other enabled one. The check is keyed on the `aws-eusc` partition and the
 * `us-gov-east-1` Region, NOT on `app.govCloud.enabled`: AWS GovCloud (US-West) offers Rekognition,
 * and it is the control. The ConfigBuilder's hand-ported rules are asserted against the same arms.
 *
 * `getConfig()` reads `config/config.json` from disk, so these tests mock `fs.readFileSync` to serve
 * a chosen template. Only the config filename is intercepted; every other read (the S3 policy and WAF
 * policy JSON that `getConfig()` also loads) falls through to the real implementation.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import { newTestApp } from "../support/testApp";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

/** Serve `configJson` for config.json; delegate every other path to the real fs. */
const serveConfig = (configJson: unknown) => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (path: string, ...rest: unknown[]) => {
            if (typeof path === "string" && path.endsWith("config.json")) {
                return JSON.stringify(configJson);
            }
            return realReadFileSync(path, ...rest);
        }
    );
};

/** A deployable config derived from a template, with the placeholders getConfig() requires filled. */
const templateFor = (base: unknown, region: string) => {
    const config = JSON.parse(JSON.stringify(base));
    config.env.region = region;
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    if (config.app.useAlb?.enabled) {
        config.app.useAlb.domainHost = "vams.example.com";
        config.app.useAlb.certificateArn = `arn:${
            config.env.region.startsWith("us-gov")
                ? "aws-us-gov"
                : config.env.region.startsWith("eusc")
                ? "aws-eusc"
                : "aws"
        }:acm:${config.env.region}:123456789012:certificate/11111111-2222-3333-4444-555555555555`;
    }
    return config;
};

// config.ts is imported once at module scope and getConfig() re-reads config.json on every call, so
// no jest.resetModules() is needed here — and it must NOT be used. Resetting the registry re-runs the
// jest.mock("fs") factory, producing a SECOND mock instance: the freshly required config.ts binds to
// it while serveConfig() keeps configuring the original, so getConfig() silently reads the real
// on-disk config.json. Every "does not throw" assertion then passes vacuously.
const loadConfig = (base: unknown, region: string, mutate?: (c: any) => void) => {
    const config = templateFor(base, region);
    mutate?.(config);
    serveConfig(config);
    return () => Config.getConfig(newTestApp());
};

const SERVERLESS_EUSC_MESSAGE =
    /openSearch.useServerless is not supported in the 'aws-eusc' partition/;

describe("OpenSearch Serverless partition availability", () => {
    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    test("rejects Serverless in the EU Sovereign Cloud", () => {
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1", (c) => {
            // The combination that previously passed validation and died later at the AOSS lookup.
            c.app.openSearch.useServerless.enabled = true;
            c.app.openSearch.useServerless.nextGen = false;
            c.app.openSearch.useProvisioned.enabled = false;
        });
        expect(run).toThrow(SERVERLESS_EUSC_MESSAGE);
    });

    test("accepts the shipped EU Sovereign config, which uses Provisioned", () => {
        // Guards against the rule being written so broadly that it blocks the supported topology.
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1");
        expect(run).not.toThrow(SERVERLESS_EUSC_MESSAGE);
    });

    test("still allows Serverless in GovCloud, which does have an aoss endpoint", () => {
        // Control: proves the rule is keyed on the partition and not on app.govCloud.enabled,
        // which both restricted templates set to true.
        const run = loadConfig(govcloudTemplate, "us-gov-west-1", (c) => {
            c.app.openSearch.useServerless.enabled = true;
            c.app.openSearch.useServerless.nextGen = false; // NEXTGEN is separately barred here
            c.app.openSearch.useProvisioned.enabled = false;
        });
        expect(run).not.toThrow(SERVERLESS_EUSC_MESSAGE);
    });

    test("still allows Serverless in the commercial partition", () => {
        const run = loadConfig(commercialTemplate, "us-east-1", (c) => {
            c.app.openSearch.useServerless.enabled = true;
            c.app.openSearch.useProvisioned.enabled = false;
        });
        expect(run).not.toThrow(SERVERLESS_EUSC_MESSAGE);
    });
});

const FLAG_REQUIRED_MESSAGE = /requires app\.govCloud\.enabled to be true/;
const IL6_REQUIRED_MESSAGE = /requires app\.govCloud\.il6Compliant to be true/;

/** ISO has no shipped template; derive one from govcloud and satisfy the IL6 control set. */
const isoBase = () => {
    const config = JSON.parse(JSON.stringify(govcloudTemplate));
    config.app.govCloud.il6Compliant = true;
    config.app.authProvider.useCognito.enabled = false;
    config.app.useWaf = false;
    config.app.useKmsCmkEncryption.enabled = true;
    return config;
};

describe("restricted-partition flag agreement", () => {
    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    // us-isob-east-1 resolves to aws-iso-b, so the suffixed ISO partitions are covered by the same
    // prefix check rather than only the bare aws-iso.
    const restrictedRegions: Array<[string, string, () => any]> = [
        ["us-gov-west-1", "aws-us-gov", () => govcloudTemplate],
        ["eusc-de-east-1", "aws-eusc", () => eusovereignTemplate],
        ["us-iso-east-1", "aws-iso", isoBase],
        ["us-isob-east-1", "aws-iso-b", isoBase],
    ];

    test.each(restrictedRegions)(
        "%s (%s) rejects app.govCloud.enabled = false",
        (region, _partition, base) => {
            const run = loadConfig(base(), region, (c) => {
                c.app.govCloud.enabled = false;
            });
            expect(run).toThrow(FLAG_REQUIRED_MESSAGE);
        }
    );

    test.each(restrictedRegions)(
        "%s (%s) rejects a missing app.govCloud.enabled",
        (region, _partition, base) => {
            // An older config.json predating the field leaves it undefined; the check compares
            // against true rather than truthiness so undefined is rejected too.
            const run = loadConfig(base(), region, (c) => {
                delete c.app.govCloud.enabled;
            });
            expect(run).toThrow(FLAG_REQUIRED_MESSAGE);
        }
    );

    test.each(restrictedRegions)(
        "%s (%s) accepts the flag when true",
        (region, _partition, base) => {
            const run = loadConfig(base(), region);
            expect(run).not.toThrow(FLAG_REQUIRED_MESSAGE);
        }
    );

    test("the commercial partition does not require the flag", () => {
        // Control: proves the rule is scoped to restricted partitions rather than always firing.
        const run = loadConfig(commercialTemplate, "us-east-1", (c) => {
            c.app.govCloud.enabled = false;
        });
        expect(run).not.toThrow(FLAG_REQUIRED_MESSAGE);
    });

    test("the China partition is out of scope for the flag requirement", () => {
        const run = loadConfig(commercialTemplate, "cn-north-1", (c) => {
            c.app.govCloud.enabled = false;
        });
        expect(run).not.toThrow(FLAG_REQUIRED_MESSAGE);
    });

    test.each([
        ["us-iso-east-1", "aws-iso"],
        ["us-isob-east-1", "aws-iso-b"],
    ])("%s (%s) additionally requires il6Compliant", (region) => {
        const run = loadConfig(isoBase(), region, (c) => {
            c.app.govCloud.il6Compliant = false;
        });
        expect(run).toThrow(IL6_REQUIRED_MESSAGE);
    });

    test("GovCloud does NOT require il6Compliant", () => {
        // Control: IL6 stays opt-in outside the ISO partitions.
        const run = loadConfig(govcloudTemplate, "us-gov-west-1", (c) => {
            c.app.govCloud.il6Compliant = false;
        });
        expect(run).not.toThrow(IL6_REQUIRED_MESSAGE);
    });

    test("EU Sovereign does NOT require il6Compliant", () => {
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1", (c) => {
            c.app.govCloud.il6Compliant = false;
        });
        expect(run).not.toThrow(IL6_REQUIRED_MESSAGE);
    });

    test("an unrecognized region does not raise a TypeError from the partition checks", () => {
        // region_info resolves an unknown region's partition to undefined, so the checks default it
        // to "" rather than calling startsWith on undefined. Whatever error surfaces must come from
        // the validation that owns the bad region, not from these checks.
        const run = loadConfig(commercialTemplate, "bogus-region-1", (c) => {
            c.app.govCloud.enabled = false;
        });
        expect(run).not.toThrow(TypeError);
        expect(run).not.toThrow(FLAG_REQUIRED_MESSAGE);
    });
});

const FIPS_EUSC_WARNING = /app\.useFips is true while deploying to the 'aws-eusc' partition/;

/** The console.warn messages `run` emits that match `pattern`; console.warn is silenced meanwhile. */
const warningsMatching = (run: () => unknown, pattern: RegExp): string[] => {
    const captured: string[] = [];
    const spy = jest.spyOn(console, "warn").mockImplementation((...args: unknown[]) => {
        captured.push(args.map(String).join(" "));
    });
    try {
        run();
    } finally {
        spy.mockRestore();
    }
    return captured.filter((message) => pattern.test(message));
};

describe("useFips in the EU Sovereign Cloud warns and does not reject", () => {
    // getConfig() also reads AWS_USE_FIPS_ENDPOINT and the first true source wins, so a shell that
    // exports it would turn every "does not warn" case below into a false failure.
    const savedFipsEnv = process.env.AWS_USE_FIPS_ENDPOINT;

    beforeEach(() => {
        delete process.env.AWS_USE_FIPS_ENDPOINT;
    });

    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    afterAll(() => {
        if (savedFipsEnv === undefined) delete process.env.AWS_USE_FIPS_ENDPOINT;
        else process.env.AWS_USE_FIPS_ENDPOINT = savedFipsEnv;
    });

    test("warns when useFips is true in aws-eusc", () => {
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1", (c) => {
            c.app.useFips = true;
        });
        expect(warningsMatching(run, FIPS_EUSC_WARNING)).toHaveLength(1);
    });

    test("warns when AWS_USE_FIPS_ENDPOINT turns the flag on", () => {
        // The rule reads the resolved flag, not config.json alone.
        process.env.AWS_USE_FIPS_ENDPOINT = "true";
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1");
        expect(warningsMatching(run, FIPS_EUSC_WARNING)).toHaveLength(1);
    });

    test("does NOT throw — the rule warns, it does not reject", () => {
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1", (c) => {
            c.app.useFips = true;
        });
        const spy = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            expect(run).not.toThrow();
        } finally {
            spy.mockRestore();
        }
    });

    test("does not warn on the shipped EU Sovereign config, which sets useFips false", () => {
        expect(eusovereignTemplate.app.useFips).toBe(false);
        const run = loadConfig(eusovereignTemplate, "eusc-de-east-1");
        expect(warningsMatching(run, FIPS_EUSC_WARNING)).toEqual([]);
    });

    test("does not warn in GovCloud, whose shipped template sets useFips true", () => {
        // Control: proves the rule is keyed on the partition and not on app.govCloud.enabled, which
        // both restricted templates set.
        expect(govcloudTemplate.app.useFips).toBe(true);
        const run = loadConfig(govcloudTemplate, "us-gov-west-1");
        expect(warningsMatching(run, FIPS_EUSC_WARNING)).toEqual([]);
    });

    test("does not warn in the commercial partition", () => {
        const run = loadConfig(commercialTemplate, "us-east-1", (c) => {
            c.app.useFips = true;
        });
        expect(warningsMatching(run, FIPS_EUSC_WARNING)).toEqual([]);
    });
});

describe("the ConfigBuilder mirrors the useFips EU Sovereign warning", () => {
    const fired = (cfg: ReturnType<typeof makeDefaultConfig>) =>
        evaluateRules(cfg).filter((rule) => rule.id === "fips-not-in-eusovereign");

    test("raises it as a warning for useFips true in eusc-de-east-1", () => {
        const cfg = makeDefaultConfig("eusovereign");
        cfg.app.useFips = true;
        const rules = fired(cfg);
        expect(rules).toHaveLength(1);
        expect(rules[0].severity).toBe("warning");
    });

    test("is silent on the EU Sovereign preset, which sets useFips false", () => {
        expect(fired(makeDefaultConfig("eusovereign"))).toEqual([]);
    });

    test("is silent on the GovCloud preset with a GovCloud region", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = "us-gov-west-1";
        expect(cfg.app.useFips).toBe(true);
        expect(fired(cfg)).toEqual([]);
    });

    test("is silent while env.region is unset, like every partition rule", () => {
        // The deploy-time region can come from CDK context or the environment, which the builder
        // cannot read, so the partition is unknown.
        const cfg = makeDefaultConfig("eusovereign");
        cfg.app.useFips = true;
        cfg.env.region = null;
        expect(fired(cfg)).toEqual([]);
    });
});

/**
 * **Cross-Region Amazon S3 interface endpoints.** An external asset bucket may be in another Region
 * of the deployment's partition. When Lambdas run in the VPC, VAMS reaches that Region through a
 * cross-Region AWS PrivateLink interface endpoint, which AWS offers in the commercial partition only.
 * `getConfig()` therefore rejects `app.useGlobalVpc.addCrossRegionS3Endpoints: true` together with a
 * cross-Region bucket outside the `aws` partition, naming the flag and both Regions; with the flag
 * `false` the operator supplies the network path and the configuration is accepted. The check is
 * keyed on the resolved partition, not `app.govCloud.enabled`. The commercial case is the control;
 * the no-cross-Region-bucket case proves the flag is inert until such a bucket appears, which is why
 * the commercial template carries it `true`. The GovCloud and EU Sovereign templates ship it `false`,
 * so adding a bucket in another Region to either template is accepted as shipped. A cross-Region
 * DEFAULT bucket is rejected in every partition. The ConfigBuilder's hand-ported rules are asserted from the same arms.
 */
const CROSS_REGION_ENDPOINT_MESSAGE =
    /app\.useGlobalVpc\.addCrossRegionS3Endpoints is true, but cross-Region AWS PrivateLink to Amazon S3 is available in the commercial partition only/;
const CROSS_REGION_ENDPOINT_RULE_ID = "cross-region-s3-endpoints-commercial-only";
const CROSS_REGION_DEFAULT_RULE_ID = "external-bucket-default-must-be-deployment-region";
const CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID = "cross-region-bucket-isolated-lambdas-no-endpoint";

describe("cross-Region S3 interface endpoint partition gate", () => {
    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    const withCrossRegionBucket =
        (bucketRegion: string, partition: string, extra?: (c: any) => void) => (c: any) => {
            c.app.assetBuckets.externalAssetBuckets = [
                {
                    bucketArn: `arn:${partition}:s3:::remote-assets`,
                    baseAssetsPrefix: "/",
                    defaultSyncDatabaseId: "remote",
                    bucketRegion,
                },
            ];
            extra?.(c);
        };

    const restrictedArms: [string, string, string, () => unknown][] = [
        ["us-gov-west-1", "aws-us-gov", "us-gov-east-1", () => govcloudTemplate],
        ["eusc-de-east-1", "aws-eusc", "eusc-de-west-1", () => eusovereignTemplate],
    ];

    test.each(restrictedArms)(
        "%s (%s) rejects the flag true with a bucket in %s",
        (region, partition, bucketRegion, base) => {
            const run = loadConfig(
                base(),
                region,
                withCrossRegionBucket(bucketRegion, partition, (c) => {
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
                })
            );
            expect(run).toThrow(CROSS_REGION_ENDPOINT_MESSAGE);
        }
    );

    test.each(restrictedArms)(
        "%s (%s) names the flag and both Regions in the error",
        (region, partition, bucketRegion, base) => {
            const run = loadConfig(
                base(),
                region,
                withCrossRegionBucket(bucketRegion, partition, (c) => {
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
                })
            );
            expect(run).toThrow(
                new RegExp(
                    `addCrossRegionS3Endpoints[\\s\\S]*'${bucketRegion}'[\\s\\S]*'${region}'[\\s\\S]*\\(${partition}\\)[\\s\\S]*Set app\\.useGlobalVpc\\.addCrossRegionS3Endpoints to false`
                )
            );
        }
    );

    test.each(restrictedArms)(
        "%s (%s) treats an omitted flag as true (the backward-compatible default)",
        (region, partition, bucketRegion, base) => {
            const run = loadConfig(
                base(),
                region,
                withCrossRegionBucket(bucketRegion, partition, (c) => {
                    delete c.app.useGlobalVpc.addCrossRegionS3Endpoints;
                })
            );
            expect(run).toThrow(CROSS_REGION_ENDPOINT_MESSAGE);
        }
    );

    test.each(restrictedArms)(
        "%s (%s) accepts the flag false with a bucket in %s",
        (region, partition, bucketRegion, base) => {
            const run = loadConfig(
                base(),
                region,
                withCrossRegionBucket(bucketRegion, partition, (c) => {
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                })
            );
            expect(run).not.toThrow();
        }
    );

    test.each(restrictedArms)(
        "%s (%s) accepts a bucket in %s added to the shipped template as it ships",
        (region, partition, bucketRegion, base) => {
            // The template's own default must not be the value getConfig() refuses there.
            expect((base() as any).app.useGlobalVpc.addCrossRegionS3Endpoints).toBe(false);
            const run = loadConfig(base(), region, withCrossRegionBucket(bucketRegion, partition));
            expect(run).not.toThrow();
        }
    );

    test.each(restrictedArms)(
        "%s (%s) accepts the shipped template, whose flag is inert without a cross-Region bucket",
        (region, _partition, _bucketRegion, base) => {
            const run = loadConfig(base(), region);
            expect(run).not.toThrow(CROSS_REGION_ENDPOINT_MESSAGE);
        }
    );

    test("the commercial partition accepts the flag true with a cross-Region bucket", () => {
        // Control: proves the rule is scoped to restricted partitions rather than always firing.
        const run = loadConfig(
            commercialTemplate,
            "us-west-2",
            withCrossRegionBucket("us-east-1", "aws", (c) => {
                c.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
            })
        );
        expect(run).not.toThrow();
    });

    test("the commercial partition resolves an omitted flag to true", () => {
        const run = loadConfig(commercialTemplate, "us-west-2", (c) => {
            delete c.app.useGlobalVpc.addCrossRegionS3Endpoints;
        });
        expect(run().app.useGlobalVpc.addCrossRegionS3Endpoints).toBe(true);
    });

    test("a cross-Region default bucket is rejected in the commercial partition too", () => {
        const run = loadConfig(
            commercialTemplate,
            "us-west-2",
            withCrossRegionBucket("us-east-1", "aws", (c) => {
                c.app.assetBuckets.externalAssetBuckets[0].isDefault = true;
            })
        );
        expect(run).toThrow(
            /is marked isDefault but is in 'us-east-1' while the deployment is in 'us-west-2'/
        );
    });

    test("warns, rather than rejects, for in-VPC Lambdas with the flag false and a cross-Region bucket", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            const run = loadConfig(
                commercialTemplate,
                "us-west-2",
                withCrossRegionBucket("us-east-1", "aws", (c) => {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.useGlobalVpc.useForAllLambdas = true;
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                    // In-VPC Lambdas cannot use a public Serverless collection (an unrelated rule).
                    c.app.openSearch.useServerless.allowPublic = false;
                })
            );
            expect(run).not.toThrow();
            expect(
                warn.mock.calls.some((call) =>
                    /addCrossRegionS3Endpoints is false, but external asset buckets are configured in 'us-east-1'/.test(
                        String(call[0])
                    )
                )
            ).toBe(true);
        } finally {
            warn.mockRestore();
        }
    });

    test("does not warn when the flag is true", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            loadConfig(
                commercialTemplate,
                "us-west-2",
                withCrossRegionBucket("us-east-1", "aws", (c) => {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.useGlobalVpc.useForAllLambdas = true;
                    c.app.openSearch.useServerless.allowPublic = false;
                })
            )();
            expect(
                warn.mock.calls.some((call) =>
                    /addCrossRegionS3Endpoints is false/.test(String(call[0]))
                )
            ).toBe(false);
        } finally {
            warn.mockRestore();
        }
    });

    // #2112: the search and indexer Lambdas also run in the VPC for a provisioned OpenSearch domain
    // or a private Serverless collection, with useForAllLambdas false. Those deployments got no
    // warning, and their file-indexer records timed out and were redriven (#2112).
    test("warns for a private Serverless collection with useForAllLambdas false (#2112)", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            const run = loadConfig(
                commercialTemplate,
                "us-west-2",
                withCrossRegionBucket("us-east-1", "aws", (c) => {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.useGlobalVpc.useForAllLambdas = false;
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                    c.app.openSearch.useServerless.enabled = true;
                    c.app.openSearch.useServerless.allowPublic = false;
                })
            );
            expect(run).not.toThrow();
            const message = warn.mock.calls
                .map(String)
                .find((call) => /addCrossRegionS3Endpoints is false/.test(call));
            expect(message).toBeDefined();
            // Names the affected Lambdas, both fixes, and the dead-letter redrive (#2112).
            expect(message).toMatch(/the search and indexing Lambdas run in the VPC/);
            // Only those Lambdas are in the VPC; uploads and downloads still work.
            expect(message).toMatch(/indexing and search of those buckets fail/);
            expect(message).not.toMatch(/uploads, downloads and indexing/);
            expect(message).toMatch(/turn app\.useGlobalVpc\.addCrossRegionS3Endpoints on/);
            expect(message).toMatch(
                /redrive the file indexer and vector indexer dead-letter queues/
            );
            // It is not the useForAllLambdas case, so it must not say so.
            expect(message).not.toMatch(/useForAllLambdas is true/);
        } finally {
            warn.mockRestore();
        }
    });

    test("warns for a provisioned OpenSearch domain with useForAllLambdas false (#2112)", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            const run = loadConfig(
                commercialTemplate,
                "us-west-2",
                withCrossRegionBucket("us-east-1", "aws", (c) => {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.useGlobalVpc.useForAllLambdas = false;
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                    // Exactly one OpenSearch method (config.ts rejects both).
                    c.app.openSearch.useServerless.enabled = false;
                    c.app.openSearch.useProvisioned.enabled = true;
                })
            );
            expect(run).not.toThrow();
            expect(
                warn.mock.calls.some(
                    (call) =>
                        /the search and indexing Lambdas run in the VPC/.test(String(call[0])) &&
                        /indexing and search of those buckets fail/.test(String(call[0])) &&
                        /addCrossRegionS3Endpoints is false/.test(String(call[0]))
                )
            ).toBe(true);
        } finally {
            warn.mockRestore();
        }
    });

    // Outside the commercial partition getConfig() rejects addCrossRegionS3Endpoints with a
    // cross-Region bucket (the error above), so the warning must not offer it as a fix there:
    // the only fix is the VPC's own path. Both VPC placements, both restricted partitions.
    test.each(restrictedArms)(
        "%s (%s) does not offer the flag as a fix, for useForAllLambdas and for search only",
        (region, partition, bucketRegion, base) => {
            const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
            try {
                // The same shape as the config the preset helpers hand to their callbacks.
                const arms: [string, (c: ReturnType<typeof makeDefaultConfig>) => void][] = [
                    ["useForAllLambdas", (c) => (c.app.useGlobalVpc.useForAllLambdas = true)],
                    [
                        "search only",
                        (c) => {
                            c.app.useGlobalVpc.useForAllLambdas = false;
                            // Both restricted templates ship a provisioned OpenSearch domain, so
                            // their search and indexer Lambdas run in the VPC as it is.
                        },
                    ],
                ];
                for (const [label, extra] of arms) {
                    warn.mockClear();
                    const run = loadConfig(
                        base(),
                        region,
                        withCrossRegionBucket(bucketRegion, partition, (c) => {
                            c.app.useGlobalVpc.enabled = true;
                            c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                            c.app.openSearch.useServerless.allowPublic = false;
                            extra(c);
                        })
                    );
                    expect(run).not.toThrow();
                    const message = warn.mock.calls
                        .map(String)
                        .find((call) => /addCrossRegionS3Endpoints is false/.test(call));
                    expect(message).toBeDefined();
                    // The label prefixes the value so a failure names the arm that produced it.
                    expect(`${label}: ${message}`).not.toMatch(
                        /turn app\.useGlobalVpc\.addCrossRegionS3Endpoints on/
                    );
                    // It still names the fix that works there.
                    expect(message).toMatch(/give the VPC its own path/);
                    // And the impact that fits the arm: every Lambda in the VPC, or search only.
                    expect(message).toMatch(
                        label === "useForAllLambdas"
                            ? /uploads, downloads and indexing of those buckets fail/
                            : /indexing and search of those buckets fail/
                    );
                }
            } finally {
                warn.mockRestore();
            }
        }
    );

    // A private Serverless collection requires the VPC (config.ts rejects it otherwise), so the
    // control with no Lambda in the VPC is a public collection with useForAllLambdas false.
    test("does not warn when no Lambda runs in the VPC", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            const run = loadConfig(
                commercialTemplate,
                "us-west-2",
                withCrossRegionBucket("us-east-1", "aws", (c) => {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.useGlobalVpc.useForAllLambdas = false;
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                    c.app.openSearch.useServerless.enabled = true;
                    c.app.openSearch.useServerless.allowPublic = true;
                    c.app.openSearch.useProvisioned.enabled = false;
                })
            );
            expect(run).not.toThrow();
            expect(
                warn.mock.calls.some((call) =>
                    /addCrossRegionS3Endpoints is false/.test(String(call[0]))
                )
            ).toBe(false);
        } finally {
            warn.mockRestore();
        }
    });

    test("the useForAllLambdas warning keeps its original wording", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            loadConfig(
                commercialTemplate,
                "us-west-2",
                withCrossRegionBucket("us-east-1", "aws", (c) => {
                    c.app.useGlobalVpc.enabled = true;
                    c.app.useGlobalVpc.useForAllLambdas = true;
                    c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
                    c.app.openSearch.useServerless.allowPublic = false;
                })
            )();
            const message = warn.mock.calls
                .map(String)
                .find((call) => /addCrossRegionS3Endpoints is false/.test(call));
            expect(message).toMatch(
                /^Configuration Warning: app\.useGlobalVpc\.useForAllLambdas is true and app\.useGlobalVpc\.addCrossRegionS3Endpoints is false/
            );
            // The impact names every Lambda, because all of them run in the VPC here.
            expect(message).toMatch(/uploads, downloads and indexing of those buckets fail/);
        } finally {
            warn.mockRestore();
        }
    });
});

describe("ConfigBuilder mirror of the cross-Region S3 endpoint rules", () => {
    const ruleIds = (cfg: ReturnType<typeof makeDefaultConfig>) =>
        evaluateRules(cfg)
            .map((rule) => rule.id)
            .filter((id) =>
                [
                    CROSS_REGION_ENDPOINT_RULE_ID,
                    CROSS_REGION_DEFAULT_RULE_ID,
                    CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID,
                ].includes(id)
            );

    const withBucket = (
        cfg: ReturnType<typeof makeDefaultConfig>,
        bucketRegion: string,
        partition: string,
        isDefault = false
    ) => {
        (cfg.app.assetBuckets as any).externalAssetBuckets = [
            {
                bucketArn: `arn:${partition}:s3:::remote-assets`,
                baseAssetsPrefix: "/",
                defaultSyncDatabaseId: "remote",
                bucketRegion,
                isDefault,
            },
        ];
        return cfg;
    };

    test.each([
        ["govcloud", "us-gov-west-1", "us-gov-east-1", "aws-us-gov"],
        ["eusovereign", "eusc-de-east-1", "eusc-de-west-1", "aws-eusc"],
    ])(
        "%s preset reports the endpoint rule with the flag true",
        (profile, region, bucketRegion, partition) => {
            const cfg = makeDefaultConfig(profile as any);
            cfg.env.region = region;
            withBucket(cfg, bucketRegion, partition);
            cfg.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
            expect(ruleIds(cfg)).toEqual([CROSS_REGION_ENDPOINT_RULE_ID]);
            const rule = evaluateRules(cfg).find((r) => r.id === CROSS_REGION_ENDPOINT_RULE_ID);
            expect(rule?.severity).toBe("error");
        }
    );

    // Both restricted presets ship with a provisioned OpenSearch domain, so their search and
    // indexer Lambdas run in the VPC with useForAllLambdas false (#2112). With the flag false and
    // a cross-Region bucket, the endpoint rule must not fire (the flag is false) and the warning
    // must: those Lambdas have no route to Amazon S3 in the bucket's Region.
    test.each([
        ["govcloud", "us-gov-west-1", "us-gov-east-1", "aws-us-gov"],
        ["eusovereign", "eusc-de-east-1", "eusc-de-west-1", "aws-eusc"],
    ])(
        "%s preset as it ships warns, and reports no endpoint rule, with a cross-Region bucket",
        (profile, region, bucketRegion, partition) => {
            const cfg = makeDefaultConfig(profile as any);
            cfg.env.region = region;
            withBucket(cfg, bucketRegion, partition);
            expect(cfg.app.useGlobalVpc.addCrossRegionS3Endpoints).toBe(false);
            expect(cfg.app.openSearch.useProvisioned.enabled).toBe(true);
            expect(ruleIds(cfg)).toEqual([CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID]);
        }
    );

    test("govcloud preset with in-VPC Lambdas and the flag false reports the warning", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = "us-gov-west-1";
        withBucket(cfg, "us-gov-east-1", "aws-us-gov");
        cfg.app.useGlobalVpc.useForAllLambdas = true;
        cfg.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
        expect(ruleIds(cfg)).toEqual([CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID]);
        const rule = evaluateRules(cfg).find(
            (r) => r.id === CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID
        );
        expect(rule?.severity).toBe("warning");
    });

    test("commercial preset reports nothing for a cross-Region bucket with the flag true", () => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "us-west-2";
        withBucket(cfg, "us-east-1", "aws");
        expect(ruleIds(cfg)).toEqual([]);
    });

    test("commercial preset reports the default-bucket rule for a cross-Region default bucket", () => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "us-west-2";
        withBucket(cfg, "us-east-1", "aws", true);
        expect(ruleIds(cfg)).toEqual([CROSS_REGION_DEFAULT_RULE_ID]);
    });

    test("stays silent without a cross-Region bucket", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = "us-gov-west-1";
        withBucket(cfg, "us-gov-west-1", "aws-us-gov");
        expect(ruleIds(cfg)).toEqual([]);
    });

    test("stays silent while the Region is unset", () => {
        const cfg = makeDefaultConfig("govcloud");
        (cfg.env as any).region = null;
        withBucket(cfg, "us-gov-east-1", "aws-us-gov", true);
        expect(ruleIds(cfg)).toEqual([]);
    });

    // #2112: the rule follows the search Lambdas' placement, not only useForAllLambdas.
    test("reports the warning for a private Serverless collection with useForAllLambdas false (#2112)", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = "us-gov-west-1";
        withBucket(cfg, "us-gov-east-1", "aws-us-gov");
        cfg.app.useGlobalVpc.enabled = true;
        cfg.app.useGlobalVpc.useForAllLambdas = false;
        cfg.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
        cfg.app.openSearch.useServerless.enabled = true;
        cfg.app.openSearch.useServerless.allowPublic = false;
        expect(ruleIds(cfg)).toEqual([CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID]);
        const rule = evaluateRules(cfg).find(
            (r) => r.id === CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID
        );
        expect(rule?.severity).toBe("warning");
        expect(rule?.message).toMatch(
            /redrive the file indexer and vector indexer dead-letter queues/
        );
        // One message serves every partition and both placements. It must not tell a restricted
        // partition to turn the flag on, which getConfig() rejects there, so the flag is offered
        // only as the commercial-partition alternative to the VPC's own path.
        expect(rule?.message).not.toMatch(
            /To fix it, turn app\.useGlobalVpc\.addCrossRegionS3Endpoints on/
        );
        expect(rule?.message).toMatch(
            /To fix it, give the VPC its own path to Amazon S3 in that Region; in the commercial partition, app\.useGlobalVpc\.addCrossRegionS3Endpoints can instead be turned on/
        );
        // With useForAllLambdas false only indexing and search fail.
        expect(rule?.message).toMatch(
            /indexing and search of that bucket fail \(and with app\.useGlobalVpc\.useForAllLambdas, its uploads and downloads too\)/
        );
    });

    test("stays silent for a public Serverless collection with useForAllLambdas false (#2112)", () => {
        const cfg = makeDefaultConfig("govcloud");
        cfg.env.region = "us-gov-west-1";
        withBucket(cfg, "us-gov-east-1", "aws-us-gov");
        cfg.app.useGlobalVpc.enabled = true;
        cfg.app.useGlobalVpc.useForAllLambdas = false;
        cfg.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
        cfg.app.openSearch.useProvisioned.enabled = false;
        cfg.app.openSearch.useServerless.enabled = true;
        cfg.app.openSearch.useServerless.allowPublic = true;
        expect(ruleIds(cfg)).toEqual([]);
    });
});

/**
 * **The Blender agent's Bedrock model.** The Image to 3D Blender agent reasons with a Bedrock model, and
 * which models an account may invoke differs by partition and by entitlement, so the model id follows the
 * labeling pipeline's rule: the commercial template carries one, the restricted-partition templates ship it
 * empty, `getConfig()` rejects an enabled agent with no model id in every partition, and rejects an
 * inference-profile prefix the partition does not offer (`validateBedrockProfilePrefix`). The model id is
 * deployment configuration only; no template offers it per run. The ConfigBuilder's hand-ported rules are
 * asserted from the same arms.
 */
const AGENT_MODEL_REQUIRED_MESSAGE =
    /useImageTo3d\.models\.blenderagent\.bedrockModelId must be set when the Blender agent is enabled/;
const AGENT_MODEL_PREFIX_MESSAGE =
    /useImageTo3d\.models\.blenderagent\.bedrockModelId is "[^"]+", whose "[a-z-]+\." cross-Region inference-profile prefix exists only in the commercial partition/;
const AGENT_MODEL_RULE_ID = "imageto3d-blenderagent-model-id";
const AGENT_MODEL_PREFIX_RULE_ID = "imageto3d-blenderagent-model-id-prefix-partition";

/** Enable the Blender agent; `modelId` replaces the template's value when given. */
const enableBlenderAgent = (modelId?: string) => (c: any) => {
    const imageTo3d = c.app.pipelines.useImageTo3d;
    c.app.useGlobalVpc.enabled = true;
    imageTo3d.enabled = true;
    imageTo3d.huggingFaceToken = "hf_test_token";
    imageTo3d.models.blenderagent.enabled = true;
    if (modelId !== undefined) {
        imageTo3d.models.blenderagent.bedrockModelId = modelId;
    }
};

describe("the Blender agent's Bedrock model id", () => {
    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    test("accepts the commercial template's model id in the commercial partition", () => {
        // The whole call must pass, so the shipped value is a deployable one.
        const run = loadConfig(commercialTemplate, "us-west-2", enableBlenderAgent());
        expect(run).not.toThrow();
    });

    test("ships a model id in the commercial template and none in the restricted ones", () => {
        const agentModel = (t: any) =>
            t.app.pipelines.useImageTo3d.models.blenderagent.bedrockModelId;
        expect(agentModel(commercialTemplate)).toMatch(/^global\./);
        expect(agentModel(govcloudTemplate)).toBe("");
        expect(agentModel(eusovereignTemplate)).toBe("");
    });

    test("rejects an enabled agent with no model id in the commercial partition", () => {
        // No default is assigned: the operator sees the field rather than inheriting a model.
        const run = loadConfig(commercialTemplate, "us-west-2", enableBlenderAgent(""));
        expect(run).toThrow(AGENT_MODEL_REQUIRED_MESSAGE);
    });

    test.each([
        [govcloudTemplate, "us-gov-west-1"],
        [eusovereignTemplate, "eusc-de-east-1"],
    ])(
        "rejects an enabled agent with the restricted template's blank model id (%#)",
        (base, region) => {
            const run = loadConfig(base, region, enableBlenderAgent());
            expect(run).toThrow(AGENT_MODEL_REQUIRED_MESSAGE);
        }
    );

    test("treats the UNDEFINED placeholder as no model id", () => {
        const run = loadConfig(govcloudTemplate, "us-gov-west-1", enableBlenderAgent("UNDEFINED"));
        expect(run).toThrow(AGENT_MODEL_REQUIRED_MESSAGE);
    });

    test.each(["global.openai.gpt-6-astra", "eu.openai.gpt-6-astra", "jp.openai.gpt-6-astra"])(
        "rejects the commercial-only profile %s in GovCloud",
        (modelId) => {
            const run = loadConfig(govcloudTemplate, "us-gov-west-1", enableBlenderAgent(modelId));
            expect(run).toThrow(AGENT_MODEL_PREFIX_MESSAGE);
        }
    );

    test("accepts a model id offered in the partition", () => {
        const run = loadConfig(
            govcloudTemplate,
            "us-gov-west-1",
            enableBlenderAgent("us-gov.example.model-v1")
        );
        expect(run).not.toThrow(AGENT_MODEL_REQUIRED_MESSAGE);
        expect(run).not.toThrow(AGENT_MODEL_PREFIX_MESSAGE);
    });

    test("stays silent while the agent is disabled", () => {
        const run = loadConfig(govcloudTemplate, "us-gov-west-1", (c) => {
            enableBlenderAgent()(c);
            c.app.pipelines.useImageTo3d.models.blenderagent.enabled = false;
        });
        expect(run).not.toThrow(AGENT_MODEL_REQUIRED_MESSAGE);
    });
});

describe("ConfigBuilder mirror of the Blender agent model id rules", () => {
    /** The agent model-id rules the ConfigBuilder reports for a preset in `region`. */
    const agentModelRuleIds = (
        profile: "commercial" | "govcloud" | "eusovereign",
        region: string,
        modelId?: string,
        enabled = true
    ) => {
        const cfg = makeDefaultConfig(profile);
        cfg.env.region = region;
        enableBlenderAgent(modelId)(cfg);
        cfg.app.pipelines.useImageTo3d.models.blenderagent.enabled = enabled;
        return evaluateRules(cfg)
            .map((rule) => rule.id)
            .filter((id) => id === AGENT_MODEL_RULE_ID || id === AGENT_MODEL_PREFIX_RULE_ID);
    };

    test.each([
        ["commercial", "us-west-2", undefined, []],
        ["commercial", "us-west-2", "", [AGENT_MODEL_RULE_ID]],
        ["govcloud", "us-gov-west-1", undefined, [AGENT_MODEL_RULE_ID]],
        ["eusovereign", "eusc-de-east-1", undefined, [AGENT_MODEL_RULE_ID]],
        ["govcloud", "us-gov-west-1", "global.openai.gpt-6-astra", [AGENT_MODEL_PREFIX_RULE_ID]],
        ["govcloud", "us-gov-west-1", "us-gov.example.model-v1", []],
    ] as const)(
        "%s preset in %s with model id %j reports %j",
        (profile, region, modelId, expected) => {
            expect(agentModelRuleIds(profile, region, modelId)).toEqual(expected);
        }
    );

    test("stays silent while the agent is disabled", () => {
        expect(agentModelRuleIds("govcloud", "us-gov-west-1", undefined, false)).toEqual([]);
    });
});

/**
 * GenAI CAD STEP agent internet research (issue #1703). With research on, the agent sends search
 * queries written from a run's design prompt to third-party web search engines and fetches public web
 * pages, so the data leaves AWS and the partition. Research is off by default everywhere, and
 * `getConfig()` refuses it in the GovCloud and EU Sovereign partitions whether or not the pipeline is
 * enabled. The commercial partition is the control.
 */
const RESEARCH_REFUSED_MESSAGE =
    /app\.pipelines\.useGenAiCadStepAgent\.allowInternetResearch is true while deploying to the '(aws-us-gov|aws-eusc)' partition/;

describe("CAD STEP agent internet research", () => {
    const allowResearch = (c: any) => {
        c.app.pipelines.useGenAiCadStepAgent.allowInternetResearch = true;
    };

    test.each([
        ["commercial", commercialTemplate],
        ["GovCloud", govcloudTemplate],
        ["EU Sovereign", eusovereignTemplate],
    ])("the %s template ships it off", (_name, template) => {
        expect((template as any).app.pipelines.useGenAiCadStepAgent.allowInternetResearch).toBe(
            false
        );
    });

    test("a config that leaves it unset resolves to off", () => {
        const config = loadConfig(commercialTemplate, "us-east-1", (c) => {
            delete c.app.pipelines.useGenAiCadStepAgent.allowInternetResearch;
        })();
        expect(config.app.pipelines.useGenAiCadStepAgent.allowInternetResearch).toBe(false);
    });

    test.each([
        ["GovCloud", govcloudTemplate, "us-gov-west-1"],
        ["EU Sovereign", eusovereignTemplate, "eusc-de-east-1"],
    ])("%s refuses it, even with the pipeline disabled", (_name, template, region) => {
        expect(loadConfig(template, region, allowResearch)).toThrow(RESEARCH_REFUSED_MESSAGE);
    });

    test.each([
        ["GovCloud", govcloudTemplate, "us-gov-west-1"],
        ["EU Sovereign", eusovereignTemplate, "eusc-de-east-1"],
    ])("%s accepts the shipped value", (_name, template, region) => {
        expect(loadConfig(template, region)).not.toThrow();
    });

    test("the commercial partition still allows it when the operator turns it on", () => {
        const config = loadConfig(commercialTemplate, "us-east-1", allowResearch)();
        expect(config.app.pipelines.useGenAiCadStepAgent.allowInternetResearch).toBe(true);
    });
});

describe("the ConfigBuilder mirrors the CAD STEP research refusal", () => {
    const fired = (cfg: ReturnType<typeof makeDefaultConfig>) =>
        evaluateRules(cfg).filter(
            (rule) => rule.id === "cad-step-agent-research-off-in-restricted-partitions"
        );

    test.each(["govcloud", "eusovereign"] as const)(
        "the %s preset ships research off and raises nothing",
        (preset) => {
            const cfg = makeDefaultConfig(preset);
            if (preset === "govcloud") cfg.env.region = "us-gov-west-1";
            expect(cfg.app.pipelines.useGenAiCadStepAgent.allowInternetResearch).toBe(false);
            expect(fired(cfg)).toEqual([]);
        }
    );

    test.each([
        ["govcloud", "us-gov-west-1"],
        ["eusovereign", "eusc-de-east-1"],
    ] as const)("raises an error for research on in the %s preset", (preset, region) => {
        const cfg = makeDefaultConfig(preset);
        cfg.env.region = region;
        cfg.app.pipelines.useGenAiCadStepAgent.allowInternetResearch = true;
        const rules = fired(cfg);
        expect(rules).toHaveLength(1);
        expect(rules[0].severity).toBe("error");
    });

    test("is silent in the commercial preset with research on", () => {
        const cfg = makeDefaultConfig("commercial");
        cfg.env.region = "us-east-1";
        cfg.app.pipelines.useGenAiCadStepAgent.allowInternetResearch = true;
        expect(fired(cfg)).toEqual([]);
    });
});

describe("unsafe-eval-restricted-partition-warn", () => {
    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    const UNSAFE_EVAL_WARNING =
        "Configuration Warning: app.webUi.allowUnsafeEvalFeatures is true in a restricted partition. It adds " +
        "'unsafe-eval' to the web app's script-src for the viewers restricted to ALLOWUNSAFEEVAL; confirm that the " +
        "partition's accreditation permits it.";
    const evalWarnings = (base: unknown, region: string, allow: boolean): string[] => {
        const run = loadConfig(base, region, (c) => {
            c.app.webUi.allowUnsafeEvalFeatures = allow;
        });
        const spy = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            run();
            return spy.mock.calls
                .map((a) => a.map(String).join(" "))
                .filter((m) => m === UNSAFE_EVAL_WARNING);
        } finally {
            spy.mockRestore();
        }
    };

    test.each([
        ["us-gov-west-1", govcloudTemplate],
        ["eusc-de-east-1", eusovereignTemplate],
    ])("%s warns once with the flag true", (region, base) => {
        expect(evalWarnings(base, region, true)).toHaveLength(1);
    });

    test.each([
        ["us-gov-west-1", govcloudTemplate],
        ["eusc-de-east-1", eusovereignTemplate],
    ])("%s is silent with the flag false", (region, base) => {
        expect(evalWarnings(base, region, false)).toEqual([]);
    });

    test("the commercial template is silent with the flag true", () => {
        expect(evalWarnings(commercialTemplate, "us-east-1", true)).toEqual([]);
    });

    const ruleFor = (profile: "commercial" | "govcloud" | "eusovereign", allow: boolean) => {
        const cfg = makeDefaultConfig(profile);
        cfg.app.webUi.allowUnsafeEvalFeatures = allow;
        return evaluateRules(cfg).filter((r) => r.id === "unsafe-eval-restricted-partition-warn");
    };

    test.each([["govcloud"], ["eusovereign"]] as const)(
        "the ConfigBuilder rule fires once on %s with the flag true",
        (profile) => {
            const rules = ruleFor(profile, true);
            expect(rules).toHaveLength(1);
            expect(rules[0].severity).toBe("warning");
            expect(rules[0].fieldPaths).toEqual([
                "app.webUi.allowUnsafeEvalFeatures",
                "app.govCloud.enabled",
            ]);
        }
    );

    test("the ConfigBuilder rule is silent with the flag false and on commercial", () => {
        expect(ruleFor("govcloud", false)).toEqual([]);
        expect(ruleFor("eusovereign", false)).toEqual([]);
        expect(ruleFor("commercial", true)).toEqual([]);
    });
});

// #1735: the Regions a bucket may be registered in at run time need the same VPC path to Amazon S3
// as an external bucket in another Region: the shared run-time bucket sync functions (in the VPC
// under useForAllLambdas) and the search and indexer Lambdas read those buckets.
const RUNTIME_REGIONS_WARNING =
    /buckets may be registered at run time in 'us-west-2' \(app\.assetBuckets\.runtimeRegistration\.regions\)/;

describe("run-time bucket Regions without a VPC path to Amazon S3 warn", () => {
    afterEach(() => {
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    const inVpcWithoutEndpoints =
        (enabled: boolean, regions: string[], useForAllLambdas = true) =>
        (c: any) => {
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = useForAllLambdas;
            c.app.useGlobalVpc.addVpcEndpoints = true;
            c.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
            // Every Lambda in the VPC needs a private collection (a getConfig() rule of its own).
            if (c.app.openSearch?.useServerless) c.app.openSearch.useServerless.allowPublic = false;
            c.app.assetBuckets.externalAssetBuckets = [];
            c.app.assetBuckets.runtimeRegistration = { enabled, regions, maxBuckets: 25 };
        };

    test("getConfig() warns when run-time buckets may be in another Region", () => {
        const run = loadConfig(
            commercialTemplate,
            "us-east-1",
            inVpcWithoutEndpoints(true, ["us-west-2"])
        );
        const warnings = warningsMatching(run, RUNTIME_REGIONS_WARNING);
        expect(warnings).toHaveLength(1);
        expect(warnings[0]).toMatch(/app\.useGlobalVpc\.addCrossRegionS3Endpoints is false/);
    });

    test("no warning with the switch off, or with no other Region", () => {
        const off = loadConfig(
            commercialTemplate,
            "us-east-1",
            inVpcWithoutEndpoints(false, ["us-west-2"])
        );
        expect(warningsMatching(off, /registered at run time/)).toEqual([]);
        const noOtherRegion = loadConfig(
            commercialTemplate,
            "us-east-1",
            inVpcWithoutEndpoints(true, [])
        );
        expect(warningsMatching(noOtherRegion, /registered at run time/)).toEqual([]);
    });

    test("no warning when the cross-Region endpoints are created", () => {
        const run = loadConfig(commercialTemplate, "us-east-1", (c) => {
            inVpcWithoutEndpoints(true, ["us-west-2"])(c);
            c.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
        });
        expect(warningsMatching(run, /registered at run time/)).toEqual([]);
    });

    test("the ConfigBuilder mirrors it in the cross-Region no-endpoint warning", () => {
        const cfg = makeDefaultConfig("commercial" as any);
        cfg.env.region = "us-east-1";
        inVpcWithoutEndpoints(true, ["us-west-2"])(cfg);
        const fired = evaluateRules(cfg).filter(
            (r) => r.id === CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID
        );
        expect(fired).toHaveLength(1);
        expect(fired[0].severity).toBe("warning");
        (cfg.app.assetBuckets as any).runtimeRegistration.enabled = false;
        expect(
            evaluateRules(cfg).filter((r) => r.id === CROSS_REGION_NO_ENDPOINT_WARNING_RULE_ID)
        ).toEqual([]);
    });
});
