/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * CDK Nag over the EDH Workstations add-on in a synth that has no account (#2215).
 *
 * `edhNag.test.ts` binds the app to an account, as a deployment does. A `cdk synth` with no
 * `env.account` and no AWS credentials is environment-agnostic, and the ARNs the add-on's roles
 * are granted on render differently there: `stack.formatArn` emits the `<AWS::AccountId>`
 * pseudo-parameter, and the service helper leaves the account field empty. The add-on's scoped
 * AwsSolutions-IAM5 suppressions must cover those shapes too, or the synth stops on its roles.
 *
 * The synth is the same widest hybrid `edhNag.test.ts` uses, with the account removed. The
 * controls name the account-less finding each scoped entry covered, on the role that holds the
 * grant, so an empty error list cannot come from a synth that still rendered an account.
 */

import { ACCOUNT, SynthResult, synthTemplate } from "../../support/templateSynth";
import { enableEdhAmiBuilds, enableEdhContainers } from "./support/edhSynth";

// A full-app synth is ~20 s; the rule pack adds to that.
jest.setTimeout(600_000);

const ADDON_PATH = /\/AddonBuilder\/EdhWorkstationsBuilderNestedStack\//;
const policyPath = (module: string): RegExp =>
    new RegExp(`/EdhWorkstationsBuilderNestedStack/${module}/ServiceRole/DefaultPolicy/`);

/** The four roles that hold the per-session Secrets Manager grants. */
const SESSION_SECRET_ROLES = [
    "edhWorkstationService",
    "edhLaunchWorker",
    "edhSessionReconciler",
    "edhAdminService",
];
const SESSION_SECRET_NO_ACCOUNT =
    /\[Resource::arn:[a-z-]+:secretsmanager:[a-z0-9-]+::secret:vams\/edh-session\/\*\]: AwsSolutions-IAM5 was triggered but suppressed/;
const INSTANCE_NO_ACCOUNT =
    /\[Resource::arn:<AWS::Partition>:ec2:[^:\]]+:<AWS::AccountId>:instance\/\*\]: AwsSolutions-IAM5 was triggered but suppressed/;
const KMS_KEY_NO_ACCOUNT =
    /\[Resource::arn:<AWS::Partition>:kms:[^:\]]+:<AWS::AccountId>:key\/\*\]: AwsSolutions-IAM5 was triggered but suppressed/;

const noAccountNagSynth = (): SynthResult =>
    synthTemplate("commercial", {
        mutate: (c: any) => {
            enableEdhAmiBuilds(c);
            enableEdhContainers(c);
            const edh = c.app.addons.useEdhWorkstations;
            edh.sessionBootstrap.enabled = true;
            // The instance roles are the operator's own configuration and always name an account.
            edh.sessionBootstrap.workstationInstanceRoleArns = [
                `arn:${c.env.partition}:iam::${ACCOUNT}:role/EdhDesktopInstanceRole`,
            ];
            // No env.account and no CDK_DEFAULT_ACCOUNT: getConfig() leaves the account undefined.
            delete c.env.account;
        },
        mutateKey: "edhNagNoAccount",
        nag: true,
    });

const loggedUnder = (s: SynthResult, path: RegExp): string[] =>
    s.infos
        .filter((m) => path.test(m.path) && /^CdkNagSuppression/.test(m.message))
        .map((m) => m.message);

describe("CDK Nag over the EDH Workstations add-on in a synth with no account", () => {
    test("[control] each session-secret role's account-less prefix ARN was evaluated and logged as suppressed", () => {
        const s = noAccountNagSynth();
        expect(
            SESSION_SECRET_ROLES.map((module) => [
                module,
                loggedUnder(s, policyPath(module)).some((m) => SESSION_SECRET_NO_ACCOUNT.test(m)),
            ])
        ).toEqual(SESSION_SECRET_ROLES.map((module) => [module, true]));
    });

    test("[control] the instance and KMS key wildcards rendered with the account pseudo-parameter and were logged as suppressed on their own roles alone", () => {
        const s = noAccountNagSynth();
        expect(loggedUnder(s, policyPath("edhLaunchWorker"))).toEqual(
            expect.arrayContaining([expect.stringMatching(INSTANCE_NO_ACCOUNT)])
        );
        expect(loggedUnder(s, policyPath("edhRootKeySync"))).toEqual(
            expect.arrayContaining([
                expect.stringMatching(INSTANCE_NO_ACCOUNT),
                expect.stringMatching(KMS_KEY_NO_ACCOUNT),
            ])
        );
        const elsewhere = s.infos.filter(
            (m) =>
                ADDON_PATH.test(m.path) &&
                ((!policyPath("edhLaunchWorker").test(m.path) &&
                    !policyPath("edhRootKeySync").test(m.path) &&
                    INSTANCE_NO_ACCOUNT.test(m.message)) ||
                    (!policyPath("edhRootKeySync").test(m.path) &&
                        KMS_KEY_NO_ACCOUNT.test(m.message)))
        );
        expect(elsewhere).toEqual([]);
    });

    test("no error-level finding lands under the add-on's construct path", () => {
        const s = noAccountNagSynth();
        const inAddon = s.errors
            .filter((m) => ADDON_PATH.test(m.path))
            .map((m) => `${m.path}: ${m.message}`);
        expect(inAddon).toEqual([]);
    });
});
