/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { synthTemplate, SynthResult, TemplateName } from "../support/templateSynth";
import { nestedTemplateKeyFor } from "../support/iamPolicySize";

/**
 * Size guard for every CloudFormation template the app emits, in the shipped cells and the standard
 * worst cells.
 *
 * CloudFormation rejects a template body over 1,000,000 bytes when it creates the change set:
 * "Template may not exceed 1000000 bytes in size". Nothing is created and an upgrade of an existing
 * stack is refused the same way. The jest synth harness synthesizes fine at any size, so only this
 * guard catches an oversize template before a real deploy (#1535: with `useGlobalVpc.useForAllLambdas`
 * on, ApiBuilder2 reached 1,009,044 bytes once the audit search was added to it). Writing the shared
 * IAM suppressions on the IAM resources alone (#1647) keeps ApiBuilder2 at about 0.65 MB in that cell.
 *
 * WHAT IS MEASURED. The template CloudFormation receives from `cdk synth`, which differs from a bare
 * `app.synth()` in two ways that move the size, so both are reproduced here:
 *
 *  - the CLI turns on `aws:cdk:enable-path-metadata`, a `Metadata.aws:cdk:path` entry on every resource;
 *  - the stack name is spelled into the ARNs, SSM paths and resource names of every Lambda role, so
 *    template size grows with `app.baseStackName`. The harness's own name is shorter than a real one,
 *    so each cell here uses the reference name `vams-core-test26-us-east-1` (26 characters, the shape of
 *    the sandbox stacks and of the documented default `vams-core-prod-us-east-1`).
 *
 * WHICH CELLS. Guarded cells: the shipped template of each partition (commercial, GovCloud, EU
 * Sovereign), and for each of them the "worst" cell a customer can run, which stacks a customer managed
 * key (a KMS grant statement on every role), the global VPC (a VpcConfig block on the VPC-bound
 * functions), Download as Zip and, on the commercial partition only, the Deadline Cloud execution type
 * (each adds Lambdas to ApiBuilder2).
 * Commercial also runs the worst cell with a 20-character `app.baseStackName` (30 characters with the Region),
 * and the NVIDIA GPU cell: every Cosmos and Cosmos 3 model (they share one nested stack) and NVIDIA
 * FoundationFlow (its own nested stack, with its licence acknowledgement), image builds on CodeBuild (larger
 * than a local build), a customer managed key and the global VPC, at the longest base name a us-east-1
 * deployment accepts (`LONGEST_BASE_NAME`). Its Cosmos template is the largest pipeline template:
 * 937,148 bytes with the Cosmos 3 Edge and reasoning models (#3169), 93.7% of the limit, with the
 * Cosmos IAM suppressions written on IAM resources only (#2229). FoundationFlow's own nested template is
 * 131,175 bytes; inside the Cosmos one it would add about 115,000 bytes and leave too little room under the
 * limit for further Cosmos models.
 *
 * NOT GUARDED: `useGlobalVpc.useForAllLambdas`. That option puts a VpcConfig block and a security group
 * on EVERY function and makes ApiBuilder2 the largest template by far (651,446 bytes, 65.1% of the
 * limit, with the audit search built in ApiBuilder3). No customer uses it today and it is deprecated, so its cell
 * only prints its size (informational) and never fails the build.
 *
 * THE THRESHOLDS. A function with its VpcConfig and security group is 14,000 to 29,000 bytes in the API
 * stacks, so the headroom below the limit is room for that many more functions, or for CDK and cdk-nag
 * raising the metadata they stamp on each resource, before a deploy is refused. STANDARD_THRESHOLD_BYTES
 * (940,000) and LONG_NAME_THRESHOLD_BYTES (960,000) sit 6% and 4% below the limit. A template over it fails here, in the pull request that crossed it, with the table
 * printed below. The remedy is to build the new functions in a new nested stack (ApiBuilder3NestedStack
 * already exists, `infra/CLAUDE.md` "API Stack Ceilings"), not to raise the number. For the NVIDIA GPU cell,
 * check first that no suppression is stamped on resources cdk-nag does not read, then split the stack.
 */
jest.setTimeout(900_000);

/** CloudFormation: maximum template body, in bytes. Hard limit, per template. Not adjustable. */
const CFN_HARD_LIMIT_BYTES = 1_000_000;

/**
 * Guarded cells at the reference stack name must stay under STANDARD_THRESHOLD_BYTES (6% below the
 * limit): measured at 635,450 bytes in the largest (commercial worst, ApiBuilder2), so about
 * 300,000 bytes of room. The long-base-name cell stays under LONG_NAME_THRESHOLD_BYTES (4% below):
 * measured at 673,768 bytes, about 286,000 bytes of room. The NVIDIA GPU cell, also at a long base name,
 * has the same bound; its Cosmos template measures 937,148 bytes (93.7% of the limit), about
 * 22,800 bytes of room.
 */
