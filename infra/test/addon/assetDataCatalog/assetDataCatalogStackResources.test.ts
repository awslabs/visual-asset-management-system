/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The data plane of the Asset Data Catalog add-on stack: the Glue database and `file_index`, the partition
 * index, the Athena workgroup, the results bucket and the vended log groups, synthesized from the shipped
 * templates in each partition.
 */

import { ADDON_RESOURCE_PARAM_KEYS } from "../../../common/addonResourceParamKeys";
import { DEFAULT_EXECUTION_LOG_READ_PREFIXES } from "../../../config/config";
import { generateUniqueNameHash } from "../../../lib/helper/security";
import { assetDataCatalogPartitionIndexName } from "../../../lib/nestedStacks/addon/assetDataCatalog/assetDataCatalogNames";
import {
    ALL_TEMPLATES,
    Resource,
    SynthResult,
    TemplateName,
    buildTemplateConfig,
    synthTemplate,
} from "../../support/templateSynth";
import {
    assetDataCatalogSynth,
    disableAssetDataCatalog,
    enableAssetDataCatalog,
} from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const hashOf = (name: TemplateName): string => {
    const env = buildTemplateConfig(name, enableAssetDataCatalog).env;
    return generateUniqueNameHash(env.coreStackName, env.account, "assetDataCatalog", 12);
};

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const only = (resources: Resource[]): Resource => {
    expect(resources).toHaveLength(1);
    return resources[0];
};
const workGroupOf = (s: SynthResult): Resource => only(s.ofType("AWS::Athena::WorkGroup"));
const resultsBucketOf = (s: SynthResult): Resource =>
    only(
        s.where("AWS::S3::Bucket", (r) => /^AssetDataCatalogQueryResultsBucket/.test(r.logicalId))
    );

const withKms = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = true;
};

describe("the add-on off", () => {
    test("the add-on off emits no data catalog resource", () => {
        const s = synthTemplate("commercial", {
            mutate: disableAssetDataCatalog,
            mutateKey: "assetDataCatalogOff",
        });
        expect(s.countOfType("AWS::Glue::Database")).toBe(0);
        expect(s.countOfType("AWS::Athena::WorkGroup")).toBe(0);
        expect(s.grep("ASSET_DATA_CATALOG_ADDON")).toEqual([]);
        expect(s.grep("assetDataCatalogQueryResults")).toEqual([]);
    });

    test("the feature switch is published when the add-on is on", () => {
        expect(assetDataCatalogSynth("commercial").grep("ASSET_DATA_CATALOG_ADDON")).not.toEqual(
            []
        );
    });
});

