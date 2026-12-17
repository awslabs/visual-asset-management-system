/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `app.useGlobalVpc.isolatedSubnetCidrMask`, `privateSubnetCidrMask` and `publicSubnetCidrMask` (#2581):
 * defaults filled when absent, and each rejection `getConfig()` makes, naming the key.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { newTestApp } from "../support/testApp";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

function resolve(
    mutate: (c: any) => void,
    template: any = commercialTemplate
): () => Config.Config {
    const config = JSON.parse(JSON.stringify(template));
    if (template === commercialTemplate) config.env.region = "us-east-1";
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    mutate(config);
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

const vpcOn = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    // A public Serverless collection is rejected with the VPC on (an unrelated rule).
    c.app.openSearch.useServerless.allowPublic = false;
};

// An internet-facing ALB in the public subnets adds the private and public groups.
const privateTier = (c: any) => {
    c.app.useCloudFront.enabled = false;
    c.app.useAlb.enabled = true;
    c.app.useAlb.usePublicSubnet = true;
    c.app.useAlb.domainHost = "vams.corp.test";
    c.app.useAlb.certificateArn =
        "arn:aws:acm:us-east-1:123456789012:certificate/0123abcd-0123-abcd-0123-0123456789ab";
};

afterEach(() => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
});

describe("subnet mask defaults", () => {
    test.each([
        ["commercial", commercialTemplate],
        ["govcloud", govcloudTemplate],
        ["eusovereign", eusovereignTemplate],
    ])("the %s template carries /23, /26, /26", (_n, template) => {
        const vpc = (template as any).app.useGlobalVpc;
        expect([
            vpc.isolatedSubnetCidrMask,
            vpc.privateSubnetCidrMask,
            vpc.publicSubnetCidrMask,
        ]).toEqual([23, 26, 26]);
    });

    test("a config that omits the keys gets /23, /26, /26", () => {
        const config = resolve((c) => {
            delete c.app.useGlobalVpc.isolatedSubnetCidrMask;
            delete c.app.useGlobalVpc.privateSubnetCidrMask;
            delete c.app.useGlobalVpc.publicSubnetCidrMask;
        })();
        const vpc = config.app.useGlobalVpc;
        expect([
            vpc.isolatedSubnetCidrMask,
            vpc.privateSubnetCidrMask,
            vpc.publicSubnetCidrMask,
        ]).toEqual([23, 26, 26]);
    });
});

