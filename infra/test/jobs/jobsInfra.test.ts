/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as fs from "fs";
import * as path from "path";
import {
    SynthResult,
    TemplateName,
    lambdaByHandler,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";
import { JOB_ROUTES } from "../../lib/lambdaBuilder/jobsFunctions";
import { AUTH_DEFAULTS_SEED_TIMESTAMP } from "../../lib/helper/seedCustomResource";
import { RESOURCE_PARAM_KEYS } from "../../common/resourceParamKeys";

/**
 * The deployment side of the core Jobs framework (#3340): the table and its indexes, the function, its
 * IAM, the switch variable that keeps an add-on job kind off while its add-on is off, the seed of the
 * admin `job` constraint, and the parity of names the backend and the CDK must share.
 */
jest.setTimeout(900_000);

const REPO = path.join(__dirname, "..", "..", "..");
const HANDLER = "handlers.jobs.jobsService.lambda_handler";
const PARTITIONS: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

const read = (...parts: string[]): string => fs.readFileSync(path.join(REPO, ...parts), "utf-8");
const text = (value: unknown): string => JSON.stringify(value);

const tablesOf = (s: SynthResult) =>
    s.where("AWS::DynamoDB::Table", (r) => r.logicalId.startsWith("JobsStorageTable"));

describe.each(PARTITIONS)("the jobs table (%s)", (template) => {
    const s = synthTemplate(template);

    test("is one table in the second storage stack with the key, TTL and indexes the backend reads", () => {
        const tables = tablesOf(s);
        expect(tables).toHaveLength(1);
        const table = tables[0];
        expect(table.stack).toMatch(/StorageResourcesBuilder2/);
        expect(table.properties.KeySchema).toEqual([{ AttributeName: "jobId", KeyType: "HASH" }]);
        expect(table.properties.TimeToLiveSpecification).toEqual({
            AttributeName: "expiresAt",
            Enabled: true,
        });
        expect(table.properties.BillingMode).toBe("PAY_PER_REQUEST");
        expect(table.raw.DeletionPolicy).toBe("Retain");
        expect(table.properties.PointInTimeRecoverySpecification).toEqual({
            PointInTimeRecoveryEnabled: true,
        });
        expect(table.properties.SSESpecification?.SSEEnabled).toBe(true);
        const indexes = Object.fromEntries(
            (table.properties.GlobalSecondaryIndexes as any[]).map((i) => [i.IndexName, i])
        );
        expect(Object.keys(indexes).sort()).toEqual([
            "ByOwnerIndex",
            "ByOwnerOpenIndex",
            "ByScopeIndex",
        ]);
        expect(indexes.ByOwnerIndex.KeySchema).toEqual([
            { AttributeName: "ownerUserId", KeyType: "HASH" },
            { AttributeName: "jobId", KeyType: "RANGE" },
        ]);
        expect(indexes.ByScopeIndex.KeySchema).toEqual([
            { AttributeName: "scopeKey", KeyType: "HASH" },
            { AttributeName: "jobId", KeyType: "RANGE" },
        ]);
        // Sparse and keys only: it holds open jobs and is not rewritten by a content change.
        expect(indexes.ByOwnerOpenIndex.KeySchema).toEqual([
            { AttributeName: "ownerOpenKey", KeyType: "HASH" },
            { AttributeName: "jobId", KeyType: "RANGE" },
        ]);
        expect(indexes.ByOwnerOpenIndex.Projection).toEqual({ ProjectionType: "KEYS_ONLY" });
    });

    test("is published under the SSM key the backend resolves", () => {
        // The name is published in a resource-name chunk parameter (resourceNamesBuilder), as every table's.
        expect(text(s.templates)).toContain("dynamoTables/jobsStorage");
        expect(RESOURCE_PARAM_KEYS.dynamoTables.jobsStorage).toBe("dynamoTables/jobsStorage");
        expect(read("backend/backend/common/resourceNames.py")).toContain(
            'ResourceParamKey("dynamoTables/jobsStorage", ("JOBS_STORAGE_TABLE_NAME",))'
        );
        expect(read("infra/deploymentDataMigration/tools/ssm_resource_lookup.py")).toContain(
            'JOBS_STORAGE_TABLE = "dynamoTables/jobsStorage"'
        );
    });

    test("the index names equal the ones the backend queries", () => {
        const store = read("backend/backend/common/jobs/store.py");
        const storage = read("infra/lib/nestedStacks/storage/storageBuilder-nestedStack.ts");
        for (const [py, ts] of [
            ["OWNER_INDEX", "JOBS_OWNER_INDEX"],
            ["SCOPE_INDEX", "JOBS_SCOPE_INDEX"],
            ["OPEN_INDEX", "JOBS_OWNER_OPEN_INDEX"],
        ]) {
            const pyValue = new RegExp(`^${py} = "([A-Za-z]+)"`, "m").exec(store)?.[1];
            const tsValue = new RegExp(`export const ${ts} = "([A-Za-z]+)"`).exec(storage)?.[1];
            expect(pyValue).toBeDefined();
            expect(pyValue).toBe(tsValue);
        }
    });
});

describe.each(PARTITIONS)("the jobs function (%s)", (template) => {
    const s = synthTemplate(template);
    const fn = lambdaByHandler(s, HANDLER);
    const statements = statementsOf(s, fn);
    const onJobsTable = statements.filter((st) => text(st.Resource).includes("JobsStorageTable"));

    test("holds GetItem, PutItem, UpdateItem and Query on the jobs table and its three indexes, and nothing else on it", () => {
        expect(onJobsTable).toHaveLength(1);
        const actions = ([] as string[]).concat(onJobsTable[0].Action).sort();
        expect(actions).toEqual([
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        ]);
        const resources = ([] as any[]).concat(onJobsTable[0].Resource).map(text);
        expect(resources).toHaveLength(4);
        for (const index of ["ByOwnerIndex", "ByScopeIndex", "ByOwnerOpenIndex"]) {
            expect(resources.filter((r) => r.includes(`/index/${index}`))).toHaveLength(1);
        }
        expect(text(onJobsTable)).not.toMatch(/dynamodb:(Delete|Scan|\*)/);
    });

    test.each(["AssetStorageTable", "DatabaseStorageTable"])(
        "reads %s with GetItem only, for the framework's scope check",
        (table) => {
            const onTable = statements.filter((st) =>
                ([] as any[]).concat(st.Resource).some((r) => text(r).includes(table))
            );
            const grants = onTable.flatMap((st) => ([] as string[]).concat(st.Action));
            expect(grants).toContain("dynamodb:GetItem");
            expect(grants.filter((a) => /Put|Update|Delete|Query|Scan/.test(a))).toEqual([]);
        }
    );

    test("holds no other data service", () => {
        const services = new Set(
            statements.flatMap((st) =>
                ([] as string[]).concat(st.Action).map((a) => a.split(":")[0])
            )
        );
        // The authz and resource-name reads, the paging secret, the audit log writes and the key, and the
        // invoke of the add-on job kind functions their lanes grant (the catalog query function in this template).
        for (const service of services) {
            expect(["dynamodb", "ssm", "secretsmanager", "logs", "kms", "ec2", "lambda"]).toContain(
                service
            );
        }
        const invokes = statements.filter((st) =>
            ([] as string[]).concat(st.Action).some((a) => a.startsWith("lambda:"))
        );
        for (const st of invokes) {
            expect(([] as string[]).concat(st.Action)).toEqual(["lambda:InvokeFunction"]);
            expect(JSON.stringify(st.Resource)).not.toContain('"*"');
        }
    });

    test("serves the job routes and only those", () => {
        const paths = JOB_ROUTES.map((r) => `${r.method} ${r.routePath}`).sort();
        expect(paths).toEqual([
            "GET /jobs",
            "GET /jobs/all-users",
            "GET /jobs/kinds",
            "GET /jobs/{jobId}",
            "POST /jobs",
            "POST /jobs/{jobId}/cancel",
            "POST /jobs/{jobId}/outputs/{outputId}/url",
        ]);
    });
});

describe("the add-on switch list of the jobs function", () => {
    const envOf = (s: SynthResult): string => {
        const value = lambdaByHandler(s, HANDLER).properties.Environment?.Variables
            ?.ADDON_FEATURES_ENABLED;
        expect(value).toBeDefined();
        return text(value);
    };

    test("is set in every partition, so an add-on job kind is decided by the deployment, not by an absent variable", () => {
        for (const template of PARTITIONS) {
            const value = envOf(synthTemplate(template));
            expect(typeof value).toBe("string");
        }
    });

    test("lists the switches that are on and leaves out the ones that are off", () => {
        const on = envOf(synthTemplate("commercial"));
        expect(on).toContain("AUDITLOGSEARCH");
        expect(on).not.toContain("RUNTIMEBUCKETS");
        expect(on).not.toContain("EDH_WORKSTATIONS");
        const off = envOf(
            synthTemplate("commercial", {
                mutate: (c: any) => {
                    c.app.auditLogging.search.enabled = false;
                    c.app.assetBuckets.runtimeRegistration = {
                        enabled: true,
                        regions: [],
                        maxBuckets: 25,
                    };
                },
                mutateKey: "jobs-env-audit-off-buckets-on",
            })
        );
        expect(off).not.toContain("AUDITLOGSEARCH");
        expect(off).toContain("RUNTIMEBUCKETS");
    });
});

describe("the seeded admin job constraint", () => {
    const s = synthTemplate("commercial");
    const seed = s
        .ofType("Custom::AWS")
        .filter((r) => /AuthBuilder/.test(r.stack))
        .map((r) => SynthResult.flatten(r.properties.Create ?? ""))
        .filter((create) => create.includes("initial_admin_allow_all_jobs"));

    test("is one item that grants GET on job and nothing else", () => {
        expect(seed).toHaveLength(1);
        expect(seed[0]).toContain("admin-allow-get-all-jobs");
        expect(seed[0]).not.toMatch(/admin-allow-(put|post|delete)-all-jobs/);
        expect(seed[0]).toContain('\\"field\\":\\"jobId\\"');
        expect(seed[0]).toContain('"objectType":{"S":"job"}');
        // The seed time is not moved for the job item: a new item is created once, and the others are not
        // rewritten. It carries the deployment's seed time, whatever moved that last.
        expect(seed[0]).toContain(AUTH_DEFAULTS_SEED_TIMESTAMP);
    });
});