const STANDARD_THRESHOLD_BYTES = 940_000;
const LONG_NAME_THRESHOLD_BYTES = 960_000;

interface Cell {
    name: string;
    template: TemplateName;
    /** Maximum template size for a guarded cell; informational cells have none. */
    threshold?: number;
    /** Informational cells print their size and never fail the build. */
    informational?: boolean;
    /** Characters of app.baseStackName before the Region suffix. */
    baseName?: string;
    mutate?: (c: any) => void;
}

/** The reference base name; with `-<region>` appended this gives `vams-core-test26-us-east-1`. */
const REFERENCE_BASE_NAME = "test26";

/**
 * Name the stack the way `getConfig()` does: the Region is appended to `app.baseStackName`, the core
 * stack is `vams-core-<base>-<region>`, and the SSM parameter prefixes are `/vams-<base>-<region>/...`.
 */
function applyStackName(c: any, baseName: string): void {
    const full = `${baseName}-${c.env.region}`;
    c.app.baseStackName = full;
    c.env.coreStackName = `vams-core-${full}`;
    const prefix = `/vams-${full}`;
    c.resourceNamesSSMParamPrefix = `${prefix}/resourceNames`;
    c.openSearchDomainEndpointSSMParam = `${prefix}/aos/endPoint`;
    c.locationServiceApiKeyArnSSMParam = `${prefix}/location/apiKeyArn`;
    c.webUrlDeploymentSSMParam = `${prefix}/web/deployedUrl`;
}

/**
 * Customer managed key, global VPC (which AOSS then requires to be non-public) and Download as Zip,
 * plus Deadline Cloud where the partition has it (the commercial partition only; GovCloud and EU
 * Sovereign refuse the setting at config validation).
 */
const worst =
    (deadlineCloud: boolean) =>
    (c: any): void => {
        c.app.useKmsCmkEncryption.enabled = true;
        c.app.useGlobalVpc.enabled = true;
        c.app.openSearch.useServerless.allowPublic = false;
        c.app.pipelines.useZipDownloads.enabled = true;
        c.app.pipelines.deadlineCloudExecutionTypeEnabled = deadlineCloud;
    };

/**
 * The longest `app.baseStackName` a us-east-1 deployment can use. `getConfig()` sets no limit, but the
 * large-file upload queue is named `vams-vams-core-<base>-<region>-sqsUploadLargeFile-queue` and Amazon
 * SQS caps a queue name at 80 characters, so `<base>-<region>` is at most 40 characters (30 + `-us-east-1`).
 */
const LONGEST_BASE_NAME = "abcdefghijklmnopqrstuvwxyz0123";

/**
 * Every NVIDIA Cosmos model (Predict, Transfer, Reason) and every Cosmos 3 model, which all build in the
 * one Cosmos nested stack, and NVIDIA FoundationFlow in its own nested stack, with image builds on
 * CodeBuild, a customer managed key and the global VPC (each requires it). The Cosmos template is the
 * largest pipeline template (#2229).
 */
const COSMOS_EVERY_MODEL = (c: any): void => {
    c.app.useKmsCmkEncryption.enabled = true;
    c.app.useGlobalVpc.enabled = true;
    c.app.openSearch.useServerless.allowPublic = false;
    const tokenSecretArn = `arn:${c.env.partition}:secretsmanager:${c.env.region}:${c.env.account}:secret:hf-token-AbCdEf`; // pragma: allowlist secret - synthetic secret ARN for a template-size test, not a secret value
    const models: Record<string, string[]> = {
        useNvidiaCosmos: ["modelsPredict", "modelsTransfer", "modelsReason"],
        useNvidiaCosmos3: ["modelsOmni"],
    };
    for (const [key, blocks] of Object.entries(models)) {
        const p = c.app.pipelines[key];
        p.enabled = true;
        p.useCodeBuild = true;
        p.huggingFaceToken = "";
        p.huggingFaceTokenSecretArn = tokenSecretArn;
        for (const block of blocks) {
            for (const model of Object.values(p[block]) as any[]) model.enabled = true;
        }
    }
    Object.assign(c.app.pipelines.useNvidiaFoundationFlow, {
        enabled: true,
        acceptNvidiaNonCommercialLicense: true,
        useCodeBuild: true,
        huggingFaceToken: "",
        huggingFaceTokenSecretArn: tokenSecretArn,
    });
};

