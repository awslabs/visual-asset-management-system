/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `getConfig()` rules for app.uploadSessions (resumable upload sessions, #1528), and their ConfigBuilder
 * mirror.
 *
 * An absent block (a deployment upgraded from a config.json without it) resolves to the defaults, each
 * key is checked for type and bounds (valid, both boundaries, invalid), an unknown key is refused, and
 * the per-session byte limit cannot exceed the per-user one. The shipped templates carry the defaults.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import defaultConfig from "../../config/config.json";
import { newTestApp } from "../support/testApp";
import { RULES } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

function baseConfig(mutate: (config: any) => void = () => undefined): any {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = "us-east-1";
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    mutate(config);
    return config;
}

function resolve(config: any): () => Config.Config {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

function builderViolations(config: any): string[] {
    return RULES.filter((rule) => rule.id.startsWith("upload-sessions-"))
        .filter((rule) => rule.appliesWhen(config))
        .map((rule) => rule.id);
}

const NUMERIC_KEYS = Object.entries(Config.UPLOAD_SESSIONS_BOUNDS);

describe("app.uploadSessions defaults", () => {
    test("an absent block resolves to the defaults and the feature is on", () => {
        const config = resolve(
            baseConfig((c) => {
                delete c.app.uploadSessions;
            })
        )();
        expect(config.app.uploadSessions).toEqual(Config.UPLOAD_SESSIONS_DEFAULTS);
        expect(Config.isUploadSessionsEnabled(config)).toBe(true);
    });

    test("an empty block resolves to the defaults", () => {
        const config = resolve(
            baseConfig((c) => {
                c.app.uploadSessions = {};
            })
        )();
        expect(config.app.uploadSessions).toEqual(Config.UPLOAD_SESSIONS_DEFAULTS);
    });

    test("a partial block keeps what is set and defaults the rest", () => {
        const config = resolve(
            baseConfig((c) => {
                c.app.uploadSessions = { expiryDays: 14, enabled: false };
            })
        )();
        expect(config.app.uploadSessions).toEqual({
            ...Config.UPLOAD_SESSIONS_DEFAULTS,
            expiryDays: 14,
            enabled: false,
        });
        expect(Config.isUploadSessionsEnabled(config)).toBe(false);
    });

    test("a harness config that skipped getConfig() counts as enabled", () => {
        expect(Config.isUploadSessionsEnabled({ app: {} } as unknown as Config.Config)).toBe(true);
    });

    test.each([
        ["commercial", commercialTemplate],
        ["govcloud", govcloudTemplate],
        ["eusovereign", eusovereignTemplate],
        ["config.json", defaultConfig],
    ])("the %s file carries the defaults", (_name, file) => {
        expect((file as any).app.uploadSessions).toEqual(Config.UPLOAD_SESSIONS_DEFAULTS);
    });

    test("the defaults are the spec values", () => {
        expect(Config.UPLOAD_SESSIONS_DEFAULTS).toEqual({
            enabled: true,
            expiryDays: 7,
            maxOpenSessionsPerUser: 25,
            defaultPartSizeMiB: 32,
            maxFilesPerSession: 10000,
            maxSessionBytesGiB: 10240,
            maxOpenBytesPerUserGiB: 51200,
            urlExpirySeconds: 3600,
            clientRequestsPerSecond: 5,
            moveMaxConcurrency: 10,
        });
    });
});

describe("app.uploadSessions bounds", () => {
    test.each(NUMERIC_KEYS)("%s accepts both boundaries", (key, bound) => {
        for (const value of [bound.min, bound.max]) {
            const config = resolve(
                baseConfig((c) => {
                    // The per-session limit is checked against the per-user one, so each boundary
                    // of one is tried with the other at its own maximum or minimum.
                    c.app.uploadSessions =
                        key === "maxSessionBytesGiB"
                            ? { [key]: value, maxOpenBytesPerUserGiB: 5242880 }
                            : key === "maxOpenBytesPerUserGiB"
                            ? { [key]: value, maxSessionBytesGiB: 1 }
                            : { [key]: value };
                })
            )();
            expect((config.app.uploadSessions as any)[key]).toBe(value);
        }
    });

    test.each(NUMERIC_KEYS)("%s rejects a value outside its bounds", (key, bound) => {
        for (const value of [bound.min - 1, bound.max + 1]) {
            expect(
                resolve(
                    baseConfig((c) => {
                        c.app.uploadSessions = { [key]: value };
                    })
                )
            ).toThrow(
                new RegExp(
                    `app\\.uploadSessions\\.${key} must be a whole number of .* between ${bound.min} and ${bound.max}`
                )
            );
        }
    });

    test.each(NUMERIC_KEYS)("%s rejects a non-integer and a non-number", (key) => {
        for (const value of [6.5, "7", true, [1], {}]) {
            expect(
                resolve(
                    baseConfig((c) => {
                        c.app.uploadSessions = { [key]: value };
                    })
                )
            ).toThrow(new RegExp(`app\\.uploadSessions\\.${key} must be a whole number`));
        }
    });

    test.each(["yes", 1, "true", []])("enabled rejects %p", (value) => {
        expect(
            resolve(
                baseConfig((c) => {
                    c.app.uploadSessions = { enabled: value };
                })
            )
        ).toThrow(/app\.uploadSessions\.enabled must be true or false/);
    });

    test("an unknown key is refused and the known ones are listed", () => {
        expect(
            resolve(
                baseConfig((c) => {
                    c.app.uploadSessions = { expiryDay: 7 };
                })
            )
        ).toThrow(/app\.uploadSessions\.expiryDay is not a known setting.*expiryDays/);
    });

    test("a non-object block is refused", () => {
        for (const value of ["on", 5, [], true]) {
            expect(
                resolve(
                    baseConfig((c) => {
                        c.app.uploadSessions = value;
                    })
                )
            ).toThrow(/app\.uploadSessions must be an object/);
        }
    });

    test("the per-session byte limit cannot exceed the per-user limit", () => {
        expect(
            resolve(
                baseConfig((c) => {
                    c.app.uploadSessions = { maxSessionBytesGiB: 100, maxOpenBytesPerUserGiB: 99 };
                })
            )
        ).toThrow(/maxSessionBytesGiB \(100\) cannot exceed .*maxOpenBytesPerUserGiB \(99\)/);
        expect(
            resolve(
                baseConfig((c) => {
                    c.app.uploadSessions = { maxSessionBytesGiB: 99, maxOpenBytesPerUserGiB: 99 };
                })
            )
        ).not.toThrow();
        // A default per-session limit follows a lowered per-user limit.
        const lowered = resolve(
            baseConfig((c) => {
                c.app.uploadSessions = { maxOpenBytesPerUserGiB: 500 };
            })
        )();
        expect(lowered.app.uploadSessions.maxSessionBytesGiB).toBe(500);
    });
});

describe("retention rules", () => {
    test("at the default 7 days the rules equal the values the buckets carried before the feature", () => {
        expect(Config.uploadSessionsMultipartAbortDays(7)).toBe(7);
        expect(Config.uploadSessionsStagedExpiryDays(7)).toBe(30);
    });

    test.each([
        [1, 7, 30],
        [7, 7, 30],
        [8, 8, 30],
        [23, 23, 30],
        [24, 24, 31],
        [30, 30, 37],
    ])("expiryDays %i gives abort %i and staged expiry %i", (days, abort, staged) => {
        expect(Config.uploadSessionsMultipartAbortDays(days)).toBe(abort);
        expect(Config.uploadSessionsStagedExpiryDays(days)).toBe(staged);
    });

    test("the staged expiry always outlives the record expiry plus its grace period", () => {
        for (let days = 1; days <= 30; days++) {
            expect(Config.uploadSessionsStagedExpiryDays(days)).toBeGreaterThanOrEqual(
                days + Config.UPLOAD_SESSIONS_TTL_GRACE_DAYS
            );
            expect(Config.uploadSessionsMultipartAbortDays(days)).toBeGreaterThanOrEqual(days);
        }
    });
});

describe("ConfigBuilder mirror", () => {
    test("the shipped defaults raise no upload sessions rule", () => {
        expect(builderViolations(JSON.parse(JSON.stringify(commercialTemplate)))).toEqual([]);
    });

    test.each(NUMERIC_KEYS)("%s: the builder rejects what getConfig() rejects", (key, bound) => {
        for (const value of [bound.min - 1, bound.max + 1]) {
            const config = JSON.parse(JSON.stringify(commercialTemplate));
            config.app.uploadSessions[key] = value;
            expect(builderViolations(config)).toContain(`upload-sessions-${key}-range`);
        }
        for (const value of [bound.min, bound.max]) {
            const config = JSON.parse(JSON.stringify(commercialTemplate));
            config.app.uploadSessions[key] = value;
            expect(builderViolations(config)).not.toContain(`upload-sessions-${key}-range`);
        }
    });

    test("the builder accepts a lowered per-user limit with no per-session value", () => {
        const config = JSON.parse(JSON.stringify(commercialTemplate));
        delete config.app.uploadSessions.maxSessionBytesGiB;
        config.app.uploadSessions.maxOpenBytesPerUserGiB = 500;
        expect(builderViolations(config)).toEqual([]);
    });

    test("the builder rejects a non-boolean enabled and the byte-limit order", () => {
        const config = JSON.parse(JSON.stringify(commercialTemplate));
        config.app.uploadSessions.enabled = "yes";
        config.app.uploadSessions.maxSessionBytesGiB = 60000;
        expect(builderViolations(config)).toEqual(
            expect.arrayContaining([
                "upload-sessions-enabled-boolean",
                "upload-sessions-session-bytes-not-above-user-bytes",
            ])
        );
    });
});
