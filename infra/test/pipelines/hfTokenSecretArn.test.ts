/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The HuggingFace token of the GPU pipelines (Cosmos, Cosmos 3, GR00T, Image to 3D) can come from an
 * existing Secrets Manager secret named by `huggingFaceTokenSecretArn`, in place of the literal
 * `huggingFaceToken`.
 *
 *  - exactly one of the two is accepted when a token is needed (config validation);
 *  - with the ARN no secret is created, no populate custom resource runs (so the token never enters the
 *    CDK assets bucket and a deploy cannot overwrite a rotated value), and the container execution role
 *    can read only that one secret;
 *  - the literal path is unchanged;
 *  - an Image to 3D deployment that enables only the Blender agent model needs no token.
 */

import {
    HUGGING_FACE_TOKEN_SECRET_ARN_PATTERN,
    validateHuggingFaceTokenSource,
} from "../../config/config";
import { synthTemplate, SynthResult, TemplateName } from "../support/templateSynth";

const SECRET_ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:team/hf-token-AbC123"; // pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
const SECRET_ARN_BY_TEMPLATE: Record<TemplateName, string> = {
    commercial: SECRET_ARN,
    govcloud:
        "arn:aws-us-gov:secretsmanager:us-gov-west-1:123456789012:secret:team/hf-token-AbC123",
    eusovereign:
        "arn:aws-eusc:secretsmanager:eusc-de-east-1:123456789012:secret:team/hf-token-AbC123",
};

// AWS KMS names the service in kms:ViaService with the `.amazonaws.com` suffix in every partition,
// not with the partition's own DNS suffix (`amazonaws.eu` in the European Sovereign Cloud).
const VIA_SECRETS_MANAGER: Record<TemplateName, string> = {
    commercial: "secretsmanager.us-east-1.amazonaws.com",
    govcloud: "secretsmanager.us-gov-west-1.amazonaws.com",
    eusovereign: "secretsmanager.eusc-de-east-1.amazonaws.com",
};

/** Every statement that lets a role decrypt one secret only through Secrets Manager. */
function tokenDecryptStatements(s: SynthResult): { policy: string; statement: any }[] {
    const found: { policy: string; statement: any }[] = [];
    for (const policy of s.ofType("AWS::IAM::Policy")) {
        for (const st of policy.properties.PolicyDocument?.Statement ?? []) {
            const eq = st.Condition?.StringEquals ?? {};
            if (eq["kms:EncryptionContext:SecretARN"] === undefined) continue;
            if (eq["kms:ViaService"] === undefined) continue;
            found.push({ policy: policy.logicalId, statement: st });
        }
    }
    return found;
}

describe("validateHuggingFaceTokenSource", () => {
    it("accepts the literal alone", () => {
        expect(() =>
            validateHuggingFaceTokenSource("useNvidiaCosmos", { huggingFaceToken: "hf_x" }, true)
        ).not.toThrow();
    });

    it("accepts the secret ARN alone, in every partition", () => {
        for (const arn of Object.values(SECRET_ARN_BY_TEMPLATE)) {
            expect(() =>
                validateHuggingFaceTokenSource(
                    "useNvidiaGr00t",
                    { huggingFaceToken: "", huggingFaceTokenSecretArn: arn },
                    true
                )
            ).not.toThrow();
        }
    });

    it("refuses both", () => {
        expect(() =>
            validateHuggingFaceTokenSource(
                "useImageTo3d",
                { huggingFaceToken: "hf_x", huggingFaceTokenSecretArn: SECRET_ARN },
                true
            )
        ).toThrow(/both huggingFaceToken and huggingFaceTokenSecretArn/);
    });

    it("refuses neither when a token is needed", () => {
        expect(() =>
            validateHuggingFaceTokenSource(
                "useNvidiaCosmos3",
                { huggingFaceToken: " ", huggingFaceTokenSecretArn: "" },
                true
            )
        ).toThrow(/requires a HuggingFace token/);
    });

    it("accepts neither when no token is needed", () => {
        expect(() => validateHuggingFaceTokenSource("useImageTo3d", {}, false)).not.toThrow();
    });

    it("refuses an ARN that is not a complete secret ARN", () => {
        for (const bad of [
            "hf_not_an_arn",
            "arn:aws:secretsmanager:us-east-1:123456789012:secret:nosuffix",
            "arn:aws:s3:::bucket",
            "arn:aws:secretsmanager:us-east-1:123:secret:team/x-AbC123",
        ]) {
            expect(HUGGING_FACE_TOKEN_SECRET_ARN_PATTERN.test(bad)).toBe(false);
            expect(() =>
                validateHuggingFaceTokenSource(
                    "useNvidiaCosmos",
                    { huggingFaceTokenSecretArn: bad },
                    true
                )
            ).toThrow(/complete ARN/);
        }
    });
});