/** Deprecated and unguarded: customer managed key and every function in the VPC (the sandbox cell that first hit the limit). */
const ALL_LAMBDAS_IN_VPC = (c: any): void => {
    c.app.useKmsCmkEncryption.enabled = true;
    c.app.useGlobalVpc.enabled = true;
    c.app.useGlobalVpc.useForAllLambdas = true;
    c.app.openSearch.useServerless.allowPublic = false;
};

const PARTITIONS: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

const COSMOS_CELL: Cell = {
    name: "commercial NVIDIA Cosmos and FoundationFlow every model (KMS, VPC), 30-character base name",
    template: "commercial",
    threshold: LONG_NAME_THRESHOLD_BYTES,
    baseName: LONGEST_BASE_NAME,
    mutate: COSMOS_EVERY_MODEL,
};

const CELLS: Cell[] = [
    ...PARTITIONS.map((template) => ({
        name: `${template} (as shipped)`,
        template,
        threshold: STANDARD_THRESHOLD_BYTES,
    })),
    ...PARTITIONS.map((template) => ({
        name: `${template} worst (KMS, VPC, zip${
            template === "commercial" ? ", Deadline Cloud" : ""
        })`,
        template,
        threshold: STANDARD_THRESHOLD_BYTES,
        mutate: worst(template === "commercial"),
    })),
    {
        name: "commercial worst, 20-character base name",
        template: "commercial" as TemplateName,
        threshold: LONG_NAME_THRESHOLD_BYTES,
        baseName: "abcdefghijklmnopqrst",
        mutate: worst(true),
    },
    COSMOS_CELL,
    // The worst cells with run-time bucket registration on, which adds its service to ApiBuilder3
    // (shipped off, so the cells above never build it).
    ...PARTITIONS.map((template) => ({
        name: `${template} worst with run-time bucket registration`,
        template,
        threshold: STANDARD_THRESHOLD_BYTES,
        mutate: (c: any) => {
            worst(template === "commercial")(c);
            c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
        },
    })),
    // Informational only: deprecated option, not guarded (see the header).
    ...PARTITIONS.map((template) => ({
        name: `${template} useForAllLambdas (deprecated, informational)`,
        template,
        informational: true,
        mutate: ALL_LAMBDAS_IN_VPC,
    })),
];

const CLI_CONTEXT = { "aws:cdk:enable-path-metadata": true };

/** Each cell is synthesized with the reference (or its own) stack name and the CLI's path metadata. */
const synthCell = (cell: Cell): SynthResult =>
    synthTemplate(cell.template, {
        mutate: (c) => {
            applyStackName(c, cell.baseName ?? REFERENCE_BASE_NAME);
            cell.mutate?.(c);
        },
        mutateKey: `${cell.name}::${cell.baseName ?? REFERENCE_BASE_NAME}`,
        context: CLI_CONTEXT,
    });

/** Serialized size of one emitted template. CDK writes templates minified, so this is the S3 object. */
const templateBytes = (s: SynthResult, key: string): number =>
    JSON.stringify(s.templates[key]).length;

/** The construct id a nested template belongs to: the key minus the stack name, `.nested` and the 8-hex id. */
function label(key: string): string {
    if (!key.endsWith(".nested")) return "(core stack)";
    return key
        .replace(/\.nested$/, "")
        .replace(/[0-9A-F]{8}$/, "")
        .replace(/^vamscore[a-z0-9]*?(?=[A-Z])/, "");
}

interface SizeRow {
    key: string;
    label: string;
    bytes: number;
}

function sizesOf(s: SynthResult): SizeRow[] {
    return Object.keys(s.templates)
        .map((key) => ({ key, label: label(key), bytes: templateBytes(s, key) }))
        .sort((a, b) => b.bytes - a.bytes);
}

const pct = (bytes: number): string => `${((bytes / CFN_HARD_LIMIT_BYTES) * 100).toFixed(1)}%`;

const table: string[] = [];

afterAll(() => {
    // One table for the whole file, printed once, so a failing run names the cell and the template.

    console.log(
        `Template body sizes against the ${CFN_HARD_LIMIT_BYTES.toLocaleString()} byte CloudFormation ` +
            `limit (guarded thresholds ${STANDARD_THRESHOLD_BYTES.toLocaleString()} standard, ${LONG_NAME_THRESHOLD_BYTES.toLocaleString()} long base name):\n` +
            table.join("\n")
    );
});

