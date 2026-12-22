/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `npm run check.quotas` counts the Region's VPCs, internet gateways and Elastic IP addresses when VAMS
 * creates the VPC. A Region already at one of those quotas otherwise passes the check and fails the deploy
 * when it creates the VPC or a NAT gateway's address, then rolls back.
 */

import * as fs from "fs";
import * as path from "path";
import {
    checkVpcResourceQuotas,
    createsPublicAndPrivateSubnets,
    ExecFn,
} from "../../scripts/assertDeployQuotas";
import { vpcHasPrivateAndPublicSubnets } from "../../lib/helper/vpcSubnetLayout";
import commercialTemplate from "../../config/config.template.commercial.json";

const REGION = "us-east-2";
const CORE_STACK = "vams-core-demo-us-east-2";

function config(mutate: (c: any) => void = () => undefined): any {
    const c: any = {
        name: "vams",
        app: { baseStackName: "demo", useGlobalVpc: { enabled: true }, pipelines: {} },
    };
    mutate(c);
    return c;
}

/** Turns on a feature that gives the VPC public and private subnets. */
const withPrivateSubnets = (c: any) => {
    c.app.pipelines.useModelOps = { enabled: true };
};

interface Fake {
    vpcs?: number;
    igws?: number;
    /** Elastic IP addresses; `managed` ones are Elastic Load Balancing's. */
    addresses?: { managed?: boolean }[];
    quotas?: Record<string, number>;
    failDescribe?: string;
    failQuota?: string;
    /** undefined: the core stack does not exist. */
    stackExists?: boolean;
}

const DEFAULT_QUOTAS = { "L-F678F1CE": 5, "L-A4707A72": 5, "L-0263D0A3": 5 };

function fakeExec(fake: Fake): { exec: ExecFn; calls: string[][] } {
    const calls: string[][] = [];
    const ids = (n: number, prefix: string) =>
        Array.from({ length: n }, (_v, i) => `${prefix}-${i}`);
    const exec: ExecFn = (_file, args) => {
        calls.push(args);
        if (args[0] === "ec2") {
            expect(args).toEqual(expect.arrayContaining(["--region", REGION]));
            if (fake.failDescribe === args[1]) throw new Error("UnauthorizedOperation");
            if (args[1] === "describe-vpcs") return JSON.stringify(ids(fake.vpcs ?? 1, "vpc"));
            if (args[1] === "describe-internet-gateways")
                return JSON.stringify(ids(fake.igws ?? 1, "igw"));
            if (args[1] === "describe-addresses")
                return JSON.stringify(
                    (fake.addresses ?? []).map((a, i) => ({
                        id: `eipalloc-${i}`,
                        managed: a.managed ? "alb" : null,
                    }))
                );
        }
        if (args[0] === "service-quotas") {
            const code = args[args.indexOf("--quota-code") + 1];
            if (fake.failQuota === code) throw new Error("AccessDeniedException");
            return String({ ...DEFAULT_QUOTAS, ...fake.quotas }[code]);
        }
        if (args[0] === "cloudformation") {
            expect(args).toContain(CORE_STACK);
            if (fake.stackExists) return JSON.stringify({ Stacks: [{}] });
            throw Object.assign(new Error("x"), {
                stderr: `Stack with id ${CORE_STACK} does not exist`,
            });
        }
        throw new Error(`unexpected call ${args.join(" ")}`);
    };
    return { exec, calls };
}

describe("checkVpcResourceQuotas", () => {
    test("skips when VAMS creates no VPC", () => {
        const { exec, calls } = fakeExec({});
        const off = checkVpcResourceQuotas(
            config((c) => (c.app.useGlobalVpc.enabled = false)),
            REGION,
            exec
        );
        expect(off.status).toBe("SKIP");
        const external = checkVpcResourceQuotas(
            config((c) => (c.app.useGlobalVpc.optionalExternalVpcId = "vpc-0abc")),
            REGION,
            exec
        );
        expect(external.status).toBe("SKIP");
        expect(external.message).toContain("vpc-0abc");
        expect(calls).toEqual([]);
    });

    test("an isolated-only VPC counts the VPCs alone", () => {
        const { exec, calls } = fakeExec({ vpcs: 4 });
        const r = checkVpcResourceQuotas(config(), REGION, exec);
        expect(r.status).toBe("OK");
        expect(r.message).toContain("VPCs 4 of 5");
        expect(calls.map((a) => a[1])).toEqual(["describe-vpcs", "get-service-quota"]);
    });

    test("a fresh deploy into a Region at the VPC quota fails and names the remedy", () => {
        const { exec } = fakeExec({ vpcs: 5 });
        const r = checkVpcResourceQuotas(config(), REGION, exec);
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("L-F678F1CE");
        expect(r.message).toContain("optionalExternalVpcId");
    });

    test("public and private subnets add an internet gateway and one address per zone", () => {
        const { exec } = fakeExec({ vpcs: 1, igws: 4, addresses: [{}, {}, {}] });
        const r = checkVpcResourceQuotas(config(withPrivateSubnets), REGION, exec);
        expect(r.status).toBe("OK");
        expect(r.message).toContain("internet gateways 4 of 5 (this deploy adds 1)");
        expect(r.message).toContain("Elastic IP addresses 3 of 5 (this deploy adds 2)");

        const full = fakeExec({ igws: 5 });
        const igw = checkVpcResourceQuotas(config(withPrivateSubnets), REGION, full.exec);
        expect(igw.status).toBe("FAIL");
        expect(igw.message).toContain("L-A4707A72");
    });

    test("the NAT gateways need one address per zone, three with a 3-zone OpenSearch domain", () => {
        const threeZones = (c: any) => {
            withPrivateSubnets(c);
            c.app.openSearch = { useProvisioned: { enabled: true, availabilityZoneCount: 3 } };
        };
        const { exec } = fakeExec({ addresses: [{}, {}, {}] });
        expect(checkVpcResourceQuotas(config(withPrivateSubnets), REGION, exec).status).toBe("OK");
        const r = checkVpcResourceQuotas(config(threeZones), REGION, exec);
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("L-0263D0A3");
        expect(r.message).toContain("the 3 this VPC adds");
    });

    test("addresses that Elastic Load Balancing manages do not count", () => {
        const { exec } = fakeExec({
            addresses: [{}, {}, {}, { managed: true }, { managed: true }],
        });
        const r = checkVpcResourceQuotas(config(withPrivateSubnets), REGION, exec);
        expect(r.status).toBe("OK");
        expect(r.message).toContain("Elastic IP addresses 3 of 5");
    });

    test("an existing core stack only warns, since its own VPC is part of the count", () => {
        const { exec } = fakeExec({ vpcs: 5, stackExists: true });
        const r = checkVpcResourceQuotas(config(), REGION, exec);
        expect(r.status).toBe("WARN");
        expect(r.message).toContain("already exists");
    });

    test("a count or a quota that cannot be read is UNKNOWN, and a failure still wins", () => {
        const denied = fakeExec({ failDescribe: "describe-addresses" });
        const r = checkVpcResourceQuotas(config(withPrivateSubnets), REGION, denied.exec);
        expect(r.status).toBe("UNKNOWN");
        expect(r.message).toContain("ec2:DescribeAddresses");

        const quota = fakeExec({ failQuota: "L-F678F1CE" });
        const q = checkVpcResourceQuotas(config(), REGION, quota.exec);
        expect(q.status).toBe("UNKNOWN");
        expect(q.message).toContain("servicequotas:GetServiceQuota");

        const both = fakeExec({ vpcs: 5, failDescribe: "describe-addresses" });
        const b = checkVpcResourceQuotas(config(withPrivateSubnets), REGION, both.exec);
        expect(b.status).toBe("FAIL");
        expect(b.message).toContain("ec2:DescribeAddresses");
    });
});

