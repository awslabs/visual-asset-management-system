/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The deploy-time `cognito-idp:UpdateUserPoolClient` grant (federated sign-in callback URLs) names the
 * user pool it updates; it is not a `*` grant (#2363). The ARN is built with `formatArn`, so it carries the
 * stack's partition.
 */

import { synthTemplate, ALL_TEMPLATES, TemplateName } from "../support/templateSynth";

const oidcFederation = (c: any) => {
    c.app.authProvider.useCognito.enabled = true;
    c.app.authProvider.useCognito.useOidc = true;
    c.app.authProvider.useCognito.useSaml = false;
};

function grantStatements(name: TemplateName) {
    const synth = synthTemplate(name, { mutate: oidcFederation, mutateKey: "oidc-update-client" });
    return synth
        .ofType("AWS::IAM::Role")
        .flatMap((r) => ((r.properties as any).Policies ?? []) as any[])
        .flatMap((p) => (p.PolicyDocument?.Statement ?? []) as any[])
        .concat(
            synth
                .ofType("AWS::IAM::Policy")
                .flatMap((p) => ((p.properties as any).PolicyDocument?.Statement ?? []) as any[])
        )
        .filter((st) =>
            JSON.stringify(st.Action ?? "").includes("cognito-idp:UpdateUserPoolClient")
        );
}

describe("UpdateUserPoolClient grant is scoped to the user pool (#2363)", () => {
    test("commercial: the statement exists and names the pool, not *", () => {
        const statements = grantStatements("commercial");
        expect(statements.length).toBeGreaterThan(0);
        for (const st of statements) {
            const resources = ([] as any[]).concat(st.Resource);
            expect(resources).not.toContain("*");
            expect(JSON.stringify(resources)).toContain("userpool/");
        }
    });

    test("the ARN is partition-aware (no hardcoded partition)", () => {
        for (const st of grantStatements("commercial")) {
            expect(JSON.stringify(st.Resource)).not.toMatch(/arn:aws:/);
            expect(JSON.stringify(st.Resource)).toContain("AWS::Partition");
        }
    });
});

// Cognito federation is commercial-only (configuration validation), so the restricted templates emit no grant.
describe("the restricted templates emit no UpdateUserPoolClient grant", () => {
    test.each(ALL_TEMPLATES.filter((n) => n !== "commercial"))("%s", (name) => {
        const synth = synthTemplate(name);
        expect(
            JSON.stringify(synth.resources.map((r) => r.raw)).includes(
                "cognito-idp:UpdateUserPoolClient"
            )
        ).toBe(false);
    });
});