describe("template size guard: no template nears the CloudFormation body limit", () => {
    test.each(CELLS)("$name", (cell) => {
        const s = synthCell(cell);
        const rows = sizesOf(s);

        // Control: a harness that emitted nothing, or only the root, would pass every bound below.
        expect(rows.length).toBeGreaterThan(8);
        expect(rows.filter((r) => r.key.endsWith(".nested")).length).toBeGreaterThan(8);
        expect(rows[0].bytes).toBeGreaterThan(100_000);

        table.push(
            `  ${cell.name} ${
                cell.informational
                    ? "(informational, not guarded)"
                    : `(limit ${cell.threshold!.toLocaleString()})`
            }\n` +
                rows
                    .slice(0, 5)
                    .map(
                        (r) =>
                            `    ${String(r.bytes).padStart(9)}  ${pct(r.bytes).padStart(6)}  ${
                                r.label
                            }`
                    )
                    .join("\n")
        );

        // The deprecated useForAllLambdas cell only reports its size.
        if (cell.informational) return;
        const over = rows.filter((r) => r.bytes > cell.threshold!);
        expect(over.map((r) => `${r.label}: ${r.bytes} bytes (${pct(r.bytes)})`)).toEqual([]);
        // Stated separately so the message for a template over the HARD limit is unmistakable.
        expect(rows.filter((r) => r.bytes >= CFN_HARD_LIMIT_BYTES)).toEqual([]);
    });
});

describe("the NVIDIA GPU cell builds every model at the longest deployable base name", () => {
    // The same synth as the guarded cell above (in-memory cache), so these cost no extra synth.
    const s = (): SynthResult => synthCell(COSMOS_CELL);

    test("the large-file upload queue name is at Amazon SQS's 80-character limit", () => {
        const names = s()
            .ofType("AWS::SQS::Queue")
            .map((q) => q.properties.QueueName)
            .filter(
                (n): n is string => typeof n === "string" && n.endsWith("-sqsUploadLargeFile-queue")
            );
        expect(names.map((n) => n.length)).toEqual([80]);
    });

    test("the Cosmos nested template has a state machine for each of the 14 models", () => {
        const result = s();
        const key = nestedTemplateKeyFor(result, "CosmosBuilderNestedStack");
        const machines = Object.values(
            result.templates[key].Resources as Record<string, any>
        ).filter((r: any) => r.Type === "AWS::StepFunctions::StateMachine");
        expect(machines).toHaveLength(14);
    });

    test("FoundationFlow is built in its own nested stack, with nothing of it in the Cosmos one", () => {
        const result = s();
        const resourcesOf = (construct: string) =>
            Object.entries(
                result.templates[nestedTemplateKeyFor(result, construct)].Resources as Record<
                    string,
                    any
                >
            );
        const foundationFlow = resourcesOf("FoundationFlowBuilderNestedStack");
        expect(
            foundationFlow.filter(([, r]) => r.Type === "AWS::StepFunctions::StateMachine")
        ).toHaveLength(1);
        expect(
            foundationFlow.filter(([, r]) => r.Type === "AWS::Batch::ComputeEnvironment")
        ).toHaveLength(1);
        expect(
            resourcesOf("CosmosBuilderNestedStack")
                .map(([id]) => id)
                .filter((id) => /foundationflow/i.test(id))
        ).toEqual([]);
    });
});

