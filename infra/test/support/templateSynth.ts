/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Synthesizes the whole VAMS app from a shipped config template and exposes every emitted
 * CloudFormation template for assertion — the "T1" validation tier.
 *
 * Why this exists. VAMS deploys to commercial AWS, GovCloud and the EU Sovereign Cloud, and a partition
 * defect is invisible in commercial synth, invisible in unit tests, and typically surfaces as a
 * `CREATE_FAILED` partway through creating the core stack. No GovCloud or EU Sovereign environment is
 * available, so a synth assertion against those templates is the only validation those partitions get.
 * Before this harness, nothing synthesized a stack from `config.template.govcloud.json` or
 * `config.template.eusovereign.json`: the three tests that import them all check `getConfig()`
 * validation or ConfigBuilder parity instead.
 *
 * Three things had to be solved to make full-app synth work in Jest, each of which will bite anyone
 * writing a similar harness:
 *
 * 1. **Docker.** `lambdaLayersBuilder-nestedStack.ts:36` calls `cdk.DockerImage.fromBuild()` as an
 *    *eager argument* to `bundling.image`, so it runs before CDK consults its bundling-skip logic —
 *    which means `aws:cdk:bundling-stacks: []` alone does NOT avoid the docker build. Both are needed:
 *    the context to skip `docker run`, and a stub on the static to skip `docker build`. (`infra.test.ts`
 *    does neither, which is why it fails whenever Docker Desktop is not running.)
 * 2. **Nested stacks.** VAMS puts nearly everything in nested stacks, so `Template.fromStack(root)`
 *    sees ~17 resources out of ~600. Assertions have to run over the synthesized assembly, not one
 *    stack.
 * 3. **Construct id must equal `stackName`.** `core-stack.ts` builds CDK Nag suppression paths from
 *    `props.stackName`, but `NagSuppressions` resolves them by *construct* path. `bin/infra.ts` always
 *    passes the same string for both; pass different ones and synth dies with "path did not match any
 *    resource".
 *
 * ## Paired assertions
 *
 * A negative assertion on a restricted partition ("no Cognito interface endpoint is emitted") cannot
 * distinguish correct behaviour from a template that emitted nothing at all. Every negative needs a
 * positive control on the commercial side, or a non-zero count of the same resource type. `expectAbsent`
 * takes that control as a required argument rather than an optional one, so it cannot be forgotten.
 */

import * as cdk from "aws-cdk-lib";
import * as cxapi from "aws-cdk-lib/cx-api";
import { AwsSolutionsChecks } from "cdk-nag";
import * as fs from "fs";
import * as path from "path";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import * as Infra from "../../lib/core-stack";
import { buildCrossRegionBucketNotificationStacks } from "../../lib/crossRegionBucketNotifications-stack";
import { buildApiOriginVerifyStack } from "../../lib/apiOriginVerify-stack";
import { s3AssetBucketRecords } from "../../lib/helper/s3AssetBuckets";
import { applyVamsStackRoleCustomization } from "../../lib/helper/iamRoleCustomization";
import {
    IAM_ROLE_BUNDLE_FILE,
    IamRoleBundle,
    captureIamRoleBundle,
    writeIamRoleBundle,
} from "../../lib/helper/iamRoleBundle";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import cdkJson from "../../cdk.json";
import { newTestApp } from "./testApp";
import { vectorIndexNameFor } from "./vectorIndexName";
import { canonicalJson, sharedSynth, synthCacheKey } from "./synthCache";
import { SplatToolboxConstruct } from "../../lib/nestedStacks/pipelines/3dRecon/splatToolbox/constructs/splatToolbox-construct";

export type TemplateName = "commercial" | "govcloud" | "eusovereign";

/** Region and partition each template is meant to deploy into. */
const TARGET: Record<TemplateName, { region: string; partition: string }> = {
    commercial: { region: "us-east-1", partition: "aws" },
    govcloud: { region: "us-gov-west-1", partition: "aws-us-gov" },
    eusovereign: { region: "eusc-de-east-1", partition: "aws-eusc" },
};

const RAW: Record<TemplateName, unknown> = {
    commercial: commercialTemplate,
    govcloud: govcloudTemplate,
    eusovereign: eusovereignTemplate,
};

/** The account every synthesized template is bound to; the region is each template's own. */
export const ACCOUNT = "123456789012";

export interface Resource {
    logicalId: string;
    stack: string;
    type: string;
    properties: Record<string, any>;
    raw: Record<string, any>;
}

/** A synth-time annotation, as the AWS CDK CLI prints it while synthesizing or deploying. */
export interface SynthWarning {
    /** Construct path the annotation was attached to, e.g. `/stack/AuthBuilder/.../Construct`. */
    path: string;
    message: string;
}

/** `iam-policy-report.json` as AWS CDK writes it with `iam.Role.customizeRoles` (one entry per role). */
export interface IamPolicyReport {
    roles: Array<{
        /** Construct path of the role: the key `precreatedRoles` maps to a role name. */
        roleConstructPath: string;
        roleName: string;
        /** true for a role with no pre-created name mapped; absent for a role referenced by name. */
        missing?: boolean;
        [field: string]: unknown;
    }>;
}

