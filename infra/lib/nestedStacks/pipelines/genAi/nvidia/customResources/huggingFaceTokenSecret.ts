/*
 * The HuggingFace token secret of a GPU pipeline (Cosmos Predict, Reason and Transfer, Cosmos 3,
 * GR00T, Image to 3D): either created and populated from the literal `huggingFaceToken` config value,
 * or an existing Secrets Manager secret named by `huggingFaceTokenSecretArn`.
 *
 * With the ARN the token never enters the config file, the synthesized template or the CDK assets
 * bucket, and no populate custom resource runs, so a token an operator rotates in the secret is not
 * overwritten by a later deploy. The pipeline only reads the secret.
 *
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as iam from "aws-cdk-lib/aws-iam";
import * as kms from "aws-cdk-lib/aws-kms";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import { NagSuppressions } from "cdk-nag";
import { Construct } from "constructs";
import { Service } from "../../../../../helper/service-helper";
import { populateHuggingFaceTokenSecret } from "./populateHuggingFaceTokenSecret";

export interface HuggingFaceTokenSecretProps {
    /** Construct id of the created secret (kept per pipeline so an upgrade keeps its logical id). */
    secretId: string;
    /** Construct id of the populate custom resource (literal path only). */
    populateId: string;
    description: string;
    /** `huggingFaceToken` config value. */
    literalToken?: string;
    /** `huggingFaceTokenSecretArn` config value. */
    secretArn?: string;
    /** The deployment's customer managed key, when KMS CMK encryption is on. */
    kmsKeyArn?: string;
    /**
     * Create the secret and its populate resource even when no literal is set (the behaviour before the
     * ARN option existed). A pipeline that always needs the credential sets it: `getConfig()` has already
     * refused a missing one there, so it only matters to a synth that skips `getConfig()`.
     */
    createWhenEmpty?: boolean;
}

export interface HuggingFaceTokenSecretResult {
    secret: secretsmanager.ISecret;
    /** True when the secret exists outside this stack (named by ARN). */
    imported: boolean;
    /**
     * Read access for the ECS agent that injects the secret into the container. On an imported secret
     * this is `GetSecretValue` on that one secret, plus `kms:Decrypt` on the deployment key only through
     * Secrets Manager and only for that secret.
     */
    grantRead(role: iam.IRole): void;
}

/**
 * Returns undefined when neither the literal nor the ARN is set (an Image to 3D deployment that enables
 * only the Blender agent model, which gets no token). Config validation guarantees a pipeline that needs
 * a token has exactly one of the two.
 */
export function huggingFaceTokenSecret(
    scope: Construct,
    props: HuggingFaceTokenSecretProps
): HuggingFaceTokenSecretResult | undefined {
    const arn = props.secretArn?.trim() ?? "";
    const literal = props.literalToken?.trim() ?? "";

    if (arn !== "") {
        const secret = secretsmanager.Secret.fromSecretCompleteArn(
            scope,
            `${props.secretId}Imported`,
            arn
        );
        return {
            secret,
            imported: true,
            grantRead: (role) => {
                secret.grantRead(role);
                // The key of an imported secret is unknown to CDK, so grantRead adds no KMS
                // permission. Cover the deployment key (a secret encrypted with it), scoped to this
                // secret and to Secrets Manager. A secret under another customer managed key needs
                // that key's policy to allow this role.
                if (props.kmsKeyArn) {
                    role.addToPrincipalPolicy(
                        new iam.PolicyStatement({
                            actions: ["kms:Decrypt"],
                            resources: [props.kmsKeyArn],
                            conditions: {
                                StringEquals: {
                                    "kms:ViaService": Service("SECRETSMANAGER", false).Endpoint,
                                    "kms:EncryptionContext:SecretARN": arn,
                                },
                            },
                        })
                    );
                }
            },
        };
    }

    if (literal === "" && !props.createWhenEmpty) {
        return undefined;
    }

    const secret = new secretsmanager.Secret(scope, props.secretId, {
        description: props.description,
        // Imported by ARN, not passed as the key object: the grants CDK derives from
        // grantRead/grantWrite then land only on each grantee's own policy. Passing the object
        // writes those grantees into the key's resource policy, which makes the storage stack
        // that owns the key reference this pipeline stack and forms a circular dependency.
        encryptionKey: props.kmsKeyArn
            ? kms.Key.fromKeyArn(scope, "HfTokenSecretKmsKeyRef", props.kmsKeyArn)
            : undefined,
    });

    populateHuggingFaceTokenSecret(scope, props.populateId, secret, literal);

    NagSuppressions.addResourceSuppressions(
        secret,
        [
            {
                id: "AwsSolutions-SMG4",
                reason: "HuggingFace API token is externally managed by the user. Automatic rotation is not applicable as the token lifecycle is controlled by the HuggingFace account holder, not AWS.",
            },
        ],
        true
    );

    return {
        secret,
        imported: false,
        grantRead: (role) => {
            secret.grantRead(role);
        },
    };
}

/** The same, for a pipeline that always needs the secret; throws when config validation was bypassed. */
export function requireHuggingFaceTokenSecret(
    scope: Construct,
    pipelineKey: string,
    props: HuggingFaceTokenSecretProps
): HuggingFaceTokenSecretResult {
    const result = huggingFaceTokenSecret(scope, { ...props, createWhenEmpty: true });
    if (!result) {
        throw new Error(
            `${pipelineKey} needs a HuggingFace credential: set the literal value or the secret ARN option.`
        );
    }
    return result;
}