describe("the Glue database and file_index", () => {
    test.each(ALL_TEMPLATES)("the Glue database is named from the frozen hash on %s", (name) => {
        const db = only(assetDataCatalogSynth(name).ofType("AWS::Glue::Database"));
        expect(db.properties.DatabaseInput.Name).toBe("vams_data_catalog_" + hashOf(name));
        // The partition-portable property only.
        expect(db.properties.DatabaseName).toBeUndefined();
    });

    test.each(ALL_TEMPLATES)(
        "file_index has a Location (Glue adds no partition to a table without one) on %s",
        (name) => {
            // A live run: BatchCreatePartition answered "Cannot add partition to a table without location".
            const synth = assetDataCatalogSynth(name);
            const table = only(synth.ofType("AWS::Glue::Table"));
            const location = SynthResult.flatten(
                table.properties.TableInput.StorageDescriptor.Location
            );
            expect(typeof location).toBe("string");
            // An empty prefix of the add-on's own results bucket, beside (never under) Athena's `athena/` output.
            const bucket = only(
                synth
                    .ofType("AWS::S3::Bucket")
                    .filter((b) => /AssetDataCatalogQueryResultsBucket/.test(b.logicalId))
            );
            expect(location).toBe(`s3://\${${bucket.logicalId}}/file_index/`);
        }
    );

    test("file_index is partitioned by db_key and asset_key with partition filtering", () => {
        const table = only(assetDataCatalogSynth("commercial").ofType("AWS::Glue::Table"));
        const input = table.properties.TableInput;
        expect(input.Name).toBe("file_index");
        expect(input.TableType).toBe("EXTERNAL_TABLE");
        expect(input.Parameters["partition_filtering.enabled"]).toBe("true");
        expect(input.PartitionKeys).toEqual([
            { Name: "db_key", Type: "string" },
            { Name: "asset_key", Type: "string" },
        ]);
        const columns: { Name: string; Type: string }[] = input.StorageDescriptor.Columns;
        expect(columns.map((c) => c.Name)).toEqual([
            "database_id",
            "asset_id",
            "relative_key",
            "version_id",
            "file_name",
            "extension",
            "format",
            "size_bytes",
            "last_modified",
            "content_identity",
            "table_names",
            "record_count",
            "start_time_ns",
            "end_time_ns",
            "topics",
            "message_count",
            "schema_hash",
            "cataloged_at",
            "topic_stats",
        ]);
        const types = new Set(columns.map((c) => c.Type));
        expect(types).toContain("bigint");
        expect(types).toContain("timestamp");
        expect(types).toContain("array<string>");
        expect(input.StorageDescriptor.SerdeInfo.SerializationLibrary).toBe(
            "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
        );
        // A live run: the table needs its own Location (see the test above); this pin used to assert none.
        expect(input.StorageDescriptor.Location).toBeDefined();
    });

    test("a changed partition key list names a new index", () => {
        expect(assetDataCatalogPartitionIndexName(["db_key", "asset_key"])).not.toBe(
            assetDataCatalogPartitionIndexName(["db_key", "asset_key", "extra"])
        );
        expect(assetDataCatalogPartitionIndexName(["a", "b"])).toBe(
            assetDataCatalogPartitionIndexName(["a", "b"])
        );
    });

    test("the partition index is created idempotently and never deleted", () => {
        const s = assetDataCatalogSynth("commercial");
        const [call] = s.where("Custom::AWS", (r) => /FileIndexPartitionIndex/.test(r.logicalId));
        expect(call).toBeDefined();
        for (const phase of ["Create", "Update"]) {
            const body = JSON.parse(SynthResult.flatten(call.properties[phase]));
            expect(body.action).toBe("createPartitionIndex");
            expect(body.service).toBe("Glue");
            expect(body.parameters.PartitionIndex).toEqual({
                IndexName: assetDataCatalogPartitionIndexName(["db_key", "asset_key"]),
                Keys: ["db_key", "asset_key"],
            });
            expect(body.parameters.PartitionIndex.IndexName).toMatch(/^db_asset_idx_[0-9a-f]{8}$/);
            expect(body.ignoreErrorCodesMatching).toBe("AlreadyExistsException");
        }
        expect(call.properties.Delete).toBeUndefined();
    });

    test("the partition index call runs as the stack's custom resource role", () => {
        const s = assetDataCatalogSynth("commercial");
        const roles = s.where(
            "AWS::IAM::Role",
            (r) => ADDON_STACK.test(r.stack) && /^VamsAwsCustomResourceRole/.test(r.logicalId)
        );
        const role = only(roles);
        const policies = s.where(
            "AWS::IAM::Policy",
            (p) =>
                p.stack === role.stack &&
                (p.properties.Roles ?? []).some((r: any) => r?.Ref === role.logicalId)
        );
        expect(policies.length).toBeGreaterThan(0);
        const statements = policies.flatMap((p) => p.properties.PolicyDocument.Statement as any[]);
        // Synth cannot prove IAM: it checks the statement this file wrote, not what Glue authorizes. The
        // action set comes from the Service Authorization Reference (CreatePartitionIndex depends on
        // glue:UpdateTable) and was confirmed by a live deploy, where the first deploy with
        // glue:CreatePartitionIndex alone failed with an UpdateTable denial.
        const create = statements.find(
            (st) =>
                Array.isArray(st.Action) &&
                [...st.Action].sort().join() === "glue:CreatePartitionIndex,glue:UpdateTable"
        );
        expect(create).toBeDefined();
        const h = hashOf("commercial");
        const arns = (create.Resource as any[]).map((r) => SynthResult.flatten(r));
        expect(arns).toHaveLength(3);
        expect(arns[0]).toMatch(/:catalog$/);
        expect(arns[1]).toMatch(new RegExp(`:database/vams_data_catalog_${h}$`));
        expect(arns[2]).toMatch(new RegExp(`:table/vams_data_catalog_${h}/file_index$`));
        // The CDK's own per-resource policy is never created.
        expect(
            s.ofType("AWS::IAM::Policy").filter((p) => /CustomResourcePolicy/.test(p.logicalId))
        ).toEqual([]);
    });
});

