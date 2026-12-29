/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Upgrade safety of the VPC subnet sizing settings (#2581).
 *
 * With `isolatedSubnetCidrMask`, `privateSubnetCidrMask` and `publicSubnetCidrMask` unset (or set to
 * their defaults) the VPC nested stack must synthesize exactly what it did before the settings
 * existed, so an upgrade shows no change to a subnet, route table, route, NAT gateway or address.
 *
 * Two pins:
 *   1. `fixtures/vpcNetworkLayoutBaseline.json` holds the network layout (logical id, type, CIDR of
 *      each subnet, route table, route, association, NAT gateway, EIP, internet gateway) of the VPC
 *      builder for six configuration cells, written from the code BEFORE the settings were added.
 *   2. A config that names the three defaults synthesizes the same whole template as one that
 *      leaves the keys out.
 *
 * The fixture is not meant to be regenerated when the layout changes on purpose: a changed
 * logical id or CIDR replaces a subnet on every existing deployment. To regenerate it (only from a
 * checkout of the base commit, to prove the baseline), run with `VAMS_WRITE_VPC_LAYOUT_BASELINE=1`.
 */

import * as fs from "fs";
import * as path from "path";
import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import { VPCBuilderNestedStack } from "../../lib/nestedStacks/vpc/vpcBuilder-nestedStack";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";

const FIXTURE = path.join(__dirname, "fixtures", "vpcNetworkLayoutBaseline.json");

const NETWORK_TYPES = [
    "AWS::EC2::VPC",
    "AWS::EC2::Subnet",
    "AWS::EC2::RouteTable",
    "AWS::EC2::Route",
    "AWS::EC2::SubnetRouteTableAssociation",
    "AWS::EC2::NatGateway",
    "AWS::EC2::EIP",
    "AWS::EC2::InternetGateway",
    "AWS::EC2::VPCGatewayAttachment",
];

const baseConfig = (): Config.Config => {
    const config = JSON.parse(JSON.stringify(commercialTemplate)) as Config.Config;
    config.env.account = "123456789012";
    config.env.region = "us-east-1";
    config.env.partition = "aws";
    config.env.coreStackName = "vams-test-us-east-1";
    config.env.loadContextIgnoreVPCStacks = false;
    config.app.baseStackName = "vams-test";
    config.app.useWaf = false;
    config.app.addStackCloudTrailLogs = false;
    config.app.openSearch.useServerless.enabled = false;
    config.app.openSearch.useProvisioned.enabled = false;
    config.app.useLocationService.enabled = false;
    config.app.useGlobalVpc.enabled = true;
    config.app.useGlobalVpc.addVpcEndpoints = true;
    config.enableCdkNag = false;
    config.dockerDefaultPlatform = "";
    config.s3AdditionalBucketPolicyJSON = undefined;
    config.iamRoleCustomizationJSON = undefined;
    config.resourceNamesSSMParamPrefix = "/vams-test-us-east-1/resourceNames";
    return config;
};

/** The six cells: isolated only, each way of adding the private and public groups, 3 zones. */
export const CELLS: Record<string, (c: any) => void> = {
    isolatedOnly: () => undefined,
    privateTierModelOps: (c) => {
        c.app.pipelines.useModelOps.enabled = true;
    },
    privateTierAlbPublic: (c) => {
        c.app.useAlb.enabled = true;
        c.app.useAlb.usePublicSubnet = true;
    },
    privateTierRapidEks: (c) => {
        c.app.pipelines.useRapidPipeline.useEks.enabled = true;
    },
    threeZonesIsolatedOnly: (c) => {
        c.app.openSearch.useProvisioned.enabled = true;
        c.app.openSearch.useProvisioned.availabilityZoneCount = 3;
    },
    threeZonesPrivateTier: (c) => {
        c.app.openSearch.useProvisioned.enabled = true;
        c.app.openSearch.useProvisioned.availabilityZoneCount = 3;
        c.app.pipelines.useNvidiaGr00t.enabled = true;
    },
};

function vpcTemplate(mutate: (c: any) => void): any {
    const config = baseConfig();
    mutate(config);
    Service.SetConfig(config);
    const app = newTestApp();
    const parent = new cdk.Stack(app, "ParentStack", {
        env: { account: config.env.account, region: config.env.region },
    });
    return Template.fromStack(new VPCBuilderNestedStack(parent, "VPCBuilder", { config })).toJSON();
}

/** `<logicalId> <type> <cidr>` for every network resource, sorted. */
function networkLayout(template: any): string[] {
    return Object.entries<any>(template.Resources)
        .filter(([, r]) => NETWORK_TYPES.includes(r.Type))
        .map(([id, r]) => {
            const cidr = r.Properties?.CidrBlock ?? r.Properties?.DestinationCidrBlock ?? "";
            return `${id} ${r.Type} ${cidr}`;
        })
        .sort();
}

describe("VPC network layout with the subnet mask settings unset", () => {
    if (process.env.VAMS_WRITE_VPC_LAYOUT_BASELINE === "1") {
        test("writes the baseline fixture", () => {
            const out: Record<string, string[]> = {};
            for (const [name, mutate] of Object.entries(CELLS)) {
                out[name] = networkLayout(vpcTemplate(mutate));
            }
            fs.mkdirSync(path.dirname(FIXTURE), { recursive: true });
            fs.writeFileSync(FIXTURE, JSON.stringify(out, null, 4) + "\n");
        });
        return;
    }

    const baseline: Record<string, string[]> = JSON.parse(fs.readFileSync(FIXTURE, "utf8"));

    test("the fixture covers every cell and holds subnets", () => {
        expect(Object.keys(baseline).sort()).toEqual(Object.keys(CELLS).sort());
        for (const lines of Object.values(baseline)) {
            expect(lines.some((l) => l.includes("AWS::EC2::Subnet "))).toBe(true);
        }
    });

    test.each(Object.keys(CELLS))("%s: keys unset synthesize the baseline layout", (name) => {
        const mutate = CELLS[name];
        const layout = networkLayout(
            vpcTemplate((c) => {
                mutate(c);
                delete c.app.useGlobalVpc.isolatedSubnetCidrMask;
                delete c.app.useGlobalVpc.privateSubnetCidrMask;
                delete c.app.useGlobalVpc.publicSubnetCidrMask;
            })
        );
        expect(layout).toEqual(baseline[name]);
    });

    test.each(Object.keys(CELLS))(
        "%s: keys set to their defaults synthesize the same whole template as keys unset",
        (name) => {
            const mutate = CELLS[name];
            const unset = vpcTemplate((c) => {
                mutate(c);
                delete c.app.useGlobalVpc.isolatedSubnetCidrMask;
                delete c.app.useGlobalVpc.privateSubnetCidrMask;
                delete c.app.useGlobalVpc.publicSubnetCidrMask;
            });
            const defaults = vpcTemplate((c) => {
                mutate(c);
                c.app.useGlobalVpc.isolatedSubnetCidrMask = 23;
                c.app.useGlobalVpc.privateSubnetCidrMask = 26;
                c.app.useGlobalVpc.publicSubnetCidrMask = 26;
            });
            expect(defaults).toEqual(unset);
        }
    );

    test("enabling the private and public groups with larger masks leaves the isolated CIDRs", () => {
        const masks = (c: any) => {
            c.app.useGlobalVpc.isolatedSubnetCidrMask = 22;
            c.app.useGlobalVpc.privateSubnetCidrMask = 24;
            c.app.useGlobalVpc.vpcCidrRange = "10.1.0.0/20";
        };
        const isolatedCidrs = (t: any) =>
            Object.entries<any>(t.Resources)
                .filter(([id, r]) => r.Type === "AWS::EC2::Subnet" && id.includes("isolated"))
                .map(([id, r]) => `${id} ${r.Properties.CidrBlock}`)
                .sort();
        const before = isolatedCidrs(vpcTemplate(masks));
        const after = isolatedCidrs(
            vpcTemplate((c) => {
                masks(c);
                CELLS.privateTierModelOps(c);
            })
        );
        expect(before).toHaveLength(2);
        expect(after).toEqual(before);
    });
});
