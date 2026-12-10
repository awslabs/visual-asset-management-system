/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `npm run check.quotas` reads the free addresses of the imported subnets before a deploy and compares them
 * with what the enabled features need (scripts/subnetAddressEstimate.ts, #2581). A subnet too small failed
 * a fresh deployment about 25 minutes in ("subnet ... is out of IP addresses") and rolled the stack back.
 * Below the low-end figure fails (a warning on an upgrade); below the high-end figure warns.
 *
 * The profile of `config()` below is "Standard with search": useForAllLambdas on with a private Serverless
 * collection, so 87 Lambda pairings and 11 endpoints need 98 free addresses at the low-end and 196 at the
 * high-end.
 */

import { checkImportedSubnetAddresses, ExecFn } from "../../scripts/assertDeployQuotas";

const REGION = "us-east-1";
const CORE_STACK = "vams-core-demo-us-east-1";
const LOW = 98;
const HIGH = 196;

const config = (vpc: object = {}) => ({
    name: "vams",
    app: {
        baseStackName: "demo",
        useGlobalVpc: {
            enabled: true,
            addVpcEndpoints: true,
            useForAllLambdas: true,
            optionalExternalVpcId: "vpc-0abc",
            optionalExternalIsolatedSubnetIds: "subnet-a,subnet-b",
            ...vpc,
        },
        openSearch: { useServerless: { enabled: true, allowPublic: false } },
        vectorSearch: { enabled: true },
        pipelines: {},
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

const status = (c: object, free: Record<string, number>) =>
    checkImportedSubnetAddresses(c, REGION, fakeExec({ free })).status;

describe("checkImportedSubnetAddresses", () => {
    it("fails a fresh deployment below the low-end and names the subnet", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": 500, "subnet-b": LOW - 1 } })
        );
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain(`subnet-b has ${LOW - 1}`);
        expect(r.message).not.toContain("subnet-a has");
        expect(r.message).toContain(`${LOW} needed, ${HIGH} recommended`);
        expect(r.message).toContain(
            "one network interface per distinct subnet and security group pair"
        );
        expect(r.message).not.toContain("per Lambda function");
    });

    it("passes at exactly the low-end but warns below the high-end", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": LOW, "subnet-b": HIGH - 1 } })
        );
        expect(r.status).toBe("WARN");
        expect(r.message).toContain(`subnet-a has ${LOW}`);
        expect(r.message).toContain(`subnet-b has ${HIGH - 1}`);
    });

    it("passes at exactly the high-end", () => {
        expect(status(config(), { "subnet-a": HIGH, "subnet-b": 4000 })).toBe("OK");
    });

    it("only warns below the low-end on an upgrade, which already holds its interfaces", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": 3, "subnet-b": 3 }, stackExists: true })
        );
        expect(r.status).toBe("WARN");
        expect(r.message).toContain("already exists");
    });

    it("applies without useForAllLambdas: the endpoints still take addresses", () => {
        const c = config({ useForAllLambdas: false });
        // private Serverless collection: 9 search functions + 11 endpoints = 20 / 40
        expect(status(c, { "subnet-a": 19, "subnet-b": 500 })).toBe("FAIL");
        expect(status(c, { "subnet-a": 20, "subnet-b": 500 })).toBe("WARN");
        expect(status(c, { "subnet-a": 40, "subnet-b": 500 })).toBe("OK");
    });

    it("checks the private subnets against the private pipelines", () => {
        const c = config({ optionalExternalPrivateSubnetIds: "subnet-p" });
        c.app.pipelines = { useSplatToolbox: { enabled: true } } as any;
        const exec = fakeExec({ free: { "subnet-a": 4000, "subnet-b": 4000, "subnet-p": 5 } });
        // 2 splat instances + the Amazon ECS endpoint + 3 Lambda pairings = 6 / 12
        const r = checkImportedSubnetAddresses(c, REGION, exec);
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("private subnet(s)");
        expect(r.message).toContain("subnet-p has 5");
        expect(r.message).toContain("6 needed, 12 recommended");
    });

    it("does not check a subnet group the enabled features do not use", () => {
        const c = config({ optionalExternalPrivateSubnetIds: "subnet-p" });
        const exec: ExecFn = (file, args) => {
            expect(args.join(" ")).not.toContain("subnet-p");
            return fakeExec({ free: { "subnet-a": 4000, "subnet-b": 4000 } })(file, args);
        };
        expect(checkImportedSubnetAddresses(c, REGION, exec).status).toBe("OK");
    });

    it("reports UNKNOWN, not a pass, when the subnets cannot be read", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: {}, describeFails: true })
        );
        expect(r.status).toBe("UNKNOWN");
        expect(r.message).toContain(`${LOW}`);
    });

    it("is skipped without an imported VPC or without a VPC", () => {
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
        expect(checkImportedSubnetAddresses(config({ enabled: false }), REGION, exec).status).toBe(
            "SKIP"
        );
    });
});

