/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The catalog prune function: built from the one catalog image, wired to file sync, asset sync and
 * the sweep, and granted exactly the calls `prune_handler.py` makes.
 */

import {
    CATALOG_PRUNE_GLUE_ACTIONS,
    DATA_CATALOG_CATALOG_WRITE_NAG_REASON,
    DATA_CATALOG_GLUE_TABLE_NAG_REASON,
} from "../../../lib/nestedStacks/addon/assetDataCatalog/lambdaBuilder/assetDataCatalogFunctions";
import {
    ASSET_BUCKET_ID_INDEX,
    ASSET_LOCATION_INDEX,
} from "../../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import { ALL_TEMPLATES, Resource, SynthResult } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;
const PRUNE_COMMAND = "prune_handler.lambda_handler";
const inAddon = (resources: Resource[]) => resources.filter((r) => ADDON_STACK.test(r.stack));
const commandOf = (fn: Resource): string => fn.properties.ImageConfig?.Command?.[0] ?? "";

function pruneFunction(s: SynthResult): Resource {
    const found = inAddon(s.ofType("AWS::Lambda::Function")).filter(
        (f) => commandOf(f) === PRUNE_COMMAND
    );
    expect(found).toHaveLength(1);
    return found[0];
}

const roleIdOf = (fn: Resource): string => fn.properties.Role["Fn::GetAtt"][0];