describe("subnet mask validation", () => {
    test("the recommended masks in a /20 are accepted", () => {
        expect(
            resolve((c) => {
                vpcOn(c);
                privateTier(c);
                c.app.useGlobalVpc.vpcCidrRange = "10.1.0.0/20";
                c.app.useGlobalVpc.isolatedSubnetCidrMask = 22;
                c.app.useGlobalVpc.privateSubnetCidrMask = 24;
            })
        ).not.toThrow();
    });

    test.each([
        ["isolatedSubnetCidrMask", 15],
        ["privateSubnetCidrMask", 29],
        ["publicSubnetCidrMask", 24.5],
        ["privateSubnetCidrMask", "26"],
    ])("%s = %p is rejected, naming the key", (key, value) => {
        expect(
            resolve((c) => {
                vpcOn(c);
                c.app.useGlobalVpc[key] = value;
            })
        ).toThrow(
            new RegExp(
                `Configuration Error: app\\.useGlobalVpc\\.${key} must be a whole number from 16 to 28`
            )
        );
    });

    test("an out-of-range mask is rejected with the VPC off as well", () => {
        expect(
            resolve((c) => {
                c.app.useGlobalVpc.enabled = false;
                c.app.useGlobalVpc.publicSubnetCidrMask = 40;
            })
        ).toThrow(/app\.useGlobalVpc\.publicSubnetCidrMask must be a whole number/);
    });

    test("a range that cannot hold the subnets is rejected and the message names the range that fits", () => {
        expect(
            resolve((c) => {
                vpcOn(c);
                c.app.useGlobalVpc.vpcCidrRange = "10.1.0.0/21";
                privateTier(c);
                c.app.useGlobalVpc.isolatedSubnetCidrMask = 22;
                c.app.useGlobalVpc.privateSubnetCidrMask = 24;
            })
        ).toThrow(
            /vpcCidrRange 10\.1\.0\.0\/21 is too small.*The smallest range that fits is a \/20\./
        );
    });

    test("the private and public masks do not count while only the isolated group exists", () => {
        expect(
            resolve((c) => {
                vpcOn(c);
                c.app.useGlobalVpc.vpcCidrRange = "10.1.0.0/22";
                c.app.useGlobalVpc.privateSubnetCidrMask = 16;
                c.app.useGlobalVpc.publicSubnetCidrMask = 16;
            })
        ).not.toThrow();
    });

    test("masks with an imported VPC are rejected; the default masks are not", () => {
        const imported = (c: any) => {
            vpcOn(c);
            c.app.useGlobalVpc.optionalExternalVpcId = "vpc-0123456789abcdef0";
            c.app.useGlobalVpc.optionalExternalIsolatedSubnetIds = "subnet-0a,subnet-0b";
            c.app.useGlobalVpc.optionalExternalPrivateSubnetIds = "subnet-0c,subnet-0d";
            c.app.useGlobalVpc.optionalExternalPublicSubnetIds = "subnet-0e,subnet-0f";
        };
        expect(
            resolve((c) => {
                imported(c);
                c.app.useGlobalVpc.isolatedSubnetCidrMask = 22;
            })
        ).toThrow(/cannot be combined with optionalExternalVpcId/);
        expect(resolve(imported)).not.toThrow();
    });

    test("a public mask longer than /27 is rejected when the ALB uses the public subnets", () => {
        const alb = (mask: number, publicSubnet: boolean) => (c: any) => {
            c.env.region = "us-gov-west-1";
            c.app.useAlb.enabled = true;
            c.app.useAlb.usePublicSubnet = publicSubnet;
            c.app.useAlb.domainHost = "vams.corp.test";
            c.app.useAlb.certificateArn =
                "arn:aws-us-gov:acm:us-gov-west-1:123456789012:certificate/0123abcd-0123-abcd-0123-0123456789ab";
            c.app.useGlobalVpc.publicSubnetCidrMask = mask;
        };
        expect(resolve(alb(28, true), govcloudTemplate)).toThrow(
            /app\.useGlobalVpc\.publicSubnetCidrMask is 28.*\/27 or larger/
        );
        expect(resolve(alb(27, true), govcloudTemplate)).not.toThrow();
        expect(resolve(alb(28, false), govcloudTemplate)).not.toThrow();
    });
    test("an isolated mask longer than /27 is rejected when an internal ALB uses the isolated subnets", () => {
        const internalAlb = (mask: number, publicSubnet: boolean) => (c: any) => {
            c.env.region = "us-gov-west-1";
            c.app.useAlb.enabled = true;
            c.app.useAlb.usePublicSubnet = publicSubnet;
            c.app.useAlb.domainHost = "vams.corp.test";
            c.app.useAlb.certificateArn =
                "arn:aws-us-gov:acm:us-gov-west-1:123456789012:certificate/0123abcd-0123-abcd-0123-0123456789ab";
            c.app.useGlobalVpc.isolatedSubnetCidrMask = mask;
        };
        expect(resolve(internalAlb(28, false), govcloudTemplate)).toThrow(
            /app\.useGlobalVpc\.isolatedSubnetCidrMask is 28.*\/27 or larger/
        );
        expect(resolve(internalAlb(27, false), govcloudTemplate)).not.toThrow();
        expect(resolve(internalAlb(28, true), govcloudTemplate)).not.toThrow();
    });

    test("3 zones with provisioned OpenSearch need the larger range and the message names it", () => {
        const threeZones = (range: string) => (c: any) => {
            vpcOn(c);
            privateTier(c);
            c.app.openSearch.useServerless.enabled = false;
            c.app.openSearch.useProvisioned.enabled = true;
            c.app.openSearch.useProvisioned.availabilityZoneCount = 3;
            c.app.useGlobalVpc.vpcCidrRange = range;
            c.app.useGlobalVpc.isolatedSubnetCidrMask = 22;
            c.app.useGlobalVpc.privateSubnetCidrMask = 23;
        };
        expect(resolve(threeZones("10.1.0.0/20"))).toThrow(
            /across 3 Availability Zones.*The smallest range that fits is a \/19\./
        );
        expect(resolve(threeZones("10.1.0.0/19"))).not.toThrow();
    });

    test("masks set with the VPC off warn that they have no effect", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            resolve((c) => {
                c.app.useGlobalVpc.enabled = false;
                c.app.useGlobalVpc.isolatedSubnetCidrMask = 22;
            })();
            expect(warn.mock.calls.map((a) => String(a[0]))).toContainEqual(
                expect.stringContaining("The masks have no effect.")
            );
            warn.mockClear();
            resolve((c) => {
                c.app.useGlobalVpc.enabled = false;
            })();
            expect(warn.mock.calls.map((a) => String(a[0])).join()).not.toContain("no effect");
        } finally {
            warn.mockRestore();
        }
    });
});