function withPipelines(c: any, edit: (key: string, p: any) => void): void {
    c.app.useKmsCmkEncryption = { ...(c.app.useKmsCmkEncryption ?? {}), enabled: true };
    c.app.useGlobalVpc = { ...(c.app.useGlobalVpc ?? {}), enabled: true };
    for (const key of ["useNvidiaCosmos", "useNvidiaCosmos3", "useNvidiaGr00t", "useImageTo3d"]) {
        const p = c.app.pipelines[key];
        p.enabled = true;
        if ("useCodeBuild" in p) p.useCodeBuild = true;
        if (key === "useNvidiaCosmos") {
            p.modelsPredict.text2world2B_v2.enabled = true;
            p.modelsTransfer.transfer2B.enabled = true;
            p.modelsReason.reason2B.enabled = true;
        }
        if (key === "useNvidiaCosmos3") p.modelsOmni.nano16B.enabled = true;
        if (key === "useNvidiaGr00t") p.modelsFinetune.gr00tN1_5_3B.enabled = true;
        edit(key, p);
    }
}

const PIPELINE_SECRET_ID = /HfTokenSecret(Populate)?/i;

function populateResources(s: SynthResult) {
    return s.resources.filter(
        (r) => /HfTokenSecretPopulate/i.test(r.logicalId) || /HfTokenSecretPopulate/i.test(r.stack)
    );
}