describe("the Athena workgroup", () => {
    test.each([
        ["commercial", "SSE_S3"],
        ["govcloud", "SSE_KMS"],
    ] as [TemplateName, string][])(
        "the workgroup enforces its configuration on %s",
        (name, enc) => {
            const s = assetDataCatalogSynth(name);
            const wg = workGroupOf(s);
            expect(wg.properties.Name).toBe("vams-data-catalog-" + hashOf(name));
            expect(wg.properties.RecursiveDeleteOption).toBe(true);
            const cfg = wg.properties.WorkGroupConfiguration;
            expect(cfg.EngineVersion.SelectedEngineVersion).toBe("Athena engine version 3");
            expect(cfg.EnforceWorkGroupConfiguration).toBe(true);
            expect(cfg.PublishCloudWatchMetricsEnabled).toBe(true);
            expect(cfg.BytesScannedCutoffPerQuery).toBe(10737418240);
            const result = cfg.ResultConfiguration;
            expect(SynthResult.flatten(result.OutputLocation)).toMatch(/\/athena\/$/);
            expect(result.ExpectedBucketOwner).toBeDefined();
            expect(result.EncryptionConfiguration.EncryptionOption).toBe(enc);
            if (enc === "SSE_KMS") {
                expect(result.EncryptionConfiguration.KmsKey).toBeDefined();
            } else {
                expect(result.EncryptionConfiguration.KmsKey).toBeUndefined();
            }
        }
    );
});

describe("the results bucket", () => {
    test("the results bucket is retained, logged, private and expires results", () => {
        const s = assetDataCatalogSynth("commercial");
        const bucket = resultsBucketOf(s);
        expect(bucket.raw.DeletionPolicy).toBe("Retain");
        expect(bucket.properties.BucketName).toBeUndefined();
        expect(bucket.properties.LoggingConfiguration.LogFilePrefix).toBe(
            "asset-data-catalog-results/"
        );
        const rule = bucket.properties.LifecycleConfiguration.Rules[0];
        expect(rule.ExpirationInDays).toBe(7);
        expect(rule.AbortIncompleteMultipartUpload.DaysAfterInitiation).toBe(1);
        expect(bucket.properties.PublicAccessBlockConfiguration).toEqual({
            BlockPublicAcls: true,
            BlockPublicPolicy: true,
            IgnorePublicAcls: true,
            RestrictPublicBuckets: true,
        });
        const policy = only(
            s.where(
                "AWS::S3::BucketPolicy",
                (r) => r.stack === bucket.stack && r.properties.Bucket?.Ref === bucket.logicalId
            )
        );
        const deny = (policy.properties.PolicyDocument.Statement as any[]).find(
            (st) => st.Effect === "Deny" && st.Condition?.Bool?.["aws:SecureTransport"] === "false"
        );
        expect(deny).toBeDefined();
        const enc = bucket.properties.BucketEncryption.ServerSideEncryptionConfiguration[0];
        expect(enc.ServerSideEncryptionByDefault.SSEAlgorithm).toBe("AES256");
        expect(enc.BucketKeyEnabled).toBeUndefined();
    });

    test("the bucket policy is retained with the bucket", () => {
        const s = assetDataCatalogSynth("commercial");
        const bucket = resultsBucketOf(s);
        const policy = only(
            s.where(
                "AWS::S3::BucketPolicy",
                (r) => r.stack === bucket.stack && r.properties.Bucket?.Ref === bucket.logicalId
            )
        );
        expect(policy.raw.DeletionPolicy).toBe("Retain");
        expect(policy.raw.UpdateReplacePolicy).toBe("Retain");
    });

    test("the results bucket uses the shared key when it is on", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: withKms,
            mutateKey: "kms",
        });
        const enc =
            resultsBucketOf(s).properties.BucketEncryption.ServerSideEncryptionConfiguration[0];
        expect(enc.ServerSideEncryptionByDefault.SSEAlgorithm).toBe("aws:kms");
        expect(enc.ServerSideEncryptionByDefault.KMSMasterKeyID).toBeDefined();
        expect(
            workGroupOf(s).properties.WorkGroupConfiguration.ResultConfiguration
                .EncryptionConfiguration.EncryptionOption
        ).toBe("SSE_KMS");
    });

    test("the storage stack gains no reference to the add-on stack", () => {
        const s = assetDataCatalogSynth("commercial");
        const storage = Object.entries(s.templates).filter(([name]) =>
            /StorageResourcesBuilder/.test(name)
        );
        expect(storage.length).toBeGreaterThan(0);
        for (const [, template] of storage) {
            // The two state tables live in the storage stack (documented exception); nothing else of the add-on does.
            expect(JSON.stringify(template)).not.toMatch(/AddonBuilder|AssetDataCatalogBuilder/);
            expect(
                JSON.stringify(template).replace(/AssetDataCatalog(State|Query)StorageTable/g, "")
            ).not.toMatch(/AssetDataCatalog/);
        }
    });

    test("the results bucket name is self-published under the add-on lane", () => {
        const s = assetDataCatalogSynth("commercial");
        const key = ADDON_RESOURCE_PARAM_KEYS.s3Buckets.assetDataCatalogQueryResults;
        const params = s.where("AWS::SSM::Parameter", (r) =>
            SynthResult.flatten(r.properties.Name).endsWith(`/${key}`)
        );
        expect(params.length).toBeGreaterThanOrEqual(1);
    });
});

