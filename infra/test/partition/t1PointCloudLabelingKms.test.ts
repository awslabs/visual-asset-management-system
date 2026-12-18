/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: the Point Cloud Labeling pipeline with the shared AWS KMS key on and off, in the whole app.
 *
 * The construct tests build the pipeline alone. This file synthesizes the whole application so the
 * shared key crosses the nested stacks the way a deploy does: a circular dependency, a key object
 * passed where an ARN is needed, or a repository that keeps its name while its encryption flips would
 * fail here and at no earlier tier. Each hybrid enables the pipeline (CodeBuild image build, a weights
 * key and SHA-256, the global VPC it requires) and sets `useKmsCmkEncryption.enabled` explicitly, so
 * the result does not depend on what the shipped template ships. Each "off" assertion carries its
 * positive control: the same stack holds the resource whose encryption is read.
 */

import {
    ALL_TEMPLATES,
    Resource,
    SynthResult,
    TemplateName,
    actionsOf,
    synthTemplate,
} from "../support/templateSynth";

// A full-app synth is ~20 s, and this file needs six of them (kms on and off for each template).
jest.setTimeout(900_000);

const hybrid =
    (kmsOn: boolean) =>
    (c: any): void => {
        c.app.useGlobalVpc.enabled = true;
        c.app.useKmsCmkEncryption.enabled = kmsOn;
        c.app.useKmsCmkEncryption.optionalExternalCmkArn = "";
        const pcl = c.app.pipelines.usePointCloudLabeling;
        pcl.enabled = true;
        pcl.useCodeBuild = true;
        pcl.weights.models.fcaf3d_scannet.key = "models/fcaf3d_scannet/model.pth";
        pcl.weights.models.fcaf3d_scannet.sha256 = "0123456789abcdef".repeat(4);
    };

const cache = new Map<string, SynthResult>();
const pclSynth = (name: TemplateName, kmsOn: boolean): SynthResult => {
    const id = `${name}:${kmsOn}`;
    if (!cache.has(id)) {
        cache.set(
            id,
            synthTemplate(name, {
                mutateKey: `point-cloud-labeling-kms-${kmsOn ? "on" : "off"}`,
                mutate: hybrid(kmsOn),
                nag: true,
            })
        );
    }
    return cache.get(id)!;
};

const pclStack = (s: SynthResult): string => {
    const stacks = Object.keys(s.templates).filter((k) => k.includes("PointCloudLabelingBuilder"));
    expect(stacks).toHaveLength(1);
    return stacks[0];
};

const inPclStack = (s: SynthResult): Resource[] => {
    const stack = pclStack(s);
    return s.resources.filter((r) => r.stack === stack);
};

const ofType = (s: SynthResult, type: string): Resource[] =>
    inPclStack(s).filter((r) => r.type === type);

/** Every Allow statement of the stack's IAM policies and of the inline policies of its roles. */
const allowStatements = (s: SynthResult): any[] => {
    const documents: any[] = [];
    for (const policy of ofType(s, "AWS::IAM::Policy")) {
        documents.push(policy.properties.PolicyDocument);
    }
    for (const role of ofType(s, "AWS::IAM::Role")) {
        for (const inline of (role.properties.Policies ?? []) as any[]) {
            documents.push(inline.PolicyDocument);
        }
    }
    return documents
        .flatMap((d) => (Array.isArray(d.Statement) ? d.Statement : [d.Statement]))
        .filter((st) => st.Effect === "Allow");
};

const kmsStatements = (s: SynthResult): any[] =>
    allowStatements(s).filter((st) => actionsOf(st).some((a) => a.startsWith("kms:")));