describe.each(["commercial", "govcloud", "eusovereign"] as TemplateName[])(
    "%s: HuggingFace token by secret ARN",
    (templateName) => {
        const arn = SECRET_ARN_BY_TEMPLATE[templateName];
        let byArn: SynthResult;
        let literal: SynthResult;

        beforeAll(() => {
            byArn = synthTemplate(templateName, {
                mutateKey: "hf-token-by-arn",
                mutate: (c: any) =>
                    withPipelines(c, (_key, p) => {
                        p.huggingFaceToken = "";
                        p.huggingFaceTokenSecretArn = arn;
                    }),
            });
            literal = synthTemplate(templateName, {
                mutateKey: "hf-token-literal",
                mutate: (c: any) =>
                    withPipelines(c, (_key, p) => {
                        p.huggingFaceToken = "synth-only-token";
                        p.huggingFaceTokenSecretArn = "";
                    }),
            });
        });

        it("[control] the literal path creates a secret and a populate custom resource per pipeline", () => {
            const secrets = literal
                .ofType("AWS::SecretsManager::Secret")
                .filter((r) => PIPELINE_SECRET_ID.test(r.logicalId));
            expect(secrets.length).toBeGreaterThanOrEqual(6);
            expect(
                literal
                    .ofType("AWS::Lambda::Function")
                    .some((r) => /HfTokenSecretPopulate/i.test(r.logicalId))
            ).toBe(true);
        });

        it("the ARN path creates no token secret and no populate resources", () => {
            const secrets = byArn
                .ofType("AWS::SecretsManager::Secret")
                .filter((r) => PIPELINE_SECRET_ID.test(r.logicalId));
            expect(secrets).toEqual([]);
            const populate = byArn
                .ofType("AWS::Lambda::Function")
                .filter((r) => /HfTokenSecretPopulate/i.test(r.logicalId));
            expect(populate).toEqual([]);
            expect(
                byArn
                    .ofType("AWS::IAM::Policy")
                    .some((p) => /HfTokenSecretPopulate/i.test(p.logicalId))
            ).toBe(false);
        });

        it("every Batch job definition that injects HF_TOKEN reads the named secret", () => {
            const jobDefs = byArn.ofType("AWS::Batch::JobDefinition");
            const injected: string[] = [];
            for (const jd of jobDefs) {
                for (const sec of jd.properties.ContainerProperties?.Secrets ?? []) {
                    if (sec.Name === "HF_TOKEN") injected.push(JSON.stringify(sec.ValueFrom));
                }
            }
            expect(injected.length).toBeGreaterThan(0);
            for (const v of injected) expect(v).toContain(arn);
        });

        it("the execution roles read only that secret, with no wildcard on Secrets Manager", () => {
            const reads: string[] = [];
            for (const policy of byArn.ofType("AWS::IAM::Policy")) {
                for (const st of policy.properties.PolicyDocument?.Statement ?? []) {
                    const actions = ([] as string[]).concat(st.Action ?? []);
                    if (!actions.some((a) => a.startsWith("secretsmanager:GetSecretValue")))
                        continue;
                    const resources = ([] as any[])
                        .concat(st.Resource ?? [])
                        .map((r) => JSON.stringify(r));
                    if (resources.some((r) => r.includes(arn))) reads.push(policy.logicalId);
                    for (const r of resources) {
                        expect(r).not.toBe('"*"');
                    }
                }
            }
            expect(reads.length).toBeGreaterThanOrEqual(6);
        });

        it("with the deployment key on, the read is allowed to decrypt only through Secrets Manager for that secret", () => {
            const decrypts: any[] = [];
            for (const policy of byArn.ofType("AWS::IAM::Policy")) {
                for (const st of policy.properties.PolicyDocument?.Statement ?? []) {
                    const ctx = st.Condition?.StringEquals?.["kms:EncryptionContext:SecretARN"];
                    if (ctx === arn) decrypts.push(st);
                }
            }
            expect(decrypts.length).toBeGreaterThanOrEqual(6);
            for (const st of decrypts) {
                expect(st.Condition.StringEquals["kms:ViaService"]).toBe(
                    VIA_SECRETS_MANAGER[templateName]
                );
                expect(([] as string[]).concat(st.Action)).toEqual(["kms:Decrypt"]);
            }
        });

        it("with the token in the stack, every decrypt names Secrets Manager by its .amazonaws.com name, Image to 3D included", () => {
            const decrypts = tokenDecryptStatements(literal);
            expect(decrypts.some((d) => /ImageTo3d/i.test(d.policy))).toBe(true);
            for (const { policy, statement } of decrypts) {
                expect([policy, statement.Condition.StringEquals["kms:ViaService"]]).toEqual([
                    policy,
                    VIA_SECRETS_MANAGER[templateName],
                ]);
            }
        });

        it("Image to 3D with only the Blender agent needs no token", () => {
            const blenderOnly = synthTemplate(templateName, {
                mutateKey: "image-to-3d-blender-only-no-token",
                mutate: (c: any) => {
                    c.app.useGlobalVpc = { ...(c.app.useGlobalVpc ?? {}), enabled: true };
                    const p = c.app.pipelines.useImageTo3d;
                    p.enabled = true;
                    p.useCodeBuild = true;
                    p.huggingFaceToken = "";
                    p.huggingFaceTokenSecretArn = "";
                    for (const m of Object.keys(p.models))
                        p.models[m].enabled = m === "blenderagent";
                },
            });
            const i3dSecrets = blenderOnly
                .ofType("AWS::SecretsManager::Secret")
                .filter((r) => /ImageTo3dHfTokenSecret/i.test(r.logicalId));
            expect(i3dSecrets).toEqual([]);
            const jobDefs = blenderOnly
                .ofType("AWS::Batch::JobDefinition")
                .filter((r) => JSON.stringify(r.properties).includes("blenderagent"));
            expect(jobDefs.length).toBeGreaterThan(0);
        });
    }
);
