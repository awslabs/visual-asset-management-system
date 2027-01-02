/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `query.scopedCredentials` (#3188): the query function assumes its own role with a session policy per query start.
 * Checked here: the same role (logical id and name unchanged, so an upgrade never replaces it), the exact
 * `sts:AssumeRole` on its own ARN, the deploy-time call that adds the self-trust (Lambda service plus the role's own
 * ARN, nothing else, through the stack's shared custom resource role), the environment the handler reads, and that
 * `off` adds none of it. Defaults and validation of the key are in assetDataCatalogConfig.test.ts.
 */

import { SynthResult, Resource } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";
import {
    applyAssetDataCatalogDefaults,
    validateAssetDataCatalogConfig,
} from "../../../config/addon/assetDataCatalogConfig";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const HANDLER = "handlers.addon.assetDataCatalog.dataCatalogQueryService.lambda_handler";
const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));

function queryFunction(s: SynthResult): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (r) => r.properties.Handler === HANDLER
    );
    expect(found).toHaveLength(1);
    return found[0];
}

const roleIdOf = (s: SynthResult) => queryFunction(s).properties.Role["Fn::GetAtt"][0];

function roleOf(s: SynthResult): Resource {
    const id = roleIdOf(s);
    const role = inAddon(s.ofType("AWS::IAM::Role")).find((r) => r.logicalId === id);
    expect(role).toBeDefined();
    return role!;
}

function statementsOf(s: SynthResult): any[] {
    const id = roleIdOf(s);
    return inAddon(s.ofType("AWS::IAM::Policy"))
        .filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${id}"`))
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[]);
}

function selfTrustCalls(s: SynthResult): Resource[] {
    return inAddon(s.ofType("Custom::AWS")).filter((r) =>
        JSON.stringify(r.properties).includes("updateAssumeRolePolicy")
    );
}

let enforce: SynthResult;
let off: SynthResult;
beforeAll(() => {
    enforce = assetDataCatalogSynth("commercial");
    off = assetDataCatalogSynth("commercial", {
        mutate: (c: any) => {
            c.app.addons.useAssetDataCatalog.query = {
                ...(c.app.addons.useAssetDataCatalog.query ?? {}),
                scopedCredentials: "off",
            };
        },
        mutateKey: "scopedCredentialsOff",
    });
});

describe("enforce (the default)", () => {
    test("keeps the same role: logical id and name equal to the off cell, so an upgrade updates it in place", () => {
        expect(roleIdOf(enforce)).toBe(roleIdOf(off));
        expect(roleOf(enforce).properties.RoleName).toEqual(roleOf(off).properties.RoleName);
        expect(roleOf(enforce).properties.AssumeRolePolicyDocument).toEqual(
            roleOf(off).properties.AssumeRolePolicyDocument
        );
    });

    test("may assume exactly its own role", () => {
        const id = roleIdOf(enforce);
        const assume = statementsOf(enforce).filter((st) =>
            ([] as string[]).concat(st.Action).includes("sts:AssumeRole")
        );
        expect(assume).toHaveLength(1);
        expect(assume[0].Effect).toBe("Allow");
        expect(assume[0].Resource).toEqual({ "Fn::GetAtt": [id, "Arn"] });
    });

    test("one deploy-time call sets the trust to the Lambda service and the role's own ARN only", () => {
        const calls = selfTrustCalls(enforce);
        expect(calls).toHaveLength(1);
        const text = JSON.stringify(calls[0].properties);
        const id = roleIdOf(enforce);
        expect(text).toContain(id);
        expect(text).toContain("lambda.amazonaws.com");
        expect(text).not.toMatch(/:root|"\*"|AWS\\\\?":\\\\?"\*/);
        // the Delete call writes the Lambda-only trust back
        expect(JSON.stringify(calls[0].properties.Delete)).not.toContain(`${id}\\",\\"Arn`);
    });

    test("the physical id is fixed, so no cleanup Delete removes the self statement after a trust change", () => {
        const calls = selfTrustCalls(enforce);
        expect(calls).toHaveLength(1);
        for (const phase of ["Create", "Update"] as const) {
            const text = JSON.stringify(calls[0].properties[phase]);
            expect(text).toContain('physicalResourceId\\":{\\"id\\":\\"QueryRoleSelfTrust\\"');
        }
        // the digest of the role's template trust is in the statement's Sid, so a changed trust still changes the call
        expect(JSON.stringify(calls[0].properties.Update)).toMatch(/Sid[^S]*Self[0-9a-f]{16}/);
        expect(JSON.stringify(calls[0].properties)).not.toMatch(/QueryRoleSelfTrust-[0-9a-f]/);
    });

    test("the call runs as the stack's shared custom resource role (no new role) with one exact statement", () => {
        const roles = inAddon(enforce.ofType("AWS::IAM::Role")).length;
        expect(roles).toBe(inAddon(off.ofType("AWS::IAM::Role")).length);
        const writes = inAddon(enforce.ofType("AWS::IAM::Policy"))
            .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
            .filter((st) =>
                ([] as string[]).concat(st.Action).includes("iam:UpdateAssumeRolePolicy")
            );
        expect(writes).toHaveLength(1);
        expect(writes[0].Resource).toEqual({ "Fn::GetAtt": [roleIdOf(enforce), "Arn"] });
    });

    test("the handler gets its mode, its role ARN and the results location", () => {
        const env = queryFunction(enforce).properties.Environment.Variables;
        expect(env.DATA_CATALOG_QUERY_SCOPED_CREDENTIALS).toBe("enforce");
        expect(env.DATA_CATALOG_QUERY_ROLE_ARN).toEqual({
            "Fn::GetAtt": [roleIdOf(enforce), "Arn"],
        });
        expect(SynthResult.flatten(env.DATA_CATALOG_QUERY_RESULTS_LOCATION)).toMatch(
            /^s3:\/\/.+\/athena\/$/
        );
    });
});

