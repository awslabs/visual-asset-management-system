/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The VPC subnet layout helper (`lib/helper/vpcSubnetLayout.ts`, #2581): its pure functions, and its
 * agreement with the allocation the real VPC builder (CDK's `ec2.Vpc`) makes.
 */

import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import { VPCBuilderNestedStack } from "../../lib/nestedStacks/vpc/vpcBuilder-nestedStack";
import {
    SubnetGroupName,
    SubnetMasks,
    computeSubnetLayout,
    hasCustomSubnetMasks,
    parseIpv4Cidr,
    resolveSubnetMasks,
    validateSubnetSizing,
    vpcAvailabilityZoneCount,
    vpcHasPrivateAndPublicSubnets,
    vpcSubnetGroups,
} from "../../lib/helper/vpcSubnetLayout";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";

const DEFAULTS: SubnetMasks = { isolated: 23, private: 26, public: 26 };
const ALL: SubnetGroupName[] = vpcSubnetGroups(true);

describe("masks", () => {
    test("absent keys resolve to /23, /26, /26", () => {
        expect(resolveSubnetMasks({})).toEqual(DEFAULTS);
        expect(hasCustomSubnetMasks(resolveSubnetMasks({}))).toBe(false);
    });

    test("set keys override the default one by one", () => {
        const masks = resolveSubnetMasks({ privateSubnetCidrMask: 24 });
        expect(masks).toEqual({ isolated: 23, private: 24, public: 26 });
        expect(hasCustomSubnetMasks(masks)).toBe(true);
    });
});

describe("parseIpv4Cidr", () => {
    test.each(["", "10.1.0.0", "10.1.0.0/33", "300.1.0.0/16", "fd00::/48"])(
        "%j is not IPv4 CIDR",
        (v) => {
            expect(parseIpv4Cidr(v)).toBeUndefined();
        }
    );
    test("aligns the base to the prefix", () => {
        expect(parseIpv4Cidr("10.1.5.0/16")).toEqual({
            base: parseIpv4Cidr("10.1.0.0/16")!.base,
            prefix: 16,
        });
    });
});

describe("computeSubnetLayout", () => {
    test("the defaults in a /16 reproduce today's allocation", () => {
        const layout = computeSubnetLayout("10.1.0.0/16", 2, ALL, DEFAULTS)!;
        expect(layout.allocations.map((a) => `${a.group}${a.zone} ${a.cidr}`)).toEqual([
            "isolated1 10.1.0.0/23",
            "isolated2 10.1.2.0/23",
            "public1 10.1.4.0/26",
            "public2 10.1.4.64/26",
            "private1 10.1.4.128/26",
            "private2 10.1.4.192/26",
        ]);
        expect(layout.addressesUsed).toBe(1280);
        expect(layout.smallestFittingPrefix).toBe(21); // 1280 addresses need 2048 (the /21 of the docs)
    });

    test("the isolated CIDRs do not depend on whether the other groups exist", () => {
        const only = computeSubnetLayout("10.1.0.0/16", 2, vpcSubnetGroups(false), DEFAULTS)!;
        const all = computeSubnetLayout("10.1.0.0/16", 2, ALL, DEFAULTS)!;
        expect(all.allocations.filter((a) => a.group === "isolated")).toEqual(only.allocations);
    });

    test("recommended masks (/22, /24, /26) need a /20", () => {
        const layout = computeSubnetLayout("10.1.0.0/16", 2, ALL, {
            isolated: 22,
            private: 24,
            public: 26,
        })!;
        expect(layout.allocations.map((a) => a.cidr)).toEqual([
            "10.1.0.0/22",
            "10.1.4.0/22",
            "10.1.8.0/26",
            "10.1.8.64/26",
            "10.1.9.0/24",
            "10.1.10.0/24",
        ]);
        expect(layout.addressesUsed).toBe(2816);
        expect(layout.smallestFittingPrefix).toBe(20);
    });

    test("a non-IPv4 range gives no layout", () => {
        expect(computeSubnetLayout("UNDEFINED", 2, ALL, DEFAULTS)).toBeUndefined();
    });
});

describe("validateSubnetSizing", () => {
    const input = (over: Partial<Parameters<typeof validateSubnetSizing>[0]> = {}) => ({
        vpcCidrRange: "10.1.0.0/16",
        zoneCount: 2,
        withPrivateAndPublic: true,
        masks: DEFAULTS,
        albUsesPublicSubnets: false,
        externalVpc: false,
        ...over,
    });

    test("the defaults in the shipped /16 are accepted", () => {
        expect(validateSubnetSizing(input())).toEqual([]);
    });

    test.each([15, 29, 23.5, NaN, "23" as unknown as number])("mask %p is out of range", (bad) => {
        const problems = validateSubnetSizing(input({ masks: { ...DEFAULTS, private: bad } }));
        expect(problems).toHaveLength(1);
        expect(problems[0]).toContain("app.useGlobalVpc.privateSubnetCidrMask");
    });

    test("the boundaries /16 and /28 are accepted as masks", () => {
        expect(
            validateSubnetSizing(
                input({
                    vpcCidrRange: "10.0.0.0/16",
                    withPrivateAndPublic: false,
                    masks: { isolated: 17, private: 28, public: 28 },
                })
            )
        ).toEqual([]);
    });

    test("a range that is too small names the smallest range that fits", () => {
        const [problem] = validateSubnetSizing(input({ vpcCidrRange: "10.1.0.0/22" }));
        expect(problem).toContain("10.1.0.0/22");
        expect(problem).toContain("The smallest range that fits is a /21");
    });

    test("larger masks need a larger range, and the message says which", () => {
        const masks = { isolated: 22, private: 24, public: 26 };
        const [problem] = validateSubnetSizing(input({ vpcCidrRange: "10.1.0.0/21", masks }));
        expect(problem).toContain("The smallest range that fits is a /20");
        expect(validateSubnetSizing(input({ vpcCidrRange: "10.1.0.0/20", masks }))).toEqual([]);
    });

    test("with only the isolated group the private and public masks do not count", () => {
        expect(
            validateSubnetSizing(
                input({
                    vpcCidrRange: "10.1.0.0/22",
                    withPrivateAndPublic: false,
                    masks: { isolated: 23, private: 16, public: 16 },
                })
            )
        ).toEqual([]);
    });

    test("masks with an imported VPC are rejected, defaults are not", () => {
        expect(validateSubnetSizing(input({ externalVpc: true }))).toEqual([]);
        const [problem] = validateSubnetSizing(
            input({ externalVpc: true, masks: { ...DEFAULTS, isolated: 22 } })
        );
        expect(problem).toContain("optionalExternalVpcId");
    });

    test("an isolated mask longer than /27 is rejected when an internal ALB uses the isolated subnets", () => {
        const masks = { ...DEFAULTS, isolated: 28 };
        expect(validateSubnetSizing(input({ masks }))).toEqual([]);
        const [problem] = validateSubnetSizing(input({ masks, albUsesIsolatedSubnets: true }));
        expect(problem).toContain("isolatedSubnetCidrMask");
        expect(problem).toContain("/27");
        expect(
            validateSubnetSizing(
                input({ masks: { ...DEFAULTS, isolated: 27 }, albUsesIsolatedSubnets: true })
            )
        ).toEqual([]);
    });

    test("a public mask longer than /27 is rejected when the ALB uses the public subnets", () => {
        const masks = { ...DEFAULTS, public: 28 };
        expect(validateSubnetSizing(input({ masks }))).toEqual([]);
        const [problem] = validateSubnetSizing(input({ masks, albUsesPublicSubnets: true }));
        expect(problem).toContain("publicSubnetCidrMask");
        expect(problem).toContain("/27");
        expect(
            validateSubnetSizing(
                input({ masks: { ...DEFAULTS, public: 27 }, albUsesPublicSubnets: true })
            )
        ).toEqual([]);
    });
});

const cfg = (mutate: (c: any) => void): Config.Config => {
    const c: any = JSON.parse(JSON.stringify(commercialTemplate));
    mutate(c);
    return c;
};

describe("shared predicates", () => {
    test("the private and public groups follow the same features the builder uses", () => {
        expect(vpcHasPrivateAndPublicSubnets(cfg(() => undefined))).toBe(false);
        expect(
            vpcHasPrivateAndPublicSubnets(
                cfg((c) => {
                    c.app.pipelines.useModelOps.enabled = true;
                })
            )
        ).toBe(true);
        expect(
            vpcHasPrivateAndPublicSubnets(
                cfg((c) => {
                    c.app.useAlb.enabled = true;
                    c.app.useAlb.usePublicSubnet = true;
                })
            )
        ).toBe(true);
        expect(
            vpcHasPrivateAndPublicSubnets(
                cfg((c) => {
                    c.app.useAlb.enabled = true;
                    c.app.useAlb.usePublicSubnet = false;
                })
            )
        ).toBe(false);
    });

    test("the zone count follows provisioned OpenSearch", () => {
        expect(vpcAvailabilityZoneCount(cfg(() => undefined))).toBe(2);
        expect(
            vpcAvailabilityZoneCount(
                cfg((c) => {
                    c.app.openSearch.useProvisioned.enabled = true;
                    c.app.openSearch.useProvisioned.availabilityZoneCount = 3;
                })
            )
        ).toBe(3);
    });
});

/** Builds the VPC with the real builder; returns the subnet CIDRs per group, or the CDK error. */
function builderLayout(
    range: string,
    masks: SubnetMasks,
    zones: 2 | 3,
    withPrivateAndPublic: boolean
) {
    const config = cfg((c) => {
        c.env.account = "123456789012";
        c.env.region = "us-east-1";
        c.env.partition = "aws";
        c.env.coreStackName = "vams-test-us-east-1";
        c.env.loadContextIgnoreVPCStacks = false;
        c.app.baseStackName = "vams-test";
        c.app.useWaf = false;
        c.app.addStackCloudTrailLogs = false;
        c.app.openSearch.useServerless.enabled = false;
        c.app.openSearch.useProvisioned.enabled = zones === 3;
        c.app.openSearch.useProvisioned.availabilityZoneCount = 3;
        c.app.useLocationService.enabled = false;
        c.app.useGlobalVpc.enabled = true;
        c.app.useGlobalVpc.vpcCidrRange = range;
        c.app.useGlobalVpc.isolatedSubnetCidrMask = masks.isolated;
        c.app.useGlobalVpc.privateSubnetCidrMask = masks.private;
        c.app.useGlobalVpc.publicSubnetCidrMask = masks.public;
        c.app.pipelines.useModelOps.enabled = withPrivateAndPublic;
        c.enableCdkNag = false;
        c.dockerDefaultPlatform = "";
        c.resourceNamesSSMParamPrefix = "/vams-test-us-east-1/resourceNames";
    });
    Service.SetConfig(config);
    const app = newTestApp();
    const parent = new cdk.Stack(app, "ParentStack", {
        env: { account: "123456789012", region: "us-east-1" },
    });
    try {
        const stack = new VPCBuilderNestedStack(parent, "VPCBuilder", { config });
        const subnets = Template.fromStack(stack).findResources("AWS::EC2::Subnet");
        const out: string[] = [];
        for (const [id, r] of Object.entries<any>(subnets)) {
            const m = /^Vpc(isolated|public|private)subnetSubnet(\d)Subnet/.exec(id)!;
            out.push(`${m[1]}${m[2]} ${r.Properties.CidrBlock}`);
        }
        return { cidrs: out.sort() };
    } catch (e: any) {
        return { error: String(e.message) };
    }
}

describe("agreement with the CDK allocation", () => {
    const cases: Array<[string, SubnetMasks, 2 | 3, boolean]> = [
        ["10.1.0.0/16", DEFAULTS, 2, true],
        ["10.1.0.0/21", DEFAULTS, 2, true],
        ["10.1.0.0/22", DEFAULTS, 2, true], // does not fit
        ["10.1.0.0/22", DEFAULTS, 2, false],
        ["10.1.0.0/22", DEFAULTS, 3, false], // does not fit
        ["10.1.0.0/21", DEFAULTS, 3, true],
        ["10.1.0.0/20", { isolated: 22, private: 24, public: 26 }, 2, true],
        ["10.1.0.0/21", { isolated: 22, private: 24, public: 26 }, 2, true], // does not fit
        ["10.1.0.0/20", { isolated: 22, private: 23, public: 28 }, 2, true],
        ["10.1.0.0/20", { isolated: 22, private: 24, public: 26 }, 3, true], // does not fit
        ["10.1.0.0/19", { isolated: 22, private: 24, public: 26 }, 3, true],
        ["172.16.0.0/20", { isolated: 24, private: 25, public: 27 }, 2, true],
        ["10.1.0.0/24", { isolated: 26, private: 27, public: 28 }, 2, true],
        ["10.1.0.0/24", { isolated: 25, private: 27, public: 28 }, 2, true], // does not fit
    ];

    test.each(cases)("%s %j zones=%d private+public=%s", (range, masks, zones, both) => {
        const real = builderLayout(range, masks, zones, both);
        const mine = computeSubnetLayout(range, zones, vpcSubnetGroups(both), masks)!;
        if ("error" in real) {
            expect(mine.fits).toBe(false);
            // The smallest range the message names holds the subnets in CDK, and one size down does not.
            const base = range.split("/")[0];
            expect(
                builderLayout(`${base}/${mine.smallestFittingPrefix}`, masks, zones, both)
            ).not.toHaveProperty("error");
            expect(
                builderLayout(`${base}/${mine.smallestFittingPrefix + 1}`, masks, zones, both)
            ).toHaveProperty("error");
        } else {
            expect(mine.fits).toBe(true);
            expect(mine.allocations.map((a) => `${a.group}${a.zone} ${a.cidr}`).sort()).toEqual(
                real.cidrs
            );
        }
    });
});