describe("createsPublicAndPrivateSubnets follows vpcHasPrivateAndPublicSubnets", () => {
    const set = (c: any, keyPath: string, value: unknown) => {
        const keys = keyPath.split(".");
        let o = c;
        for (const k of keys.slice(0, -1)) o = o[k] ??= {};
        o[keys[keys.length - 1]] = value;
    };
    const template = () => {
        const c = JSON.parse(JSON.stringify(commercialTemplate));
        set(c, "app.useAlb.enabled", false);
        return c;
    };
    const toggles: [string, Record<string, unknown>][] = [
        ["none", {}],
        ["public ALB", { "app.useAlb.enabled": true, "app.useAlb.usePublicSubnet": true }],
        ["private ALB", { "app.useAlb.enabled": true, "app.useAlb.usePublicSubnet": false }],
        ["RapidPipeline ECS", { "app.pipelines.useRapidPipeline.useEcs.enabled": true }],
        ["RapidPipeline EKS", { "app.pipelines.useRapidPipeline.useEks.enabled": true }],
        ["ModelOps", { "app.pipelines.useModelOps.enabled": true }],
        ["Splat Toolbox", { "app.pipelines.useSplatToolbox.enabled": true }],
        ["Isaac Lab", { "app.pipelines.useIsaacLabTraining.enabled": true }],
        ["Point Cloud Labeling", { "app.pipelines.usePointCloudLabeling.enabled": true }],
        ["Cosmos", { "app.pipelines.useNvidiaCosmos.enabled": true }],
        ["Cosmos 3", { "app.pipelines.useNvidiaCosmos3.enabled": true }],
        ["GR00T", { "app.pipelines.useNvidiaGr00t.enabled": true }],
        [
            "CAD agent on Fargate",
            {
                "app.pipelines.useGenAiCadStepAgent.enabled": true,
                "app.pipelines.useGenAiCadStepAgent.runtime": "fargate",
            },
        ],
        [
            "CAD agent on AgentCore",
            {
                "app.pipelines.useGenAiCadStepAgent.enabled": true,
                "app.pipelines.useGenAiCadStepAgent.runtime": "agentcore",
            },
        ],
        ["Image to 3D", { "app.pipelines.useImageTo3d.enabled": true }],
        [
            "EDH Lambdas in private subnets",
            {
                "app.addons.useEdhWorkstations.enabled": true,
                "app.addons.useEdhWorkstations.lambdaSubnets": "private",
            },
        ],
        ["Miris upload", { "app.addons.useMirisStreaming.upload.enabled": true }],
    ];

    test.each(toggles)("%s", (_name, values) => {
        const c = template();
        for (const [k, v] of Object.entries(values)) set(c, k, v);
        expect(createsPublicAndPrivateSubnets(c)).toBe(vpcHasPrivateAndPublicSubnets(c));
    });

    test("every feature the CDK helper reads is listed here", () => {
        const source = fs
            .readFileSync(
                path.join(__dirname, "..", "..", "lib", "helper", "vpcSubnetLayout.ts"),
                "utf-8"
            )
            .replace(/\r\n/g, "\n");
        const start = source.indexOf("export function vpcHasPrivateAndPublicSubnets");
        const body = source.slice(start, source.indexOf("\n}\n", start));
        const features = new Set([...body.matchAll(/\.(use\w+)/g)].map((m) => m[1]));
        const listed = JSON.stringify(toggles);
        for (const f of features) expect(listed).toContain(f);
    });
});