describe("checkImportedSubnetAddresses: a group that cannot be described", () => {
    // Isolated subnets are readable; the private list holds an id the fake cannot describe.
    const mixed = (free: Record<string, number>, vpc: object = {}) => {
        const c = config({ optionalExternalPrivateSubnetIds: "subnet-p", ...vpc });
        c.app.pipelines = { useSplatToolbox: { enabled: true } } as any;
        const exec = fakeExec({ free });
        const wrapped: ExecFn = (file, args) => {
            if (args.includes("subnet-p")) throw new Error("UnauthorizedOperation");
            return exec(file, args);
        };
        return checkImportedSubnetAddresses(c, REGION, wrapped);
    };

    it("keeps a FAIL found for an earlier group when a later group cannot be read", () => {
        const r = mixed({ "subnet-a": 3, "subnet-b": 500 });
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("subnet-a has 3");
        expect(r.message).toContain("could not describe the imported private subnets");
    });

    it("reports UNKNOWN when nothing failed and a group cannot be read", () => {
        const r = mixed({ "subnet-a": 4000, "subnet-b": 4000 });
        expect(r.status).toBe("UNKNOWN");
        expect(r.message).toContain("could not describe the imported private subnets");
    });

    it("still ends UNKNOWN on an existing stack when a group cannot be read", () => {
        const c = config({ optionalExternalPrivateSubnetIds: "subnet-p" });
        c.app.pipelines = { useSplatToolbox: { enabled: true } } as any;
        const exec = fakeExec({ free: { "subnet-a": 3, "subnet-b": 3 }, stackExists: true });
        const r = checkImportedSubnetAddresses(c, REGION, (file, args) => {
            if (args.includes("subnet-p")) throw new Error("UnauthorizedOperation");
            return exec(file, args);
        });
        expect(r.status).toBe("UNKNOWN");
        expect(r.message).toContain("subnet-a has 3");
    });
});

describe("checkImportedSubnetAddresses: advice follows the failing group", () => {
    const privateFail = (useForAllLambdas: boolean) => {
        const c = config({ useForAllLambdas, optionalExternalPrivateSubnetIds: "subnet-p" });
        c.app.pipelines = { useSplatToolbox: { enabled: true } } as any;
        return checkImportedSubnetAddresses(
            c,
            REGION,
            fakeExec({ free: { "subnet-a": 4000, "subnet-b": 4000, "subnet-p": 1 } })
        );
    };

    it("does not mention Lambda pairings for a private FAIL with useForAllLambdas off", () => {
        const r = privateFail(false);
        expect(r.status).toBe("FAIL");
        expect(r.message).not.toContain("useForAllLambdas");
        expect(r.message).not.toContain("security group pair");
        expect(r.message).toContain("Use larger or emptier subnets");
    });

    it("explains the pairs when useForAllLambdas is on and the isolated subnets fail", () => {
        const r = checkImportedSubnetAddresses(
            config(),
            REGION,
            fakeExec({ free: { "subnet-a": 3, "subnet-b": 3 } })
        );
        expect(r.message).toContain("with useForAllLambdas Lambda keeps one network interface");
    });

    it("does not mention Lambda pairings for a public subnet FAIL with useForAllLambdas on", () => {
        const c = config({ optionalExternalPublicSubnetIds: "subnet-q" });
        (c.app as any).useAlb = { enabled: true, usePublicSubnet: true };
        const r = checkImportedSubnetAddresses(
            c,
            REGION,
            fakeExec({ free: { "subnet-a": 4000, "subnet-b": 4000, "subnet-q": 1 } })
        );
        expect(r.status).toBe("FAIL");
        expect(r.message).toContain("public subnet(s)");
        expect(r.message).not.toContain("security group pair");
    });
});

describe("checkImportedSubnetAddresses: a subnet id that does not exist", () => {
    const withError = (stderr: string) =>
        checkImportedSubnetAddresses(config(), REGION, (_file, args) => {
            if (args[0] === "ec2") throw Object.assign(new Error("failed"), { stderr });
            throw new Error("unexpected");
        });

    it("says the id was not found, not that the permission is missing", () => {
        const r = withError(
            "An error occurred (InvalidSubnetID.NotFound) when calling the DescribeSubnets operation: " +
                "The subnet ID 'subnet-b' does not exist"
        );
        expect(r.status).toBe("UNKNOWN");
        expect(r.message).toContain("not found in us-east-1");
        expect(r.message).toContain("subnet-b");
        expect(r.message).toContain("optionalExternalIsolatedSubnetIds");
        expect(r.message).not.toContain("Grant ec2:DescribeSubnets");
    });

    it("keeps the permission message for any other describe failure", () => {
        const r = withError(
            "An error occurred (UnauthorizedOperation) when calling DescribeSubnets"
        );
        expect(r.status).toBe("UNKNOWN");
        expect(r.message).toContain("Grant ec2:DescribeSubnets");
    });
});
