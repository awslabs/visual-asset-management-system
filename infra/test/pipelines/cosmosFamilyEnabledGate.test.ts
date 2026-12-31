/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `useNvidiaCosmos.enabled` is the switch for the Cosmos Predict, Transfer and Reason pipelines.
 *
 * The Cosmos nested stack is created when either `useNvidiaCosmos` or `useNvidiaCosmos3` is enabled, and
 * it hosts both families. Each family's own `enabled` switch therefore has to gate that family's
 * resources inside the stack: with `useNvidiaCosmos.enabled` false and Cosmos 3 on, a Transfer, Reason or
 * Predict model flag left at `true` must deploy nothing (no compute environment, job definition, Lambda
 * or CodeBuild image build). `getConfig()` validates those models and their Hugging Face token source only
 * while the family is enabled, so a pipeline deployed past the switch is also unvalidated.
 *
 * Asserted on the emitted templates, because what deploys is what CloudFormation receives.
 */

import { Resource, SynthResult, synthTemplate } from "../support/templateSynth";

/** Cosmos 3 Nano on, every Predict/Transfer/Reason model flag on, both families on CodeBuild. */
function cosmosFlagsWith(cosmosEnabled: boolean) {
    return (c: any) => {
        c.app.useGlobalVpc.enabled = true;

        const cosmos = c.app.pipelines.useNvidiaCosmos;
        cosmos.enabled = cosmosEnabled;
        cosmos.useCodeBuild = true;
        cosmos.useWarmInstances = false;
        const models = [
            cosmos.modelsPredict?.text2world2B_v2,
            cosmos.modelsTransfer?.transfer2B,
            cosmos.modelsReason?.reason2B,
        ];
        for (const model of models) {
            if (model) {
                model.enabled = true;
                model.autoRegisterWithVAMS = false;
            }
        }

        const cosmos3 = c.app.pipelines.useNvidiaCosmos3;
        cosmos3.enabled = true;
        cosmos3.useCodeBuild = true;
        cosmos3.useWarmInstances = false;
        if (cosmos3.modelsOmni?.nano16B) {
            cosmos3.modelsOmni.nano16B.enabled = true;
            cosmos3.modelsOmni.nano16B.autoRegisterWithVAMS = false;
        }
    };
}

/** Construct ids the Cosmos builder gives each family's pipeline construct. */
const FAMILY_CONSTRUCTS: Record<string, RegExp> = {
    predict: /^CosmosPredictPipeline/,
    transfer: /^CosmosTransferPipeline/,
    reason: /^CosmosReasonPipeline/,
    cosmos3: /^Cosmos3Pipeline/,
};

/** Image build ids the Cosmos CodeBuild construct gives each family's ECR repository and project. */
const FAMILY_BUILDS: Record<string, RegExp> = {
    predict: /^CosmosCodeBuild(EcrRepo|CodeBuild)predictv2/,
    transfer: /^CosmosCodeBuild(EcrRepo|CodeBuild)transfer/,
    reason: /^CosmosCodeBuild(EcrRepo|CodeBuild)reason/,
    cosmos3: /^CosmosCodeBuild(EcrRepo|CodeBuild)cosmos3/,
};

function familyResources(synth: SynthResult, family: string): Resource[] {
    return synth.resources.filter((r) => FAMILY_CONSTRUCTS[family].test(r.logicalId));
}

function familyImageBuilds(synth: SynthResult, family: string): string[] {
    return synth.resources
        .filter((r) => r.type === "AWS::CodeBuild::Project" || r.type === "AWS::ECR::Repository")
        .filter((r) => FAMILY_BUILDS[family].test(r.logicalId))
        .map((r) => `${r.type} ${r.logicalId}`);
}

describe("Cosmos family enabled switch inside the Cosmos nested stack", () => {
    const enabled = () =>
        synthTemplate("commercial", {
            mutate: cosmosFlagsWith(true),
            mutateKey: "cosmos-family-gate-cosmos-on-cosmos3-on",
        });
    const disabled = () =>
        synthTemplate("commercial", {
            mutate: cosmosFlagsWith(false),
            mutateKey: "cosmos-family-gate-cosmos-off-cosmos3-on",
        });

    test("with useNvidiaCosmos enabled, the Predict, Transfer and Reason pipelines and image builds are emitted", () => {
        // The positive control: the absence assertions below hold for a synth that emitted nothing.
        const synth = enabled();
        for (const family of ["predict", "transfer", "reason", "cosmos3"]) {
            expect({ family, emitted: familyResources(synth, family).length > 0 }).toEqual({
                family,
                emitted: true,
            });
            expect({ family, built: familyImageBuilds(synth, family).length > 0 }).toEqual({
                family,
                built: true,
            });
        }
    });

    test("with useNvidiaCosmos disabled and Cosmos 3 on, no Predict, Transfer or Reason resource is emitted", () => {
        const synth = disabled();
        // Cosmos 3 still deploys, so the nested stack exists and the check below is not vacuous.
        expect(familyResources(synth, "cosmos3").length).toBeGreaterThan(0);
        expect(familyImageBuilds(synth, "cosmos3").length).toBeGreaterThan(0);

        for (const family of ["predict", "transfer", "reason"]) {
            const leftovers = familyResources(synth, family).map((r) => `${r.type} ${r.logicalId}`);
            expect({ family, leftovers }).toEqual({ family, leftovers: [] });
            expect({ family, imageBuilds: familyImageBuilds(synth, family) }).toEqual({
                family,
                imageBuilds: [],
            });
        }
    });
});