describe("Point Cloud Labeling with the shared key on", () => {
    test.each(ALL_TEMPLATES)("%s: the repository is named and encrypted for the key", (name) => {
        const s = pclSynth(name, true);
        const repositories = ofType(s, "AWS::ECR::Repository");
        expect(repositories).toHaveLength(1);
        const repository = repositories[0].properties;
        expect(repository.RepositoryName).toMatch(/-pcl-kms$/);
        expect(repository.EncryptionConfiguration.EncryptionType).toBe("KMS");
        expect(repository.EncryptionConfiguration.KmsKey).toBeDefined();
    });

    test.each(ALL_TEMPLATES)("%s: the weights bucket is encrypted with the key", (name) => {
        const s = pclSynth(name, true);
        const buckets = ofType(s, "AWS::S3::Bucket");
        expect(buckets.length).toBeGreaterThan(0);
        for (const bucket of buckets) {
            const rule =
                bucket.properties.BucketEncryption.ServerSideEncryptionConfiguration[0]
                    .ServerSideEncryptionByDefault;
            expect(rule.SSEAlgorithm).toBe("aws:kms");
            expect(rule.KMSMasterKeyID).toBeDefined();
        }
    });

    test.each(ALL_TEMPLATES)(
        "%s: the job role reaches the key by ARN, never by wildcard",
        (name) => {
            const s = pclSynth(name, true);
            const statements = kmsStatements(s);
            expect(statements.length).toBeGreaterThan(0);
            for (const statement of statements) {
                const resources = ([] as any[]).concat(statement.Resource ?? []);
                expect(resources.length).toBeGreaterThan(0);
                expect(resources).not.toContain("*");
                expect(JSON.stringify(resources)).not.toMatch(/"arn:[^"]*:kms:[^"]*:key\/\*"/);
            }
            const dataKey = statements.filter((st) =>
                actionsOf(st).includes("kms:GenerateDataKey*")
            );
            expect(dataKey.length).toBeGreaterThan(0);
        }
    );

    test.each(ALL_TEMPLATES)("%s: no key administration reaches a pipeline role", (name) => {
        const s = pclSynth(name, true);
        // Control: the key statements are there to be read.
        expect(kmsStatements(s).length).toBeGreaterThan(0);
        const administrative =
            /^kms:(Create|Delete|Disable|Enable|Put|Schedule|Update|Revoke|Retire|Tag|Untag)/;
        const actions = kmsStatements(s).flatMap((st) => actionsOf(st));
        expect(actions.filter((a) => administrative.test(a) && a !== "kms:CreateGrant")).toEqual(
            []
        );
    });

    test.each(ALL_TEMPLATES)(
        "%s: the container job role holds only the key actions S3 reads and writes need",
        (name) => {
            const s = pclSynth(name, true);
            const jobRole = ofType(s, "AWS::IAM::Role").find((r) =>
                r.logicalId.includes("PointCloudLabelingJobRole")
            );
            // Control: the role is found and carries its inline policies.
            expect(jobRole).toBeDefined();
            const statements = ((jobRole!.properties.Policies ?? []) as any[])
                .flatMap((p) => p.PolicyDocument.Statement)
                .filter((st) => st.Effect === "Allow");
            const keyStatements = statements.filter((st) =>
                actionsOf(st).some((a) => a.startsWith("kms:"))
            );
            expect(keyStatements.length).toBeGreaterThan(0);
            const keyActions = new Set(keyStatements.flatMap((st) => actionsOf(st)));
            for (const forbidden of [
                "kms:CreateGrant",
                "kms:ListKeys",
                "kms:ListAliases",
                "kms:Encrypt",
                "kms:ReEncrypt*",
            ]) {
                expect(keyActions.has(forbidden)).toBe(false);
            }
            for (const needed of ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"]) {
                expect(keyActions.has(needed)).toBe(true);
            }
        }
    );

    test.each(ALL_TEMPLATES)(
        "%s: the pipeline stack builds with the key on and Nag is clean",
        (name) => {
            const s = pclSynth(name, true);
            expect(ofType(s, "AWS::Batch::JobDefinition").length).toBeGreaterThan(0);
            expect(s.errors.filter((e) => /PointCloudLabeling/i.test(e.path))).toEqual([]);
        }
    );
});

describe("Point Cloud Labeling with the shared key off", () => {
    test.each(ALL_TEMPLATES)("%s: the repository keeps the plain name and AES-256", (name) => {
        const s = pclSynth(name, false);
        const repositories = ofType(s, "AWS::ECR::Repository");
        // Control: the repository whose encryption is read is in the stack.
        expect(repositories).toHaveLength(1);
        const repository = repositories[0].properties;
        expect(repository.RepositoryName).toMatch(/-pcl$/);
        expect(repository.EncryptionConfiguration?.EncryptionType ?? "AES256").toBe("AES256");
    });

    test.each(ALL_TEMPLATES)(
        "%s: the weights bucket falls back to S3-managed encryption",
        (name) => {
            const s = pclSynth(name, false);
            const buckets = ofType(s, "AWS::S3::Bucket");
            expect(buckets.length).toBeGreaterThan(0);
            for (const bucket of buckets) {
                const rule =
                    bucket.properties.BucketEncryption.ServerSideEncryptionConfiguration[0]
                        .ServerSideEncryptionByDefault;
                expect(rule.SSEAlgorithm).toBe("AES256");
                expect(rule.KMSMasterKeyID).toBeUndefined();
            }
        }
    );

    test.each(ALL_TEMPLATES)("%s: no pipeline role holds a key permission", (name) => {
        const s = pclSynth(name, false);
        // Control: the job role has policies, so an empty key list is a finding and not a blank read.
        expect(allowStatements(s).length).toBeGreaterThan(0);
        expect(kmsStatements(s)).toEqual([]);
    });
});

describe("Point Cloud Labeling flips between key on and off without a name clash", () => {
    test.each(ALL_TEMPLATES)("%s: the two repository names differ", (name) => {
        const on = ofType(pclSynth(name, true), "AWS::ECR::Repository")[0].properties
            .RepositoryName;
        const off = ofType(pclSynth(name, false), "AWS::ECR::Repository")[0].properties
            .RepositoryName;
        // An explicitly named repository cannot be replaced under the same name, and its encryption is
        // immutable, so turning the key on or off must change the name.
        expect(on).not.toEqual(off);
    });
});
