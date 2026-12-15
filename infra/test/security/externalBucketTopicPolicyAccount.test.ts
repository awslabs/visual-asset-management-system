/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The notification topics of an external bucket registered with `bucketAccountId` let Amazon S3 publish
 * only for a bucket of that account. The statement the CDK notification destination adds names the
 * bucket ARN alone, so a bucket deleted and re-created under the same name in another account would
 * still match it; for such a bucket the topic policy keeps only the statement that also carries
 * `aws:SourceAccount`. A bucket with no `bucketAccountId` keeps the ARN-only statement (no account is
 * known to bind it to).
 *
 * Covers the same-Region path (storage stack) and the cross-Region path (per-Region notification
 * stack) in every shipped template.
 */

import { SynthResult, synthTemplate, TemplateName, expectAbsent } from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const BUCKET_ACCOUNT = "333333333333";

const BUCKETS = {
    noAccount: "ext-same-noaccount",
    sameRegion: "ext-same-region-acct",
    crossRegion: "ext-cross-region-acct",
};

const withExternalBuckets = (c: any) => {
    c.app.assetBuckets.externalAssetBuckets = [
        {
            bucketArn: `arn:aws:s3:::${BUCKETS.noAccount}`,
            baseAssetsPrefix: "/",
            defaultSyncDatabaseId: "a",
        },
        {
            bucketArn: `arn:aws:s3:::${BUCKETS.sameRegion}`,
            baseAssetsPrefix: "/",
            defaultSyncDatabaseId: "b",
            bucketAccountId: BUCKET_ACCOUNT,
        },
        {
            bucketArn: `arn:aws:s3:::${BUCKETS.crossRegion}`,
            baseAssetsPrefix: "/",
            defaultSyncDatabaseId: "c",
            bucketAccountId: BUCKET_ACCOUNT,
            bucketRegion: "us-west-2",
        },
    ];
};

const s3PublishStatements = (s: SynthResult, bucket: string) =>
    s
        .ofType("AWS::SNS::TopicPolicy")
        .flatMap((policy) =>
            (policy.properties.PolicyDocument.Statement as any[])
                .filter(
                    (st) =>
                        st.Effect === "Allow" &&
                        JSON.stringify(st.Principal?.Service) === '"s3.amazonaws.com"' &&
                        JSON.stringify(st.Condition?.ArnLike?.["aws:SourceArn"]) ===
                            JSON.stringify(`arn:aws:s3:::${bucket}`)
                )
                .map((statement) => ({ logicalId: policy.logicalId, statement }))
        );

describe("an external bucket's topic policy is bound to the bucket owner's account", () => {
    test.each(TEMPLATES)("%s", (template) => {
        const s = synthTemplate(template, {
            mutate: withExternalBuckets,
            mutateKey: "external-topic-account",
        });

        for (const bucket of [BUCKETS.sameRegion, BUCKETS.crossRegion]) {
            const statements = s3PublishStatements(s, bucket);
            // one created-topic and one removed-topic policy
            expect(statements).toHaveLength(2);
            expectAbsent(
                `publish statement for ${bucket} without aws:SourceAccount`,
                statements.filter(
                    ({ statement }) =>
                        statement.Condition?.StringEquals?.["aws:SourceAccount"] !== BUCKET_ACCOUNT
                ),
                {
                    description: "the bucket's topic policies carry a publish statement",
                    count: statements.length,
                }
            );
        }

        // A bucket with no known owner account keeps the bucket-ARN statement.
        const noAccount = s3PublishStatements(s, BUCKETS.noAccount);
        expect(noAccount).toHaveLength(2);
        noAccount.forEach(({ statement }) =>
            expect(statement.Condition?.StringEquals?.["aws:SourceAccount"]).toBeUndefined()
        );
    });
});