/** Every resource in every emitted template, with helpers for querying across all of them. */
export class SynthResult {
    constructor(
        readonly name: TemplateName,
        readonly partition: string,
        readonly region: string,
        readonly templates: Record<string, any>,
        readonly resources: Resource[],
        readonly warnings: SynthWarning[] = [],
        /** Error-level annotations; CDK Nag findings arrive here when the synth ran with `nag`. */
        readonly errors: SynthWarning[] = [],
        /** Info-level annotations; CDK Nag logs each suppressed finding here under `nag`. */
        readonly infos: SynthWarning[] = [],
        /**
         * `iam-policy-report.json` of the assembly, written only with VAMS stack role customization
         * (`app.iamRoleConfig.useCustomVamsStackRoles`); undefined otherwise.
         */
        readonly policyReport?: IamPolicyReport,
        /**
         * `vams-iam-role-bundle.json` as written (the exact bytes), present only with VAMS stack role
         * customization; undefined otherwise.
         */
        readonly iamRoleBundleText?: string,
        /**
         * `manifest.json` and `tree.json` of the assembly as written, keyed by file name, present only with
         * VAMS stack role customization: with the templates and the two files above, what `vams-iam-roles`
         * reads from a `cdk.out` directory (see `writeIamRolesToolInput`).
         */
        readonly assemblyMetadataText?: Record<string, string>
    ) {}

    /** The parsed IAM role bundle, or undefined when none was written. */
    get iamRoleBundle(): IamRoleBundle | undefined {
        return this.iamRoleBundleText === undefined
            ? undefined
            : JSON.parse(this.iamRoleBundleText);
    }

    ofType(type: string): Resource[] {
        return this.resources.filter((r) => r.type === type);
    }

    countOfType(type: string): number {
        return this.ofType(type).length;
    }

    /** Distinct resource types present, for diagnosing an unexpectedly empty query. */
    types(): string[] {
        return Array.from(new Set(this.resources.map((r) => r.type))).sort();
    }

    where(type: string, predicate: (r: Resource) => boolean): Resource[] {
        return this.ofType(type).filter(predicate);
    }

    /** Full-text search across every template, for properties buried in Fn::Join or Fn::Sub. */
    grep(needle: string | RegExp): { stack: string; logicalId: string; type: string }[] {
        const re = typeof needle === "string" ? new RegExp(escapeRegExp(needle)) : needle;
        return this.resources
            .filter((r) => re.test(JSON.stringify(r.raw)))
            .map((r) => ({ stack: r.stack, logicalId: r.logicalId, type: r.type }));
    }

    /**
     * A directive/property value assembled through Fn::Join, flattened to a string.
     *
     * A raw substring search on the template finds the literal prefix and then a token boundary, so an
     * assertion written that way passes while checking nothing — this is how a CSP `script-src` check
     * silently succeeded against a policy whose hashes were in separate Fn::Join parts.
     */
    static flatten(value: any): string {
        if (typeof value === "string") return value;
        if (value === null || value === undefined) return "";
        if (Array.isArray(value)) return value.map((v) => SynthResult.flatten(v)).join("");
        if (typeof value === "object") {
            if (value["Fn::Join"]) {
                const [sep, parts] = value["Fn::Join"];
                return (parts as any[]).map((p) => SynthResult.flatten(p)).join(sep);
            }
            if (value.Ref) return `\${${value.Ref}}`;
            if (value["Fn::GetAtt"]) return `\${${(value["Fn::GetAtt"] as any[]).join(".")}}`;
            if (value["Fn::Sub"]) return SynthResult.flatten(value["Fn::Sub"]);
            return Object.values(value)
                .map((v) => SynthResult.flatten(v))
                .join("");
        }
        return String(value);
    }
}