/** Allow statements of every policy (inline and managed) that names the role. */
function allowStatements(s: SynthResult, roleId: string) {
    return inAddon([...s.ofType("AWS::IAM::Policy"), ...s.ofType("AWS::IAM::ManagedPolicy")])
        .filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`))
        .flatMap((p) => p.properties.PolicyDocument.Statement as any[])
        .filter((st) => st.Effect === "Allow")
        .map((st) => ({
            actions: ([] as string[]).concat(st.Action ?? []),
            resources: ([] as any[]).concat(st.Resource ?? []).map((r) => SynthResult.flatten(r)),
            condition: st.Condition,
        }));
}

describe("the prune function", () => {
    test.each(ALL_TEMPLATES)("is built from the one catalog image on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const prune = pruneFunction(s);
        expect(prune.properties.PackageType).toBe("Image");
        expect(prune.properties.Architectures).toEqual(["x86_64"]);
        expect(prune.properties.Timeout).toBe(900);
        expect(prune.properties.MemorySize).toBe(3008);
        expect(prune.properties.FunctionName).toBeUndefined();
        expect("RecursiveLoop" in prune.properties).toBe(false);
        const images = inAddon(s.ofType("AWS::Lambda::Function")).filter(
            (f) => f.properties.PackageType === "Image"
        );
        expect(images).toHaveLength(5); // the four catalog image functions and prune
        expect(new Set(images.map((f) => JSON.stringify(f.properties.Code.ImageUri))).size).toBe(1);
    });

    test("sets the prune environment and no launcher queue", () => {
        const s = assetDataCatalogSynth("commercial");
        const variables = pruneFunction(s).properties.Environment.Variables;
        for (const name of [
            "ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME",
            "ASSET_STORAGE_TABLE_NAME",
            "S3_ASSET_BUCKETS_STORAGE_TABLE_NAME",
            "ASSET_DATA_CATALOG_GLUE_DATABASE",
            "ASSET_DATA_CATALOG_ASSET_SYNC_QUEUE_URL",
            "DATA_CATALOG_QUERY_MAX_QUERY_RUNTIME_SECONDS",
        ]) {
            expect(variables[name]).toBeDefined();
        }
        expect(variables.ASSET_DATA_CATALOG_LAUNCHER_QUEUE_URL).toBeUndefined();
    });

    test.each(ALL_TEMPLATES)(
        "file sync, asset sync and the sweep carry its name and may invoke it on %s",
        (name) => {
            const s = assetDataCatalogSynth(name);
            const prune = pruneFunction(s);
            const callers = inAddon(s.ofType("AWS::Lambda::Function")).filter((f) =>
                [
                    "assetDataCatalogFileSync",
                    "assetDataCatalogAssetSync",
                    "assetDataCatalogReconcileSweep",
                ].some(
                    (h) =>
                        f.properties.Handler ===
                        `handlers.addon.assetDataCatalog.${h}.lambda_handler`
                )
            );
            expect(callers).toHaveLength(3); // the control that the lookup finds them
            for (const caller of callers) {
                const value =
                    caller.properties.Environment.Variables.ASSET_DATA_CATALOG_PRUNE_FUNCTION_NAME;
                expect(JSON.stringify(value)).toContain(prune.logicalId);
                const invoke = allowStatements(s, roleIdOf(caller)).filter((st) =>
                    st.actions.includes("lambda:InvokeFunction")
                );
                expect(
                    invoke.some((st) => st.resources.some((r) => r.includes(prune.logicalId)))
                ).toBe(true);
            }
        }
    );

    test("grants the design row and nothing wider", () => {
        const s = assetDataCatalogSynth("commercial");
        const statements = allowStatements(s, roleIdOf(pruneFunction(s)));

        // SQS: SendMessage on the asset sync queue.
        expect(statements.some((st) => st.actions.includes("sqs:SendMessage"))).toBe(true);
        // No statement names an asset-table index; the control is the asset sync role, which does.
        const names = [ASSET_LOCATION_INDEX, ASSET_BUCKET_ID_INDEX];
        const named = (list: typeof statements) =>
            list.filter((st) =>
                st.resources.some((r) => names.some((n) => r.includes(`index/${n}`)))
            );
        expect(named(statements)).toEqual([]);
        expect(statements.some((st) => st.resources.some((r) => r.endsWith("/index/*")))).toBe(
            false
        );
        // Glue: the actions of CATALOG_PRUNE_GLUE_ACTIONS and no other, on the add-on database.
        const glue = new Set(
            statements.flatMap((st) => st.actions).filter((a) => a.startsWith("glue:"))
        );
        expect([...glue].sort()).toEqual(CATALOG_PRUNE_GLUE_ACTIONS.map((a) => `glue:${a}`).sort());
        // The per-asset table and partition calls are on different resources.
        const glueStatements = statements.filter((st) =>
            st.actions.some((a) => a.startsWith("glue:"))
        );
        expect(glueStatements).toHaveLength(2);
        const tableStatement = glueStatements.find((st) =>
            st.actions.includes("glue:UpdateTable")
        )!;
        const partitionStatement = glueStatements.find((st) =>
            st.actions.includes("glue:BatchUpdatePartition")
        )!;
        expect(tableStatement.resources.some((r) => r.endsWith("/a_*"))).toBe(true);
        expect(partitionStatement.resources.some((r) => r.endsWith("/file_index"))).toBe(true);
        expect(tableStatement.actions.some((a) => a.includes("Partition"))).toBe(false);
        // S3: ListBucketVersions with no condition; PutObject on */.vams-catalog/*; no write outside it.
        const listVersions = statements.filter((st) =>
            st.actions.includes("s3:ListBucketVersions")
        );
        expect(listVersions.length).toBeGreaterThan(0);
        expect(listVersions.every((st) => st.condition === undefined)).toBe(true);
        const writes = statements.filter((st) =>
            st.actions.some((a) =>
                ["s3:PutObject", "s3:PutObjectAcl", "s3:DeleteObjectVersion"].includes(a)
            )
        );
        expect(writes.length).toBeGreaterThan(0); // the control for the loop below
        for (const st of writes) {
            for (const resource of st.resources)
                expect(resource).toMatch(/\/\*\/\.vams-catalog\/\*$/);
        }
        // DynamoDB: exact calls, no stream, no write beyond UpdateItem and the conditional DeleteItem of a dropped
        // table's row and of a `DROPPED#` record (state table only; no PutItem, no BatchWriteItem).
        const dynamo = statements
            .flatMap((st) => st.actions)
            .filter((a) => a.startsWith("dynamodb:"));
        expect(dynamo.sort()).toEqual(
            [
                "dynamodb:DeleteItem",
                "dynamodb:GetItem",
                "dynamodb:GetItem",
                "dynamodb:Query",
                "dynamodb:Query",
                "dynamodb:UpdateItem",
            ].sort()
        );
        // The deployment key only through DynamoDB, S3 and SQS.
        for (const st of statements.filter((x) => x.actions.some((a) => a.startsWith("kms:")))) {
            expect(JSON.stringify(st.condition)).toContain("kms:ViaService");
        }
        // No Parameter Store and no Lambda grant on the prune role.
        expect(statements.flatMap((st) => st.actions).some((a) => a.startsWith("ssm:"))).toBe(
            false
        );
    });

    test("suppresses its IAM5 findings with the add-on reasons", () => {
        const s = assetDataCatalogSynth("commercial");
        const roleId = roleIdOf(pruneFunction(s));
        const policies = inAddon([
            ...s.ofType("AWS::IAM::Policy"),
            ...s.ofType("AWS::IAM::ManagedPolicy"),
        ]).filter((p) => JSON.stringify(p.properties.Roles ?? []).includes(`"${roleId}"`));
        const reasons: string[] = [];
        for (const policy of policies) {
            for (const rule of policy.raw?.Metadata?.cdk_nag?.rules_to_suppress ?? []) {
                if (rule.id === "AwsSolutions-IAM5") reasons.push(rule.reason);
            }
        }
        const resources = policies.length; // the control that the lookup finds the role's policy
        expect(resources).toBeGreaterThan(0);
        expect(reasons).toContain(DATA_CATALOG_CATALOG_WRITE_NAG_REASON);
        expect(reasons.filter((r) => r === DATA_CATALOG_GLUE_TABLE_NAG_REASON)).toHaveLength(1);
    });
});