// Writes the enforce cell's templates for the role trust check when VAMS_TRUST_CHECK_DIR is set (no effect otherwise).
test("writes the templates for the role trust check on request", () => {
    const dir = process.env.VAMS_TRUST_CHECK_DIR;
    if (!dir) return;
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const fs = require("fs");
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const path = require("path");
    fs.mkdirSync(dir, { recursive: true });
    for (const [name, body] of Object.entries(enforce.templates)) {
        fs.writeFileSync(
            path.join(dir, `${name.replace(/[^A-Za-z0-9.-]/g, "_")}.template.json`),
            JSON.stringify(body)
        );
    }
});

describe("the customer managed key", () => {
    test("is named to the session only when the CMK is on", () => {
        const cmk = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => (c.app.useKmsCmkEncryption.enabled = true),
            mutateKey: "scopedCredentialsCmkOn",
        });
        const noCmk = assetDataCatalogSynth("commercial", {
            mutate: (c: any) => (c.app.useKmsCmkEncryption.enabled = false),
            mutateKey: "scopedCredentialsCmkOff",
        });
        expect(
            queryFunction(cmk).properties.Environment.Variables.DATA_CATALOG_QUERY_KMS_KEY_ARN
        ).toBeDefined();
        expect(
            queryFunction(noCmk).properties.Environment.Variables.DATA_CATALOG_QUERY_KMS_KEY_ARN
        ).toBeUndefined();
        expect(selfTrustCalls(cmk)).toHaveLength(1);
    });
});

describe("off", () => {
    test("adds no self-trust, no self-assume and no session settings", () => {
        expect(selfTrustCalls(off)).toHaveLength(0);
        expect(
            statementsOf(off).some((st) =>
                ([] as string[]).concat(st.Action).includes("sts:AssumeRole")
            )
        ).toBe(false);
        const env = queryFunction(off).properties.Environment.Variables;
        expect(env.DATA_CATALOG_QUERY_SCOPED_CREDENTIALS).toBe("off");
        expect(env.DATA_CATALOG_QUERY_ROLE_ARN).toBeUndefined();
    });
});

describe("configuration", () => {
    const configWith = (query: any, preCreated: boolean) =>
        ({
            env: { partition: "aws" },
            app: {
                iamRoleConfig: { useCustomVamsStackRoles: preCreated },
                govCloud: { enabled: false },
                addons: { useAssetDataCatalog: { enabled: true, query } },
            },
        } as any);

    test("defaults to enforce, and to off with pre-created VAMS stack roles", () => {
        const plain = configWith(undefined, false);
        applyAssetDataCatalogDefaults(plain);
        expect(plain.app.addons.useAssetDataCatalog.query.scopedCredentials).toBe("enforce");
        const preCreated = configWith(undefined, true);
        applyAssetDataCatalogDefaults(preCreated);
        expect(preCreated.app.addons.useAssetDataCatalog.query.scopedCredentials).toBe("off");
        const explicit = configWith({ scopedCredentials: "enforce" }, true);
        applyAssetDataCatalogDefaults(explicit);
        expect(explicit.app.addons.useAssetDataCatalog.query.scopedCredentials).toBe("enforce");
    });

    test.each([["yes"], [""], [true]])("refuses %p", (value) => {
        const config = configWith({ scopedCredentials: value }, false);
        applyAssetDataCatalogDefaults(config);
        config.app.addons.useAssetDataCatalog.query.scopedCredentials = value;
        expect(() => validateAssetDataCatalogConfig(config)).toThrow(
            /scopedCredentials must be enforce or off/
        );
    });
});
