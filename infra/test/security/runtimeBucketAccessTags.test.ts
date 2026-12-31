/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The access tags of the buckets registered at run time (#1735), over the whole app.
 *
 * A bucket registered at run time gets no identity grant: its bucket policy admits the deployment's roles by
 * their tags (`vams:stackname` with `vams:assetBucketsRead`, and `vams:assetBucketsWrite` to write). So every
 * role that reaches the configured asset buckets must carry the tags too, or it fails on a run-time bucket.
 * About a third of those roles get their bucket grant from a direct statement rather than the two grant
 * helpers, so this test is the net that catches a role a change forgets.
 *
 * Cells: the three shipped templates, and the commercial template with every pipeline, every add-on and an
 * imported external bucket on; each with app.assetBuckets.runtimeRegistration on, the shipped template and
 * the every-pipeline cell also with it off.
 *
 * A role "reaches the asset buckets" when an Allow statement of its identity policies names the bucket the
 * deployment creates or the external bucket. With the switch on:
 * - every such role carries `vams:stackname`; unless it is one of the pinned exempt roles, also the read tag;
 * - the write tag is on exactly the pinned writers: the roles that write asset locations (uploads, file
 *   operations, the large object copy and its stoppers, bucket sync, the output step). A pipeline role that
 *   writes only its run area in the default bucket reads asset files and gets the read tag;
 * - a role that reaches no asset bucket carries no access tag, apart from the pinned run-time bucket functions;
 * - the exempt roles (ECS execution roles, deploy-time roles, roles that use the default bucket's run area
 *   only) carry none.
 * With the switch off, no role carries an access tag.
 */

import { enableEdhAmiBuilds, enableEdhContainers } from "../addon/edh/support/edhSynth";
import {
    ACCOUNT,
    Resource,
    SynthResult,
    TemplateName,
    resolveReference,
    synthTemplate,
} from "../support/templateSynth";

jest.setTimeout(3_600_000);

const READ = "vams:assetBucketsRead";
const WRITE = "vams:assetBucketsWrite";
const STACK = "vams:stackname";
const EXTERNAL_BUCKET = "vams-ext-access-tag-assets";

/** Roles that write asset locations: the write tag is on these and on no other role (by logical id stem). */
const WRITERS: Array<[RegExp, string]> = [
    [/^createAssetServiceRole$/, "writes the folder marker of a new asset"],
    [/^assetServiceServiceRole$/, "deletes an asset's files"],
    [/^assetFilesServiceRole$/, "moves, copies and deletes files"],
    [/^uploadFileServiceRole$/, "completes uploads and signs upload parts"],
    [/^assetVersionsServiceRole$/, "reverts a version by copying and deleting files"],
    [/^sqsUploadFileLargeServiceRole$/, "completes large uploads"],
    [/^ingestAssetServiceRole$/, "ingests files into an asset location"],
    [/^largeObjectCopyServiceRole$/, "the large object copy engine"],
    [/^executionServiceServiceRole$/, "stops a large object copy (aborts its upload)"],
    [/^handleExecutionErrorServiceRole$/, "stops a large object copy (aborts its upload)"],
    [
        /^processWorkflowExecutionOutputServiceRole$/,
        "the output step copies results into the asset",
    ],
    [/^sqsBucketSync(created|deleted)\d+ServiceRole$/, "bucket sync writes the VAMS object tags"],
    [/^uploadSessionServiceServiceRole$/, "stages, completes and deletes staged upload objects"],
    [/^uploadSessionFinaliserServiceRole$/, "moves staged files into the assets"],
    [
        /^uploadSessionCleanupServiceRole$/,
        "deletes staged upload objects and aborts their multipart uploads",
    ],
];

/** Roles of the run-time bucket functions: they name no configured bucket and carry the tags by design. */
const RUNTIME_FUNCTIONS: Array<[RegExp, "read" | "readWrite"]> = [
    [/^bucketValidationServiceRole$/, "readWrite"],
    [/^sqsBucketSync(created|deleted)runtimeServiceRole$/, "readWrite"],
];
/** The rules reconcile reads a bucket's notification setting through the bucket policy's VamsRulesInspect
 * statement, which names its role by ARN; it reads no object, so it carries no access tag. */
const RULES_RECONCILE_ROLE = /^runtimeBucketRulesServiceRole$/;

/** Roles that reach a configured asset bucket and get no access tag on purpose. */
const EXEMPT: Array<[RegExp, string]> = [
    [/^PopulateS3AssetBucketsTableLambdaServiceRole$/, "deploy time, configured rows only"],
    [
        /^BucketNotificationsHandler[0-9a-f]{32}Role$/,
        "AWS CDK notification handler, configured buckets only",
    ],
    [/SystemGenAiAssetSummary.*ServiceRole$/, "the default bucket's run area only"],
    [/^MirisUploadPipelinepipelineEndServiceRole$/, "the default bucket's run area only"],
];

/** Logical id without CDK's 8-character hash: the stable name of a role across synths. */
const stem = (logicalId: string): string => logicalId.replace(/[0-9A-F]{8}$/, "");

const tagsOf = (role: Resource): Record<string, string> =>
    Object.fromEntries(((role.properties.Tags ?? []) as any[]).map((t) => [t.Key, t.Value]));

const keyOf = (r: Resource) => `${r.stack}|${r.logicalId}`;

/** Every Ref / Fn::GetAtt object inside a value. */
function referencesIn(value: unknown, out: unknown[] = []): unknown[] {
    if (Array.isArray(value)) {
        value.forEach((v) => referencesIn(v, out));
    } else if (value && typeof value === "object") {
        const v = value as Record<string, unknown>;
        if ("Ref" in v || "Fn::GetAtt" in v) {
            out.push(v);
        } else {
            Object.values(v).forEach((x) => referencesIn(x, out));
        }
    }
    return out;
}

/** Roles referenced under the given property names anywhere in the Batch and ECS definitions. */
function rolesUnder(s: SynthResult, names: string[]): Set<string> {
    const found = new Set<string>();
    const walk = (stack: string, value: unknown) => {
        if (Array.isArray(value)) return value.forEach((v) => walk(stack, v));
        if (!value || typeof value !== "object") return;
        for (const [key, inner] of Object.entries(value as Record<string, unknown>)) {
            if (names.includes(key)) {
                const role = resolveReference(s, stack, inner);
                if (role?.type === "AWS::IAM::Role") found.add(keyOf(role));
            } else {
                walk(stack, inner);
            }
        }
    };
    for (const r of [
        ...s.ofType("AWS::Batch::JobDefinition"),
        ...s.ofType("AWS::ECS::TaskDefinition"),
    ]) {
        walk(r.stack, r.properties);
    }
    return found;
}

interface RoleRow {
    role: Resource;
    stem: string;
    tags: Record<string, string>;
    reaches: boolean;
    executionRoleOnly: boolean;
}

/** Every role of the synth, with whether its identity policies name an asset bucket. */
function classify(s: SynthResult): { rows: RoleRow[]; assetBuckets: Resource[] } {
    const assetBuckets = s.where("AWS::S3::Bucket", (r) =>
        /^AssetBucket[0-9A-F]{8}$/.test(r.logicalId)
    );
    const bucketKeys = new Set(assetBuckets.map(keyOf));
    const externalArn = new RegExp(`:s3:::${EXTERNAL_BUCKET}(/|$)`);
    const namesAssetBucket = (stack: string, statement: any): boolean => {
        if (statement?.Effect !== "Allow") return false;
        const resource = statement.Resource ?? [];
        for (const ref of referencesIn(resource)) {
            const target = resolveReference(s, stack, ref);
            if (target && bucketKeys.has(keyOf(target))) return true;
        }
        return ([] as unknown[])
            .concat(resource)
            .some((r) => externalArn.test(SynthResult.flatten(r)));
    };
    const reaching = new Set<string>();
    for (const policy of [
        ...s.ofType("AWS::IAM::Policy"),
        ...s.ofType("AWS::IAM::ManagedPolicy"),
    ]) {
        const statements: any[] = policy.properties.PolicyDocument?.Statement ?? [];
        if (!statements.some((st) => namesAssetBucket(policy.stack, st))) continue;
        for (const ref of (policy.properties.Roles ?? []) as unknown[]) {
            const role = resolveReference(s, policy.stack, ref);
            if (role) reaching.add(keyOf(role));
        }
    }
    const roles = s.ofType("AWS::IAM::Role");
    for (const role of roles) {
        for (const p of (role.properties.Policies ?? []) as any[]) {
            if (
                (p.PolicyDocument?.Statement ?? []).some((st: any) =>
                    namesAssetBucket(role.stack, st)
                )
            ) {
                reaching.add(keyOf(role));
            }
        }
    }
    const executionRoles = rolesUnder(s, ["ExecutionRoleArn"]);
    const taskRoles = rolesUnder(s, ["JobRoleArn", "TaskRoleArn"]);
    const rows = roles.map((role) => ({
        role,
        stem: stem(role.logicalId),
        tags: tagsOf(role),
        reaches: reaching.has(keyOf(role)),
        executionRoleOnly: executionRoles.has(keyOf(role)) && !taskRoles.has(keyOf(role)),
    }));
    return { rows, assetBuckets };
}

const switchOn = (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
};

/** Every pipeline on (CodeBuild where offered, every model), every add-on on, an external bucket. */
function everyPipelineAndAddon(c: any): void {
    c.app.useGlobalVpc.enabled = true;
    c.app.useGlobalVpc.useForAllLambdas = false;
    const pipelines = c.app.pipelines;
    for (const block of Object.values<any>(pipelines)) {
        if (!block || typeof block !== "object" || Array.isArray(block)) continue;
        if ("enabled" in block) block.enabled = true;
        if ("useCodeBuild" in block) block.useCodeBuild = true;
        for (const [key, models] of Object.entries<any>(block)) {
            if (!key.startsWith("models") || !models || typeof models !== "object") continue;
            for (const model of Object.values<any>(models)) {
                if (model && typeof model === "object" && "enabled" in model) model.enabled = true;
            }
        }
    }
    const image = (repo: string) =>
        `${ACCOUNT}.dkr.ecr.${c.env.region}.amazonaws.com/placeholder/${repo}:1`;
    pipelines.useRapidPipeline.useEcs.enabled = true;
    pipelines.useRapidPipeline.useEcs.ecrContainerImageURI = image("rapid-ecs");
    pipelines.useRapidPipeline.useEks.enabled = true;
    pipelines.useRapidPipeline.useEks.ecrContainerImageURI = image("rapid-eks");
    pipelines.useModelOps.ecrContainerImageURI = image("modelops");
    pipelines.useIsaacLabTraining.acceptNvidiaEula = true;
    // The sub-flags that build a role of their own.
    pipelines.useConversion3dBasic.batchTier.enabled = true;
    pipelines.useSystemGenAiMetadata.useFargateRenderer = true;
    const tokenSecret = `arn:${c.env.partition}:secretsmanager:${c.env.region}:${ACCOUNT}:secret:placeholder-hf-AbCdEf`; // pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
    for (const name of ["useNvidiaCosmos", "useNvidiaCosmos3", "useNvidiaGr00t", "useImageTo3d"]) {
        pipelines[name].huggingFaceToken = "";
        pipelines[name].huggingFaceTokenSecretArn = tokenSecret;
    }
    enableEdhAmiBuilds(c);
    enableEdhContainers(c);
    const physna = c.app.addons.usePhysnaSync;
    physna.enabled = true;
    physna.tenantId = "11111111-2222-3333-4444-555555555555";
    physna.credentialsSecretArn = `arn:${c.env.partition}:secretsmanager:${c.env.region}:${ACCOUNT}:secret:physna-AbCdEf`; // pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
    const garnet = c.app.addons.useGarnetFramework;
    garnet.enabled = true;
    garnet.garnetApiEndpoint = "https://garnet.example.com";
    garnet.garnetApiToken = "placeholder";
    garnet.garnetIngestionQueueSqsUrl = `https://sqs.${c.env.region}.amazonaws.com/${ACCOUNT}/garnet-ingest`;
    c.app.webUi.allowUnsafeEvalFeatures = true;
    const miris = c.app.addons.useMirisStreaming;
    miris.enabled = true;
    miris.apiKeySecretArn = `arn:${c.env.partition}:secretsmanager:${c.env.region}:${ACCOUNT}:secret:placeholder-miris-AbCdEf`; // pragma: allowlist secret - test fixture, a placeholder or field name, not a credential
    miris.upload.enabled = true;
    c.app.assetBuckets.externalAssetBuckets = [
        {
            bucketArn: `arn:${c.env.partition}:s3:::${EXTERNAL_BUCKET}`,
            baseAssetsPrefix: "vams/",
            defaultSyncDatabaseId: "external-db",
        },
    ];
}

interface Cell {
    name: string;
    template: TemplateName;
    on: boolean;
    everything: boolean;
    /** The CAD STEP agent on its Fargate runtime (an ECS task role) instead of Amazon Bedrock AgentCore. */
    cadOnFargate?: boolean;
}
const CELLS: Cell[] = [
    { name: "commercial", template: "commercial", on: true, everything: false },
    { name: "govcloud", template: "govcloud", on: true, everything: false },
    { name: "eusovereign", template: "eusovereign", on: true, everything: false },
    { name: "every-pipeline-and-addon", template: "commercial", on: true, everything: true },
    {
        name: "every-pipeline-cad-on-fargate",
        template: "commercial",
        on: true,
        everything: true,
        cadOnFargate: true,
    },
    { name: "commercial-off", template: "commercial", on: false, everything: false },
    { name: "every-pipeline-and-addon-off", template: "commercial", on: false, everything: true },
];

const synthCell = (cell: Cell): SynthResult =>
    !cell.on && !cell.everything
        ? synthTemplate(cell.template)
        : synthTemplate(cell.template, {
              mutate: (c: any) => {
                  if (cell.everything) everyPipelineAndAddon(c);
                  if (cell.cadOnFargate) c.app.pipelines.useGenAiCadStepAgent.runtime = "fargate";
                  if (cell.on) switchOn(c);
              },
              mutateKey: `runtimeBucketAccessTags-${cell.name}`,
          });

const matches = (patterns: Array<[RegExp, unknown]>, s: string) =>
    patterns.some(([re]) => re.test(s));
const label = (r: RoleRow) =>
    `${r.role.stack.replace(/^.*?(\w+Builder\w*|\w+NestedStack\w*|\w+Pipeline\w*)$/, "$1")}/${
        r.stem
    }`;
const isExempt = (r: RoleRow) => r.executionRoleOnly || matches(EXEMPT, r.stem);

describe.each(CELLS.filter((c) => c.on))("switch on: $name", (cell) => {
    let rows: RoleRow[];
    beforeAll(() => {
        const { rows: all, assetBuckets } = classify(synthCell(cell));
        // [control] the deployment creates its asset bucket and many roles reach it.
        expect(assetBuckets).toHaveLength(1);
        rows = all;
        expect(rows.filter((r) => r.reaches).length).toBeGreaterThan(25);
    });

    test("every role that reaches an asset bucket carries vams:stackname", () => {
        expect(rows.filter((r) => r.reaches && !r.tags[STACK]).map(label)).toEqual([]);
    });

    test("every role that reaches an asset bucket carries the read tag, apart from the exempt roles", () => {
        expect(
            rows.filter((r) => r.reaches && !isExempt(r) && r.tags[READ] !== "true").map(label)
        ).toEqual([]);
    });

    test("the write tag is on the pinned writers and on no other role", () => {
        const writeTagged = rows.filter((r) => r.tags[WRITE] !== undefined);
        const unexpected = writeTagged.filter(
            (r) =>
                !matches(WRITERS, r.stem) &&
                !RUNTIME_FUNCTIONS.some(([re, access]) => re.test(r.stem) && access === "readWrite")
        );
        expect(unexpected.map(label)).toEqual([]);
        const missing = rows.filter(
            (r) => r.reaches && matches(WRITERS, r.stem) && r.tags[WRITE] !== "true"
        );
        expect(missing.map(label)).toEqual([]);
        // A writer carries the read tag too: the bucket policy reads and writes by separate statements.
        expect(writeTagged.filter((r) => r.tags[READ] !== "true").map(label)).toEqual([]);
    });

    test("no other role carries an access tag: not the exempt roles, not a role that reaches no asset bucket", () => {
        const tagged = rows.filter(
            (r) => r.tags[READ] !== undefined || r.tags[WRITE] !== undefined
        );
        expect(tagged.filter((r) => r.reaches && isExempt(r)).map(label)).toEqual([]);
        expect(
            tagged.filter((r) => !r.reaches && !matches(RUNTIME_FUNCTIONS, r.stem)).map(label)
        ).toEqual([]);
    });

    test("the run-time bucket functions carry their pinned access", () => {
        for (const [re, access] of RUNTIME_FUNCTIONS) {
            const found = rows.filter((r) => re.test(r.stem));
            expect([re.source, found.length > 0]).toEqual([re.source, true]);
            for (const r of found) {
                expect([label(r), r.tags[READ], r.tags[WRITE]]).toEqual([
                    label(r),
                    "true",
                    access === "readWrite" ? "true" : undefined,
                ]);
            }
        }
    });

    test("the rules reconcile carries no access tag", () => {
        const found = rows.filter((r) => RULES_RECONCILE_ROLE.test(r.stem));
        expect(found).toHaveLength(1);
        expect([found[0].tags[READ], found[0].tags[WRITE], found[0].reaches]).toEqual([
            undefined,
            undefined,
            false,
        ]);
    });

    if (cell.everything) {
        test("[control] every pinned writer and exempt pattern is in the synth", () => {
            for (const [re] of [...WRITERS, ...EXEMPT]) {
                expect([re.source, rows.some((r) => r.reaches && re.test(r.stem))]).toEqual([
                    re.source,
                    true,
                ]);
            }
            // The external bucket is reached by the helper-granted roles too.
            expect(rows.filter((r) => r.executionRoleOnly && r.reaches).length).toBeGreaterThan(5);
        });
    }
});

describe.each(CELLS.filter((c) => !c.on))("switch off: $name", (cell) => {
    test("no role carries an access tag", () => {
        const { rows } = classify(synthCell(cell));
        // [control] the roles that would be tagged are in the synth and carry the stack tag.
        expect(rows.filter((r) => r.reaches && r.tags[STACK]).length).toBeGreaterThan(40);
        expect(
            rows.filter((r) => r.tags[READ] !== undefined || r.tags[WRITE] !== undefined).map(label)
        ).toEqual([]);
    });
});
