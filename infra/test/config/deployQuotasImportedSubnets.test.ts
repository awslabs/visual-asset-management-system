/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `npm run check.quotas` reads the free addresses of imported isolated subnets before a deploy that
 * places every Lambda in the VPC. Each function gets its own security group, so Lambda creates one
 * network interface per function in each subnet; a subnet too small failed a fresh deployment about 25
 * minutes in ("subnet ... is out of IP addresses") and rolled the stack back.
 */

import {
    checkImportedSubnetAddresses,
    ExecFn,
    IMPORTED_SUBNET_MIN_FREE_ADDRESSES,
} from "../../scripts/assertDeployQuotas";

const REGION = "us-east-1";
const CORE_STACK = "vams-core-demo-us-east-1";

const config = (vpc: object = {}) => ({
    name: "vams",
    app: {
        baseStackName: "demo",
        useGlobalVpc: {
            enabled: true,
            useForAllLambdas: true,
            optionalExternalVpcId: "vpc-0abc",
            optionalExternalIsolatedSubnetIds: "subnet-a,subnet-b",
            ...vpc,
        },
    },
});

function fakeExec(opts: {
    free: Record<string, number>;
    describeFails?: boolean;
    stackExists?: boolean;
}): ExecFn {
    return (_file, args) => {
        if (args[0] === "ec2") {
            if (opts.describeFails) throw new Error("UnauthorizedOperation");
            const ids = args
                .slice(args.indexOf("--subnet-ids") + 1)
                .filter((a) => !a.startsWith("--") && a.startsWith("subnet-"));
            return JSON.stringify({
                Subnets: ids.map((id) => ({
                    SubnetId: id,
                    AvailableIpAddressCount: opts.free[id],
                })),
            });
        }
        if (args[0] === "cloudformation") {
            expect(args).toContain(CORE_STACK);
            if (opts.stackExists) return JSON.stringify({ Stacks: [{}] });
            throw Object.assign(new Error("x"), {
                stderr: `Stack with id ${CORE_STACK} does not exist`,
            });
        }
        throw new Error(`unexpected call ${args.join(" ")}`);
    };
}

describe("checkImportedSubnetAddresses", () => {
    it("fails a fresh deployment when a subnet has too few free addresses and names it", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": 200, "subnet-b": 1 } })
        );
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("subnet-b has 1");
        expect(r.message).not.toContain("subnet-a has");
        expect(r.message).toContain(String(IMPORTED_SUBNET_MIN_FREE_ADDRESSES));
        expect(r.message).toMatch(/useForAllLambdas/);
    });

    it("only warns on an upgrade, which already holds its interfaces", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": 3, "subnet-b": 3 }, stackExists: true })
        );
        expect(r.status).toBe("WARN");
    });

    it("passes when every subnet has room", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": 100, "subnet-b": 4000 } })
        );
        expect(r.status).toBe("OK");
    });

    it("reports UNKNOWN, not a pass, when the subnets cannot be read", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: {}, describeFails: true })
        );
        expect(r.status).toBe("UNKNOWN");
    });

    it("is skipped without an imported VPC or without useForAllLambdas", () => {
        const exec: ExecFn = () => {
            throw new Error("must not call AWS");
        };
        expect(
            checkImportedSubnetAddresses(
                config({ optionalExternalVpcId: "UNDEFINED" }),
                REGION,
                exec
            ).status
        ).toBe("SKIP");
        expect(
            checkImportedSubnetAddresses(config({ useForAllLambdas: false }), REGION, exec).status
        ).toBe("SKIP");
        expect(checkImportedSubnetAddresses(config({ enabled: false }), REGION, exec).status).toBe(
            "SKIP"
        );
    });
});
