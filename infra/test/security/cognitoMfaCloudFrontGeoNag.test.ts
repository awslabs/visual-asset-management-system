/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * AwsSolutions-COG2 (the Cognito user pool does not require MFA) and AwsSolutions-CFR1 (the CloudFront
 * distribution has no geo restriction) are suppressed with a reason on their own resource (#436).
 *
 * Both are deployment policies rather than defects: MFA is optional so each deployment chooses its own
 * policy, and geo restriction, which VAMS does not set, is added by a deployment with its own web ACL
 * policy. Neither suppression changes a resource. Each is scoped to the one L1 resource the rule reports, so the same rule still reports any
 * other user pool or distribution a later change adds.
 *
 * The commercial template has both resources. The GovCloud and EU Sovereign templates serve the web app
 * through an Application Load Balancer, so they have the user pool and no distribution.
 */

import { ALL_TEMPLATES, Resource, synthTemplate, TemplateName } from "../support/templateSynth";

const COG2 = "AwsSolutions-COG2";
const CFR1 = "AwsSolutions-CFR1";

const about = (messages: { path: string; message: string }[], id: string) =>
    messages.filter((m) => m.message.includes(id));

/** The rule ids a resource's `cdk_nag` metadata suppresses. */
const suppressedIds = (resource: Resource): string[] =>
    (resource.raw.Metadata?.cdk_nag?.rules_to_suppress ?? []).map((r: { id: string }) => r.id);

/** synthTemplate() caches each template per file, so the three tests share one synth. */
const synth = (template: TemplateName) => synthTemplate(template, { nag: true });

describe.each(ALL_TEMPLATES)("%s template synthesized with CDK Nag", (template) => {
    test(`${COG2} is suppressed on the user pool and reported nowhere`, () => {
        const s = synth(template);
        expect(about([...s.warnings, ...s.errors], COG2).map((m) => m.path)).toEqual([]);
        // The control: Nag evaluated the rule and logged the suppression on the pool.
        expect(about(s.infos, COG2).map((m) => m.path)).toEqual([
            expect.stringMatching(/\/UserPool\/Resource$/),
        ]);
        const pools = s.ofType("AWS::Cognito::UserPool");
        expect(pools).toHaveLength(1);
        expect(suppressedIds(pools[0])).toContain(COG2);
    });

    test(`${CFR1} is suppressed on the web distribution and reported nowhere`, () => {
        const s = synth(template);
        expect(about([...s.warnings, ...s.errors], CFR1).map((m) => m.path)).toEqual([]);
        const distributions = s
            .ofType("AWS::CloudFront::Distribution")
            .filter((r) => /WebAppDistribution/.test(r.logicalId));
        if (template !== "commercial") {
            // These templates serve the web app through an ALB; the absence is checked above.
            expect(distributions).toEqual([]);
            return;
        }
        expect(distributions).toHaveLength(1);
        expect(suppressedIds(distributions[0])).toContain(CFR1);
        expect(about(s.infos, CFR1).map((m) => m.path)).toEqual([
            expect.stringMatching(/\/WebAppDistribution\/Resource$/),
        ]);
    });

    test("no other resource carries either suppression", () => {
        const s = synth(template);
        const carriers = s.resources
            .filter((r) => suppressedIds(r).some((id) => id === COG2 || id === CFR1))
            .map((r) => r.type)
            .sort();
        expect(carriers).toEqual(
            template === "commercial"
                ? ["AWS::CloudFront::Distribution", "AWS::Cognito::UserPool"]
                : ["AWS::Cognito::UserPool"]
        );
    });
});