describe("the vended log groups", () => {
    test("the catalog state-machine log group is readable through the default prefixes", () => {
        const name = "commercial" as TemplateName;
        const s = assetDataCatalogSynth(name);
        const env = buildTemplateConfig(name, enableAssetDataCatalog).env;
        const group = only(
            s.where("AWS::Logs::LogGroup", (r) =>
                /AssetDataCatalogStateMachineLogGroup/.test(r.logicalId)
            )
        );
        const expected =
            "/aws/vendedlogs/VAMSStateMachine-AssetDataCatalog" +
            generateUniqueNameHash(
                env.coreStackName,
                env.account,
                "AssetDataCatalog-StateMachineLogGroup",
                10
            );
        expect(group.properties.LogGroupName).toBe(expected);
        expect(expected.startsWith(DEFAULT_EXECUTION_LOG_READ_PREFIXES[0].slice(0, -1))).toBe(true);
        expect(group.properties.RetentionInDays).toBe(365);
        expect(group.raw.DeletionPolicy).toBe("Delete");
    });

    test("the Fargate extractor log group exists only with the extractor", () => {
        const name = "commercial" as TemplateName;
        const isExtract = (r: Resource) =>
            /AssetDataCatalogExtractBatchJobLogGroup/.test(r.logicalId);
        expect(assetDataCatalogSynth(name).where("AWS::Logs::LogGroup", isExtract)).toEqual([]);
        const s = assetDataCatalogSynth(name, {
            mutate: (c) => {
                c.app.useGlobalVpc.enabled = true;
                c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
            },
            mutateKey: "assetDataCatalogFargate",
        });
        const env = buildTemplateConfig(name, enableAssetDataCatalog).env;
        const group = only(s.where("AWS::Logs::LogGroup", isExtract));
        expect(group.properties.LogGroupName).toBe(
            "/aws/vendedlogs/Pipelines/AssetDataCatalogExtract" +
                generateUniqueNameHash(
                    env.coreStackName,
                    env.account,
                    "AssetDataCatalogExtractBatchJobLogGroup",
                    10
                )
        );
    });
});