function escapeRegExp(s: string): string {
    return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * A deployable Config from a shipped template, with the placeholders getConfig() would fill: the
 * config `synthTemplate` synthesizes, for a test that builds part of the app from it. The ALB's
 * domain host and certificate ARN are replaced only when the shipped template enables the ALB, so
 * a mutate that enables it on the commercial template keeps that template's placeholder values.
 * Exported also so the fill can be asserted without a synth.
 */
export function buildTemplateConfig(name: TemplateName, mutate?: (c: any) => void): Config.Config {
    const t = TARGET[name];
    const config = JSON.parse(JSON.stringify(RAW[name])) as Config.Config;
    const stackName = `vams-t1-${name}`;

    config.env.account = ACCOUNT;
    config.env.region = t.region;
    config.env.partition = t.partition;
    config.env.coreStackName = stackName;
    config.app.baseStackName = `t1-${name}`;
    config.app.adminUserId = "t1-admin";
    config.app.adminEmailAddress = "t1-admin@example.com";

    // Placeholders the templates ship with UNDEFINED that the ALB branch requires. Only filled when
    // that branch is actually enabled, so the commercial template is left as shipped.
    if ((config.app as any).useAlb?.enabled) {
        (config.app as any).useAlb.domainHost = "vams-t1.example.com";
        (
            config.app as any
        ).useAlb.certificateArn = `arn:${t.partition}:acm:${t.region}:${ACCOUNT}:certificate/11111111-2222-3333-4444-555555555555`;
        // A hosted zone would add a Route 53 record whose alias target differs per branch; not needed
        // for template assertions and it drags in a context lookup.
        (config.app as any).useAlb.optionalHostedZoneId = "";
    }

    // Internal Config fields that getConfig() normally derives. CDK Nag is left OFF: it is an aspect
    // that reports findings, and its suppression bookkeeping is not what this tier asserts.
    const internal = config as any;
    internal.enableCdkNag = false;
    internal.dockerDefaultPlatform = "linux/amd64";
    internal.openSearchAssetIndexName = "assets";
    internal.openSearchFileIndexName = "files";
    internal.resourceNamesSSMParamPrefix = `/${stackName}/resourceNames`;
    internal.openSearchDomainEndpointSSMParam = `/${stackName}/aos/endPoint`;
    internal.openSearchAssetIndexNameSSMParam = `/${stackName}/aos/assetIndexName`;
    internal.openSearchFileIndexNameSSMParam = `/${stackName}/aos/fileIndexName`;
    internal.locationServiceApiKeyArnSSMParam = `/${stackName}/location/apiKeyArn`;
    internal.webUrlDeploymentSSMParam = `/${stackName}/web/deployedUrl`;

    mutate?.(internal);
    // Derived after the mutator so an arm that enables or re-points vector search names the index
    // from the block it synthesizes with. getConfig() derives this field the same way and never
    // reads it from config.json, so the block is the only input here too.
    internal.vectorIndexName = vectorIndexNameFor(
        internal.app?.pipelines?.useSystemGenAiMetadata?.bedrockModels
    );
    assertNoUntrackedDockerAsset(config);
    return config;
}

/**
 * Pipelines whose container image is built from a Dockerfile that is NOT in the repository, mapped to
 * the config flag that routes around the local build.
 *
 * `backendPipelines/3dRecon/splatToolbox/container/.gitignore` ignores `Dockerfile` under the heading
 * "Pipeline Source Download Ignore": the file arrives from an upstream sync and is absent from a fresh
 * checkout. The point cloud labeling pipeline syncs its `Dockerfile.gpu` the same way. Splat and point
 * cloud labeling are the pipelines whose Dockerfile is untracked.
 *
 * That makes the failure CI-only, which is the worst shape it could have. `AssetImage.fromAsset` resolves
 * the path when the construct is built — before any bundling-skip logic runs, so stubbing Docker does not
 * help — and locally a previous sync has left the file behind, so the synth succeeds. The same test then
 * fails on a runner with `CannotFindFile`, pointing at `addContainer` rather than at the config that
 * asked for a local build.
 */
const UNTRACKED_DOCKER_ASSET_PIPELINES: Array<{
    flag: string;
    codeBuildFlag: string;
    dockerfile: string;
}> = [
    {
        flag: "useSplatToolbox",
        codeBuildFlag: "useCodeBuild",
        dockerfile: "backendPipelines/3dRecon/splatToolbox/container/Dockerfile",
    },
    {
        flag: "usePointCloudLabeling",
        codeBuildFlag: "useCodeBuild",
        dockerfile: "backendPipelines/analysis/pointCloudLabeling/container/Dockerfile.gpu",
    },
];

/**
 * Fail here, locally, rather than with `CannotFindFile` on a CI runner only.
 *
 * The check is on the CONFIG, not on whether the file happens to be present: a test that passes because
 * the developer synthesized this pipeline last week is exactly the trap being closed.
 */
function assertNoUntrackedDockerAsset(config: Config.Config): void {
    const pipelines = (config.app as any)?.pipelines ?? {};
    for (const { flag, codeBuildFlag, dockerfile } of UNTRACKED_DOCKER_ASSET_PIPELINES) {
        const entry = pipelines[flag];
        if (!entry?.enabled || entry[codeBuildFlag]) {
            continue;
        }
        throw new Error(
            `synthTemplate(): this config enables app.pipelines.${flag} with ${codeBuildFlag} false, ` +
                `which builds its image from ${dockerfile}. That file is gitignored and absent from a ` +
                `fresh checkout, so the synth succeeds locally and fails on CI with CannotFindFile. ` +
                `Set app.pipelines.${flag}.${codeBuildFlag} = true in the mutate — the image then ` +
                `resolves from the CodeBuild ECR repository and no local Dockerfile is read. Nothing ` +
                `about subnet, endpoint or Batch assertions changes: those key on ` +
                `${flag}.enabled alone.`
        );
    }
}

let dockerStubbed = false;

/**
 * Stub the eager `DockerImage.fromBuild` so no Docker daemon is required.
 *
 * Spying on the static is deliberate: `jest.mock("aws-cdk-lib")` also works but replaces the module
 * object, which breaks `instanceof` checks inside CDK itself.
 */
export function stubDockerBundling(): void {
    if (dockerStubbed) return;
    jest.spyOn(cdk.DockerImage, "fromBuild").mockImplementation(() =>
        cdk.DockerImage.fromRegistry("vams-t1-stub-bundling-image:latest")
    );
    dockerStubbed = true;
}

/**
 * Mark the Splat Toolbox container sources as already synced, so no synth clones over the network.
 *
 * `SplatToolboxConstruct`'s constructor syncs pinned upstream container sources into a SHARED temporary
 * directory and throws if the sync fails. Two things make that hostile to a test run: it needs the
 * network, and the directory is shared, so Jest workers building the construct concurrently collide —
 * observed as `EBUSY: resource busy or locked` while unlinking a git pack file, which surfaces as the
 * splat pipeline's resources being absent from the synth rather than as anything resembling a lock error.
 *
 * One suite already stubbed this for itself. It belongs here instead: every T1 synth of the commercial
 * template builds this construct, so a new suite that synthesizes with the pipeline enabled would
 * otherwise reintroduce the race by simply not knowing to opt out.
 */
function stubSplatToolboxSourceSync(): void {
    // Assigned through the class rather than mocked: the guard the constructor consults is this static,
    // and setting it is exactly what a completed sync would have done.
    (SplatToolboxConstruct as unknown as { syncedCommit?: string }).syncedCommit =
        SplatToolboxConstruct.GITHUB_REPO_COMMIT_HASH;
}

/**
 * Clear module-level state that survives between synths in one Jest module.
 *
 * `s3AssetBucketRecords` in `lib/helper/s3AssetBuckets.ts` is an exported mutable array with no reset,
 * so a second synth in the same process sees the first synth's buckets and dies with "There is already
 * a Construct with name 'bucketSyncCreated--<first stack name>--...'". The give-away is that the
 * duplicate name carries the PREVIOUS template's stack name.
 *
 * `RouteRegistry` and `ResourceNameRegistry` are classes instantiated per stack, so they do not leak.
 * Anything module-level added later must be reset here too, or the second template silently inherits
 * the first one's state.
 */
function resetGlobalRegistries(): void {
    s3AssetBucketRecords.length = 0;
}

const cache = new Map<string, SynthResult>();

/**
 * Synthesize one shipped config template and return every emitted resource.
 *
 * Two caches sit in front of the synth.
 *
 * - In memory, per test file, keyed by (template, mutation key, Nag flag, WAF ARNs). Pass `mutateKey`
 *   when using `mutate`, or the cache will return a result built with different settings — a silent
 *   way to assert against the wrong template.
 * - On disk, per `jest` run, shared by every worker (`synthCache.ts`), keyed by a hash of the template
 *   name, the Nag flag, the WAF ARNs and the FULL configuration after `mutate` has run. Two files asking
 *   for the same configuration share one synth whatever their `mutateKey`; a file whose `mutate`
 *   changes anything gets its own.
 *
 * The disk key covers the configuration only. A synth also reads the source tree (fixed for the run)
 * and process-local state. A file that mocks any `fs` function never shares (`fsIsMocked()`, detected
 * here). A file that `jest.mock`s or `spyOn`s anything ELSE the synth consults, or that needs a
 * genuinely fresh synth in this process, MUST pass `sharedCache: false`. A configuration that is not
 * plain JSON data (a function, a class instance) is never shared. Run the suite with
 * `VAMS_SYNTH_CACHE=verify` after adding such state to prove every hit equals a fresh synth.
 *
 * `nag` applies the AwsSolutions rule pack to the app before synthesis, the way `bin/infra.ts` does
 * when `enableCdkNag` is on; the findings land in `SynthResult.errors` rather than failing the synth.
 *
 * `wafArns` hands the core stack a regional and a CloudFront web ACL ARN, the way `bin/infra.ts` does
 * when the WAF stacks exist. Without it both are empty, as in a deployment with no WAF stacks.
 */
export function synthTemplate(
    name: TemplateName,
    opts: {
        mutate?: (c: any) => void;
        mutateKey?: string;
        nag?: boolean;
        wafArns?: { regional: string; cloudfront: string };
        /** false: never read or write the per-run disk cache for this call. */
        sharedCache?: boolean;
        /**
         * Top-level CDK context entries laid over the cdk.json context, for settings that live in
         * cdk.json rather than config.json (e.g. `environments`). Each entry replaces the cdk.json
         * entry of the same key whole. Plain JSON data only; it is part of both cache keys.
         */
        context?: Record<string, unknown>;
    } = {}
): SynthResult {
    const key = `${name}::${opts.mutateKey ?? (opts.mutate ? "UNKEYED" : "")}${
        opts.nag ? "::nag" : ""
    }${opts.wafArns ? `::waf:${opts.wafArns.regional}:${opts.wafArns.cloudfront}` : ""}`;
    if (opts.mutate && !opts.mutateKey) {
        throw new Error(
            "synthTemplate(): pass mutateKey alongside mutate, or two different mutations share a " +
                "cache entry and one of them silently asserts against the other's template."
        );
    }
    const memoryKey = opts.context ? `${key}::ctx:${canonicalJson(opts.context)}` : key;
    const hit = cache.get(memoryKey);
    if (hit) return hit;

    // Built once here so the disk key is the configuration the synth will actually use.
    let config: Config.Config | undefined = buildTemplateConfig(name, opts.mutate);
    const canonical =
        opts.sharedCache === false || fsIsMocked()
            ? undefined
            : canonicalJson({
                  name,
                  wafArns: opts.wafArns ?? null,
                  config,
                  context: opts.context,
                  ...(opts.nag ? { nag: true } : {}),
              });

    // The first synth uses the configuration the key was computed from; a verify-mode re-synth builds
    // its own, so a synth that writes into its config cannot leak into the comparison.
    const produce = (): SynthResult => {
        const c = config ?? buildTemplateConfig(name, opts.mutate);
        config = undefined;
        return synthFresh(name, c, opts.wafArns, opts.context, opts.nag);
    };

    let result: SynthResult;
    if (canonical === undefined) {
        result = produce();
    } else {
        const keptConfig = config;
        result = sharedSynth(
            synthCacheKey(canonical),
            produce,
            (r) =>
                JSON.stringify({
                    templates: r.templates,
                    warnings: r.warnings,
                    errors: r.errors,
                    infos: r.infos,
                    policyReport: r.policyReport ?? null,
                    iamRoleBundleText: r.iamRoleBundleText ?? null,
                    assemblyMetadataText: r.assemblyMetadataText ?? null,
                }),
            (text) => {
                const payload = JSON.parse(text);
                const t = TARGET[name];
                return new SynthResult(
                    name,
                    t.partition,
                    t.region,
                    payload.templates,
                    templateResources(payload.templates),
                    payload.warnings,
                    payload.errors,
                    payload.infos,
                    payload.policyReport ?? undefined,
                    payload.iamRoleBundleText ?? undefined,
                    payload.assemblyMetadataText ?? undefined
                );
            },
            comparableSynth
        );
        // The same process-wide state a real synth leaves behind, for a test that reads it next.
        stubDockerBundling();
        Service.SetConfig(keptConfig);
    }
    cache.set(memoryKey, result);
    return result;
}

/**
 * A serialized synth with the values no two synths share replaced by placeholders and every object's
 * keys sorted: what `VAMS_SYNTH_CACHE=verify` compares.
 *
 * Measured by diffing two synths of one configuration in two processes, and a third after another
 * template had been synthesized first in the same process. Every differing leaf was one of:
 *
 * - an ISO-8601 timestamp (the `dateCreated`/`createdOn` of the seeded auth rows, the
 *   `PopulateS3AssetBucketsTable` `timestamp`) or an epoch-millisecond one (`AOSSDeploySSMIndexSchema`);
 * - a nested stack's `TemplateURL` asset hash, which is the hash of a nested template carrying one;
 * - the ORDER of a nested stack's cross-stack reference `Parameters`, which follows the synth history
 *   of the process. Resource order did not move.
 *
 * None of these can be asserted on without a test being flaky already.
 */
export function comparableSynth(text: string): string {
    const normalized = text
        .replace(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z/g, "<iso-timestamp>")
        .replace(/\b1\d{12}\b/g, "<epoch-ms>")
        .replace(/[0-9a-f]{64}\.json/g, "<nested-template-hash>.json");
    return canonicalJson(JSON.parse(normalized)) ?? normalized;
}

/**
 * True when this test file has replaced any `fs` function with a Jest mock.
 *
 * The synth reads repository files through `fs` (`config/csp/cspAdditionalConfig.json`, policy JSON,
 * Lambda sources for asset hashes), and a file that mocks `fs` usually does so to serve a substitute
 * for one of them: `albCspSizeGuard.test.ts` serves an oversized CSP file to the SAME configuration.
 * The disk key cannot see that, so such a file never shares — it synthesizes for itself, as before.
 */
export function fsIsMocked(): boolean {
    if (typeof jest === "undefined") return false;
    return Object.values(fs).some((v) => typeof v === "function" && jest.isMockFunction(v));
}

/** Every resource of every template, in template order then logical-id order. */
function templateResources(templates: Record<string, any>): Resource[] {
    const resources: Resource[] = [];
    for (const [stackKey, tpl] of Object.entries<any>(templates)) {
        for (const [logicalId, raw] of Object.entries<any>(tpl.Resources ?? {})) {
            resources.push({
                logicalId,
                stack: stackKey,
                type: raw.Type,
                properties: raw.Properties ?? {},
                raw,
            });
        }
    }
    return resources;
}

/** One real synth of `config`, with no caching. */
function synthFresh(
    name: TemplateName,
    config: Config.Config,
    wafArns: { regional: string; cloudfront: string } | undefined,
    context?: Record<string, unknown>,
    nag?: boolean
): SynthResult {
    stubDockerBundling();
    stubSplatToolboxSourceSync();
    resetGlobalRegistries();
    const t = TARGET[name];
    const stackName = config.env.coreStackName;

    const app = newTestApp({
        context: {
            // The WHOLE cdk.json context, not a hand-picked subset. `cdk synth` applies every entry,
            // and several change the emitted template in ways a T1 assertion can trip over:
            //   @aws-cdk/aws-iam:minimizePolicies                     merges IAM statements
            //   @aws-cdk/aws-cloudfront:defaultSecurityPolicyTLSv1.2_2021  changes the CF TLS default
            //   @aws-cdk/core:stackRelativeExports                    changes export naming
            //   @aws-cdk/core:defaultCrossStackReferences             changes cross-stack refs
            // Picking out only `environments` (as this harness first did) left nine feature flags
            // unset, so the assembly under test differed from the one a real deploy produces — a test
            // could pass here and the behaviour still be wrong in the deployment, which is the one
            // failure mode a synth-assertion tier must not have.
            ...((cdkJson as any).context ?? {}),
            ...(context ?? {}),
            // Skips `docker run` for asset bundling. Necessary but NOT sufficient — see the header.
            // Set AFTER the spread so it cannot be overridden by a cdk.json entry.
            [cxapi.BUNDLING_STACKS]: [],
        },
    });

    Service.SetConfig(config);

    // Same wiring as bin/infra.ts: VAMS stack role customization (`iam.Role.customizeRoles` on the
    // app) before any stack is built. A no-op unless the config sets
    // `app.iamRoleConfig.useCustomVamsStackRoles`.
    applyVamsStackRoleCustomization(app, config);

    // Same wiring as bin/infra.ts: one notification stack per cross-Region bucket Region, created
    // before the core stack and feeding it the topic ARNs. Emits nothing for the shipped templates.
    const crossRegionBuckets = buildCrossRegionBucketNotificationStacks(app, config);

    // Same wiring as bin/infra.ts: the API origin verification secret stack, for a CloudFront
    // deployment only (the commercial template).
    const apiOriginVerifyStack = buildApiOriginVerifyStack(app, config);

    // Construct id MUST equal stackName — see the header note on Nag suppression paths.
    const stack = new Infra.CoreVAMSStack(app, stackName, {
        env: { account: config.env.account, region: t.region },
        stackName,
        ssmWafArnRegional: wafArns?.regional ?? "",
        ssmWafArnCloudfront: wafArns?.cloudfront ?? "",
        apiOriginVerifySecret: apiOriginVerifyStack?.secretRef,
        crossRegionBucketTopics: crossRegionBuckets.topics,
        config,
        description: `T1 synth assertion stack (${name})`,
    } as any);
    for (const crossRegionStack of crossRegionBuckets.stacks) {
        stack.addStackDependency(crossRegionStack);
    }
    if (apiOriginVerifyStack) {
        stack.addStackDependency(apiOriginVerifyStack);
    }

    if (nag) {
        cdk.Aspects.of(app).add(
            new AwsSolutionsChecks({ verbose: true, logIgnores: true, reports: false })
        );
    }

    const bundle = captureIamRoleBundle(app, config);
    const asm = app.synth();
    writeIamRoleBundle(asm, bundle, app);
    const templates: Record<string, any> = {};
    for (const file of fs.readdirSync(asm.directory)) {
        if (!file.endsWith(".template.json")) continue;
        const stackKey = file.replace(/\.template\.json$/, "");
        templates[stackKey] = JSON.parse(fs.readFileSync(path.join(asm.directory, file), "utf8"));
    }
    const resources = templateResources(templates);
    const policyReportFile = path.join(asm.directory, "iam-policy-report.json");
    const policyReport = fs.existsSync(policyReportFile)
        ? JSON.parse(fs.readFileSync(policyReportFile, "utf8"))
        : undefined;
    const bundleFile = path.join(asm.directory, IAM_ROLE_BUNDLE_FILE);
    const iamRoleBundleText = fs.existsSync(bundleFile)
        ? fs.readFileSync(bundleFile, "utf8")
        : undefined;
    const assemblyMetadataText = policyReport
        ? Object.fromEntries(
              ["manifest.json", "tree.json"].map((file) => [
                  file,
                  fs.readFileSync(path.join(asm.directory, file), "utf8"),
              ])
          )
        : undefined;

    if (resources.length === 0) {
        // A zero-resource result would satisfy every negative assertion in the suite.
        throw new Error(
            `synthTemplate(${name}) produced no resources across ${
                Object.keys(templates).length
            } ` + `template(s). Assertions built on this would pass vacuously.`
        );
    }

    // Annotations added by `Annotations.of(scope).addWarning*`. A construct inside a NESTED stack
    // reports on the enclosing top-level artifact, because a nested stack is not an artifact of its
    // own — so collecting from `asm.stacks` covers the whole app. These are what `cdk synth` and
    // `cdk deploy` print as "[Warning at /path]", and they appear in no *.template.json, so a check
    // that greps the templates cannot see them.
    const messagesAt = (level: cxapi.SynthesisMessageLevel): SynthWarning[] =>
        asm.stacks.flatMap((artifact) =>
            artifact.messages
                .filter((m) => m.level === level)
                .map((m) => ({ path: m.id, message: String(m.entry.data) }))
        );
    const warnings = messagesAt(cxapi.SynthesisMessageLevel.WARNING);
    const errors = messagesAt(cxapi.SynthesisMessageLevel.ERROR);
    const infos = messagesAt(cxapi.SynthesisMessageLevel.INFO);

    // Remove the on-disk assembly now that templates, resources and warnings are all in memory.
    // A T1 assembly is ~166 MB and one jest run performs a dozen synths, so waiting for the
    // `newTestApp` teardown at the end of the file would hold every assembly of the file at once.
    // The app's outdir belongs to `newTestApp`, which removes whatever is left, so a synth that
    // throws before reaching here still leaks nothing.
    //
    // Best-effort by design: a failure to unlink must not fail a test that has already produced a
    // valid result, and on Windows an antivirus or indexer can hold a handle briefly.
    try {
        fs.rmSync(asm.directory, { recursive: true, force: true });
    } catch {
        /* leaves a temp directory behind; never a test failure */
    }

    return new SynthResult(
        name,
        t.partition,
        t.region,
        templates,
        resources,
        warnings,
        errors,
        infos,
        policyReport,
        iamRoleBundleText,
        assemblyMetadataText
    );
}

/**
 * Write the files `vams-iam-roles` reads from a `cdk.out` directory into `directory`: every template, the IAM
 * policy report, the IAM role bundle, `manifest.json` and `tree.json`. Only for a synth with VAMS stack role
 * customization, and with path metadata on (`aws:cdk:enable-path-metadata`, which the CDK CLI sets), because the
 * tool finds each construct reference's resource by its `aws:cdk:path`.
 */
export function writeIamRolesToolInput(s: SynthResult, directory: string): void {
    if (!s.policyReport || s.iamRoleBundleText === undefined || !s.assemblyMetadataText) {
        throw new Error("writeIamRolesToolInput(): the synth has no IAM policy report");
    }
    fs.mkdirSync(directory, { recursive: true });
    for (const [stackKey, template] of Object.entries(s.templates)) {
        fs.writeFileSync(
            path.join(directory, `${stackKey}.template.json`),
            JSON.stringify(template)
        );
    }
    fs.writeFileSync(
        path.join(directory, "iam-policy-report.json"),
        JSON.stringify(s.policyReport)
    );
    fs.writeFileSync(path.join(directory, IAM_ROLE_BUNDLE_FILE), s.iamRoleBundleText);
    for (const [file, text] of Object.entries(s.assemblyMetadataText)) {
        fs.writeFileSync(path.join(directory, file), text);
    }
}

/** All three shipped templates. Used by anything asserting a partition-wide property. */
export function synthAllTemplates(): Record<TemplateName, SynthResult> {
    return {
        commercial: synthTemplate("commercial"),
        govcloud: synthTemplate("govcloud"),
        eusovereign: synthTemplate("eusovereign"),
    };
}

/**
 * Assert something is absent, with a required control proving the check could have found it.
 *
 * `control` is not optional by design. An absent-resource assertion is satisfied equally by correct
 * behaviour and by a template that emitted nothing, and telling those apart is the whole point.
 *
 * ## Do NOT call this inside an `it.failing` test
 *
 * The safety mechanism inverts. `it.failing` requires the test body to throw, and this function throws
 * when the control finds nothing — so under `.failing`, a **broken control satisfies the ratchet** and
 * the test reports green while asserting nothing at all. That is the exact failure this helper exists to
 * prevent, reintroduced through the back door.
 *
 * The working pattern, which the T1 suites follow: put the control in its own ordinary (non-`.failing`)
 * test, and keep the `.failing` test to the post-fix assertion alone.
 *
 *     it("govcloud emits VPC endpoints at all", () => {           // control — must PASS today
 *         expect(synth("govcloud").countOfType("AWS::EC2::VPCEndpoint")).toBeGreaterThan(0);
 *     });
 *
 *     it.failing("FIX-###: no cognito endpoint is emitted", () => {   // ratchet — must FAIL today
 *         expect(cognitoEndpoints(synth("govcloud"))).toEqual([]);
 *     });
 */
export function expectAbsent(
    subject: string,
    found: unknown[],
    control: { description: string; count: number }
): void {
    // Jest's expect() takes a single argument, so the explanation goes in a thrown message rather than
    // a second parameter. Failing here is a harness/control problem, not a product problem, and the
    // message says so — otherwise the next reader "fixes" the wrong thing.
    if (control.count <= 0) {
        throw new Error(
            `positive control "${control.description}" found nothing, so the absence of ${subject} ` +
                `proves nothing. Fix the control before trusting this assertion.`
        );
    }
    expect(found).toEqual([]);
}

/** The `Handler` string of a Lambda resource. */
export const handlerOf = (r: Resource): string => SynthResult.flatten(r.properties.Handler);

/** The one Lambda whose handler is `handler`; fails when there are none or several. */
export function lambdaByHandler(s: SynthResult, handler: string): Resource {
    const found = s.where("AWS::Lambda::Function", (r) => handlerOf(r) === handler);
    expect(found).toHaveLength(1);
    return found[0];
}

/** Actions of one IAM statement, normalised to an array of strings. */
export const actionsOf = (statement: any): string[] =>
    ([] as unknown[]).concat(statement.Action ?? []).map(String);

/** Resources of one IAM statement, each flattened to a string. */
export const resourcesOf = (statement: any): string[] =>
    ([] as unknown[]).concat(statement.Resource ?? []).map((r) => SynthResult.flatten(r));

/** Logical id of the role a Lambda (`Role`) or CodeBuild project (`ServiceRole`) runs as. */
export function roleIdOf(resource: Resource, property = "Role"): string {
    const role = resource.properties[property];
    expect(role?.["Fn::GetAtt"]?.[1]).toBe("Arn");
    return role["Fn::GetAtt"][0];
}

/** Inline and managed policies in `stack` attached to one role. */
export function policiesAttachedTo(s: SynthResult, roleId: string, stack: string): Resource[] {
    const attached = (r: Resource) =>
        r.stack === stack &&
        ((r.properties.Roles ?? []) as any[]).some((ref) => ref?.Ref === roleId);
    return [
        ...s.where("AWS::IAM::Policy", attached),
        ...s.where("AWS::IAM::ManagedPolicy", attached),
    ];
}

/**
 * Every IAM statement attached to the function's execution role, from all three places CDK can put
 * one: inline `AWS::IAM::Policy`, the `AWS::IAM::ManagedPolicy` overflow, and role-level policies.
 */
export function statementsOf(s: SynthResult, fn: Resource): any[] {
    const roleId = roleIdOf(fn);
    const out: any[] = policiesAttachedTo(s, roleId, fn.stack).flatMap(
        (p) => (p.properties.PolicyDocument?.Statement ?? []) as any[]
    );
    const role = s
        .ofType("AWS::IAM::Role")
        .find((r) => r.stack === fn.stack && r.logicalId === roleId);
    for (const p of role?.properties.Policies ?? []) {
        out.push(...(p.PolicyDocument?.Statement ?? []));
    }
    return out;
}

/** Method+path pairs the synthesized REST API exposes, excluding the CORS preflight MOCKs. */
export function restApiPairs(s: SynthResult): Set<string> {
    const apis = s.ofType("AWS::ApiGateway::RestApi");
    expect(apis).toHaveLength(1);
    const body = apis[0].properties.Body;
    expect(body?.paths).toBeDefined();
    const pairs = new Set<string>();
    for (const [routePath, ops] of Object.entries<any>(body.paths)) {
        for (const method of Object.keys(ops)) {
            // OPTIONS is the unauthenticated CORS MOCK the spec builder adds per path; it is not a
            // backend route and apiRoutes.py correctly does not declare it.
            if (method.toLowerCase() === "options") continue;
            pairs.add(`${method.toUpperCase()} ${routePath}`);
        }
    }
    return pairs;
}

/**
 * The resource a property value in `fromStack` refers to.
 *
 * A resource in another nested stack is referenced through a parameter of this template, which the
 * parent stack feeds from a nested-stack output — itself fed from the next level down for a resource
 * under AddonBuilder. Two levels of nesting push the parameter's NAME past CloudFormation's limit and
 * CDK truncates it to a hash that no longer carries the construct id, so a name match cannot identify
 * the resource. Following parameter -> parent Parameters -> nested Output value until a `Fn::GetAtt
 * [<resource>, Arn]` or a `Ref` to a resource of the current template appears resolves the value to
 * the resource itself.
 */
export function resolveReference(
    s: SynthResult,
    fromStack: string,
    reference: unknown
): Resource | undefined {
    let stack = fromStack;
    let value: any = reference;
    const resource = (logicalId: string) =>
        s.resources.find((r) => r.stack === stack && r.logicalId === logicalId);
    for (let hops = 0; hops < 8; hops++) {
        if (value?.["Fn::GetAtt"]) {
            const [logicalId, attribute] = value["Fn::GetAtt"] as [string, string];
            if (attribute === "Arn") return resource(logicalId);
            // `Outputs.<name>` of a nested stack; output names embed the construct path, so exactly one
            // template carries each.
            const outputName = attribute.replace(/^Outputs\./, "");
            const nested = Object.entries<any>(s.templates).find(
                ([, tpl]) => tpl.Outputs?.[outputName]
            );
            if (!nested) return undefined;
            [stack, value] = [nested[0], nested[1].Outputs[outputName].Value];
            continue;
        }
        if (value?.Ref) {
            const ref: string = value.Ref;
            if (s.templates[stack]?.Resources?.[ref]) return resource(ref);
            // A parameter of this template: the parent's AWS::CloudFormation::Stack resource sets it.
            const parent = s
                .ofType("AWS::CloudFormation::Stack")
                .find((r) => r.properties.Parameters?.[ref] !== undefined);
            if (!parent) return undefined;
            [stack, value] = [parent.stack, parent.properties.Parameters[ref]];
            continue;
        }
        return undefined;
    }
    return undefined;
}

/** The Lambda an `AWS::Lambda::Permission` names, resolved across nested stacks. */
export function invokedFunction(s: SynthResult, permission: Resource): Resource | undefined {
    return resolveReference(s, permission.stack, permission.properties.FunctionName);
}

/** The restricted partitions, as a convenience for `test.each`. */
export const RESTRICTED_TEMPLATES: TemplateName[] = ["govcloud", "eusovereign"];
export const ALL_TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