describe("the third API stack carries only the audit search and usage metrics services", () => {
    const s = (): SynthResult => synthCell(CELLS[0]);

    test("the audit log service Lambda is in ApiBuilder3 and not in ApiBuilder2", () => {
        const result = s();
        const stack3 = nestedTemplateKeyFor(result, "ApiBuilder3");
        const stack2 = nestedTemplateKeyFor(result, "ApiBuilder2");
        const handlerIn = (key: string): number =>
            Object.values(result.templates[key].Resources as Record<string, any>).filter(
                (r: any) =>
                    r.Type === "AWS::Lambda::Function" &&
                    r.Properties?.Handler === "handlers.audit.auditLogService.lambda_handler"
            ).length;
        expect(handlerIn(stack3)).toBe(1);
        expect(handlerIn(stack2)).toBe(0);
    });

    test("the tag, tag type and auth constraint Lambdas stay in ApiBuilder2", () => {
        const result = s();
        const handlersIn = (key: string): string[] =>
            Object.values(result.templates[key].Resources as Record<string, any>)
                .filter((r: any) => r.Type === "AWS::Lambda::Function")
                .map((r: any) => String(r.Properties?.Handler));
        const in2 = handlersIn(nestedTemplateKeyFor(result, "ApiBuilder2"));
        const in3 = handlersIn(nestedTemplateKeyFor(result, "ApiBuilder3"));
        for (const h of [
            "handlers.tags.tagService.lambda_handler",
            "handlers.tags.createTag.lambda_handler",
            "handlers.tagTypes.tagTypeService.lambda_handler",
            "handlers.tagTypes.createTagTypes.lambda_handler",
            "handlers.auth.authConstraintsService.lambda_handler",
            "handlers.auth.authConstraintsTemplateService.lambda_handler",
        ]) {
            expect(in2).toContain(h);
        }
        // ApiBuilder3 holds the audit search Lambda, the usage metrics read service and the favorites service and cleanup consumer, nothing else.
        expect([...in3].sort()).toEqual([
            "handlers.audit.auditLogService.lambda_handler",
            "handlers.usageMetrics.favoritesCleanup.lambda_handler",
            "handlers.usageMetrics.favoritesService.lambda_handler",
            "handlers.usageMetrics.usageMetricsService.lambda_handler",
        ]);
    });

    test.each([
        { audit: true, usage: true },
        { audit: true, usage: false },
        { audit: false, usage: true },
        { audit: false, usage: false },
    ])(
        "ApiBuilder3 holds exactly the expected functions (audit search $audit, usage metrics $usage)",
        ({ audit, usage }) => {
            const result = synthTemplate("commercial", {
                mutate: (c: any) => {
                    c.app.auditLogging.search.enabled = audit;
                    c.app.usageMetrics.enabled = usage;
                },
                mutateKey: `api3-audit-${audit}-usage-${usage}`,
            });
            const handlers = Object.values(
                result.templates[nestedTemplateKeyFor(result, "ApiBuilder3")].Resources as Record<
                    string,
                    any
                >
            )
                .filter((r: any) => r.Type === "AWS::Lambda::Function")
                .map((r: any) => String(r.Properties?.Handler))
                .sort();
            // The usage metrics read service, the favorites service and the favorites cleanup
            // consumer are built whatever the switches say (the routes answer 404 when usage metrics
            // are off); the audit service only with audit search on.
            const expected = [
                ...(audit ? ["handlers.audit.auditLogService.lambda_handler"] : []),
                "handlers.usageMetrics.favoritesCleanup.lambda_handler",
                "handlers.usageMetrics.favoritesService.lambda_handler",
                "handlers.usageMetrics.usageMetricsService.lambda_handler",
            ];
            expect(handlers).toEqual(expected);
        }
    );

    test("the audit query table stays in the storage stack", () => {
        const result = s();
        const tablesIn = (key: string): string[] =>
            Object.entries(result.templates[key].Resources as Record<string, any>)
                .filter(([, r]: [string, any]) => r.Type === "AWS::DynamoDB::Table")
                .map(([id]) => id);
        expect(
            tablesIn(nestedTemplateKeyFor(result, "StorageResourcesBuilder")).some((id) =>
                id.startsWith("AuditLogQueriesStorageTable")
            )
        ).toBe(true);
        expect(tablesIn(nestedTemplateKeyFor(result, "ApiBuilder3"))).toEqual([]);
        expect(tablesIn(nestedTemplateKeyFor(result, "ApiBuilder2"))).toEqual([]);
    });

    test("the root orders ApiBuilder3 after storage and resource names, and the REST API after it", () => {
        const result = s();
        const rootKey = Object.keys(result.templates).find((k) => /^vams-core-/.test(k))!;
        const stacks = Object.entries(result.templates[rootKey].Resources as Record<string, any>)
            .filter(([, r]: [string, any]) => r.Type === "AWS::CloudFormation::Stack")
            .map(([id, r]: [string, any]) => ({
                id,
                dependsOn: [r.DependsOn ?? []].flat() as string[],
            }));
        const byConstruct = (construct: string) =>
            stacks.find((st) => st.id.startsWith(`${construct}NestedStack`))!;
        const api3 = byConstruct("ApiBuilder3");
        const names = (construct: string) => byConstruct(construct).id;
        expect(api3.dependsOn).toEqual(
            expect.arrayContaining([
                names("StorageResourcesBuilder"),
                names("ResourceNamesBuilder"),
            ])
        );
        // Rule 9: the stack that renders the routes is created after every stack that registered one.
        expect(byConstruct("RestApi").dependsOn).toContain(api3.id);
    });

    test("the five audit routes are in the REST API's OpenAPI document", () => {
        const result = s();
        const api = result.ofType("AWS::ApiGateway::RestApi")[0];
        const paths = Object.keys(api.properties.Body?.paths ?? {});
        for (const p of [
            "/audit/log-groups",
            "/audit/queries",
            "/audit/queries/{queryId}",
            "/audit/queries/{queryId}/export",
        ]) {
            expect(paths).toContain(p);
        }
    });
});
