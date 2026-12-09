/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `cdk synth` passes CDK Nag with the ModelOps or RapidPipeline (Amazon ECS) pipeline on and an
 * external asset bucket configured (#2537).
 *
 * Each of the pipelines' Lambda functions gets read access to every asset bucket through
 * `grantReadPermissionsToAllAssetBuckets()`. For an imported external bucket the object ARN is the
 * configured literal, `arn:<partition>:s3:::<bucket>/*`, and the constructs' object-ARN suppression
 * matched only the stack-reference form, so the synth stopped on AwsSolutions-IAM5 for every function.
 *
 * - With one external bucket at its root and one in another account under a base prefix, in each
 *   partition, neither construct has an unsuppressed AwsSolutions-IAM5 finding. Controls: both
 *   external buckets are registered, a Lambda policy in the construct names each one's object ARN,
 *   and the suppression of that ARN is logged.
 * - `suppressCdkNagExternalAssetBucketObjects()` covers exactly the registered buckets' object ARNs: a
 *   grant on an unregistered bucket, on a bucket wildcard or on a key prefix stays a finding, and it
 *   adds nothing when no external bucket is configured.
 */

import * as cdk from "aws-cdk-lib";
import { Annotations, Match, Template } from "aws-cdk-lib/assertions";
import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import { AwsSolutionsChecks } from "cdk-nag";
import * as s3AssetBuckets from "../../lib/helper/s3AssetBuckets";
import { suppressCdkNagExternalAssetBucketObjects } from "../../lib/helper/security";
import { ModelOpsConstruct } from "../../lib/nestedStacks/pipelines/multi/modelOps/constructs/modelOps-construct";
import { RapidPipelineConstruct } from "../../lib/nestedStacks/pipelines/multi/rapidPipeline/constructs/rapidPipeline-construct";
import { ACCOUNT, REGION, makePipelineHarness } from "../support/pipelineConstructHarness";
import { newTestApp } from "../support/testApp";

const OTHER_ACCOUNT = "222222222222";
const ROOT_BUCKET = "vams-test-external-assets";
const PREFIXED_BUCKET = "vams-test-partner-assets";
const IMAGE_URI = `${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com/placeholder:1`;

type PipelineName = "ModelOps" | "RapidPipeline";

const escapeRegExp = (text: string): string => text.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");

/** Registers the two external buckets the way the storage stack does: imported by their ARN. */
function registerExternalBuckets(stack: cdk.Stack, partition: string): void {
    const root = s3.Bucket.fromBucketAttributes(stack, "ExternalRootBucket", {
        bucketArn: `arn:${partition}:s3:::${ROOT_BUCKET}`,
    });
    s3AssetBuckets.addS3AssetBucket(root, "/", "external-root");
    const prefixed = s3.Bucket.fromBucketAttributes(stack, "ExternalPrefixedBucket", {
        bucketArn: `arn:${partition}:s3:::${PREFIXED_BUCKET}`,
        account: OTHER_ACCOUNT,
        region: REGION,
    });
    s3AssetBuckets.addS3AssetBucket(prefixed, "vams/assets/", "external-prefixed", OTHER_ACCOUNT);
}

function buildPipeline(pipeline: PipelineName, partition: string) {
    const h = makePipelineHarness(
        `${pipeline}ExternalBucketNag${partition.replace(/\W/g, "")}`,
        (c) => {
            c.env.partition = partition;
            if (pipeline === "ModelOps") {
                c.app.pipelines.useModelOps.enabled = true;
                c.app.pipelines.useModelOps.ecrContainerImageURI = IMAGE_URI;
                c.app.pipelines.useModelOps.autoRegisterWithVAMS = false;
            } else {
                c.app.pipelines.useRapidPipeline.useEcs.enabled = true;
                c.app.pipelines.useRapidPipeline.useEcs.ecrContainerImageURI = IMAGE_URI;
                c.app.pipelines.useRapidPipeline.useEcs.autoRegisterWithVAMS = false;
            }
        }
    );
    registerExternalBuckets(h.stack, partition);
    const props = {
        config: h.config,
        storageResources: h.storage,
        vpc: h.vpc,
        pipelineSubnetsPrivate: h.subnets,
        pipelineSubnetsIsolated: h.subnets,
        pipelineSecurityGroups: h.securityGroups,
        lambdaCommonBaseLayer: h.lambdaCommonBaseLayer,
        importGlobalPipelineWorkflowV2FunctionName: "importGlobalPipelineWorkflow",
    };
    const construct =
        pipeline === "ModelOps"
            ? new ModelOpsConstruct(h.stack, "ModelOps", props)
            : new RapidPipelineConstruct(h.stack, "RapidPipeline", props);
    cdk.Aspects.of(h.stack).add(
        new AwsSolutionsChecks({ verbose: true, logIgnores: true, reports: false })
    );
    return { stack: h.stack, construct };
}

/** Every resource ARN in the Lambda execution roles' policies of a construct, flattened to text. */
function lambdaPolicyResources(construct: cdk.Stack): string[] {
    const policies = Template.fromStack(construct).findResources("AWS::IAM::Policy");
    return Object.entries<any>(policies)
        .filter(([logicalId]) => logicalId.includes("ServiceRoleDefaultPolicy"))
        .flatMap(([, policy]) => policy.Properties.PolicyDocument.Statement)
        .flatMap((statement: any) => [].concat(statement.Resource ?? []))
        .map((resource: any) => JSON.stringify(resource));
}

describe.each<[string, string]>([
    ["commercial", "aws"],
    ["GovCloud", "aws-us-gov"],
    ["EU Sovereign", "aws-eusc"],
])("%s partition, two external asset buckets", (_label, partition) => {
    test.each<PipelineName>(["ModelOps", "RapidPipeline"])(
        "%s: no unsuppressed AwsSolutions-IAM5 finding",
        (pipeline) => {
            const { stack, construct } = buildPipeline(pipeline, partition);
            const annotations = Annotations.fromStack(stack);
            const inConstruct = (m: { id: string }) => m.id.includes(`/${pipeline}/`);

            // Controls: both external buckets are registered and the functions' policies name each
            // one's object ARN.
            expect(s3AssetBuckets.getS3AssetBucketRecords()).toHaveLength(3);
            const resources = lambdaPolicyResources(construct);
            const objectArns = [ROOT_BUCKET, PREFIXED_BUCKET].map(
                (bucket) => `arn:${partition}:s3:::${bucket}/*`
            );
            for (const objectArn of objectArns) {
                expect(resources).toContain(JSON.stringify(objectArn));
            }

            const errors = annotations
                .findError("*", Match.stringLikeRegexp("AwsSolutions-IAM5"))
                .filter(inConstruct)
                .map((m) => `${m.id}: ${String(m.entry.data).split("\n")[0]}`);
            expect(errors).toEqual([]);

            // Control: the aspect visited the grants and logged each suppression under the external
            // bucket entry's reason, so the clean result above is that entry's doing.
            for (const objectArn of objectArns) {
                const suppressed = annotations
                    .findInfo(
                        "*",
                        Match.stringLikeRegexp(
                            `^CdkNagSuppression\\[Resource::${escapeRegExp(objectArn)}\\]: ` +
                                "AwsSolutions-IAM5 was triggered but suppressed\\.[\\s\\S]*" +
                                "configured external asset buckets"
                        )
                    )
                    .filter(inConstruct);
                expect(suppressed.length).toBeGreaterThan(0);
            }
        }
    );
});

describe("suppressCdkNagExternalAssetBucketObjects", () => {
    /** IAM5 findings on a role granted object access on `objectArns`, after the helper ran. */
    function findings(objectArns: string[], registerExternal: boolean): string[] {
        s3AssetBuckets.getS3AssetBucketRecords().length = 0;
        const stack = new cdk.Stack(newTestApp(), "ExternalBucketObjectsHelper", {
            env: { account: ACCOUNT, region: REGION },
        });
        // The created bucket's ARN is a stack reference, which the helper must leave to the
        // stack-reference entries.
        s3AssetBuckets.addS3AssetBucket(new s3.Bucket(stack, "AssetBucket"), "/", "db");
        if (registerExternal) registerExternalBuckets(stack, "aws");
        const role = new iam.Role(stack, "Grantee", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        });
        role.addToPolicy(
            new iam.PolicyStatement({ actions: ["s3:GetObject"], resources: objectArns })
        );
        suppressCdkNagExternalAssetBucketObjects(stack);
        cdk.Aspects.of(stack).add(new AwsSolutionsChecks({ reports: false }));
        return Annotations.fromStack(stack)
            .findError("*", Match.stringLikeRegexp("AwsSolutions-IAM5"))
            .map((m) => String(m.entry.data).match(/\[(Resource::[^\]]+)\]/)?.[1] ?? "");
    }

    test("suppresses each registered external bucket's object ARN", () => {
        expect(
            findings([`arn:aws:s3:::${ROOT_BUCKET}/*`, `arn:aws:s3:::${PREFIXED_BUCKET}/*`], true)
        ).toEqual([]);
    });

    test.each([
        "arn:aws:s3:::vams-test-unregistered/*",
        "arn:aws:s3:::vams-test-*/*",
        "arn:aws:s3:::*/*",
        `arn:aws:s3:::${ROOT_BUCKET}/vams/*`,
        `arn:aws-us-gov:s3:::${ROOT_BUCKET}/*`,
    ])("leaves %s a finding", (objectArn) => {
        expect(findings([`arn:aws:s3:::${ROOT_BUCKET}/*`, objectArn], true)).toEqual([
            `Resource::${objectArn}`,
        ]);
    });

    test("adds nothing when no external bucket is configured", () => {
        // The control for the first case: the same grant without a registered external bucket is a
        // finding, so a clean result there comes from the helper.
        expect(findings([`arn:aws:s3:::${ROOT_BUCKET}/*`], false)).toEqual([
            `Resource::arn:aws:s3:::${ROOT_BUCKET}/*`,
        ]);
    });
});
