/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Pre-deploy gate: the deployment Region's account quotas must actually admit what config.json asks for.
 *
 * WHY THIS IS A GATE AND NOT A `getConfig()` VALIDATION. Answering the question needs a live
 * `service-quotas` call, and `cdk synth` has to work offline and against a placeholder account — so the
 * check cannot live there. Baking a static per-Region table into `config.ts` instead would go stale as
 * quotas are raised and start REJECTING valid configurations, which is worse than the failure it prevents:
 * a wrong rejection blocks a correct deployment with no workaround but editing VAMS. A gate run
 * immediately before `cdk deploy` has neither problem — it asks AWS, and it costs seconds.
 *
 * MEASURED, which is why it exists. `app.api.apiGatewayRest.apiGatewayTimeoutTime` was 87 (seconds), and
 * the account's `L-E5AE38E3` quota is 87000 ms in us-west-2 but the untouched default 29000 ms in
 * us-east-1. The deploy ran for roughly twenty minutes, created over a thousand resources, and then failed
 * importing the OpenAPI document with one line per route:
 *
 *     Unable to put integration on 'GET' for resource at path '/tags':
 *       Timeout should be between 50 ms and 29000 ms
 *
 * repeated for every one of ~100 paths, and rolled the whole core stack back. The message never names the
 * configured value or the quota, so the ~100 identical lines read as a VAMS defect rather than as one
 * account limit.
 *
 * It also counts the Region's AWS CloudTrail trails when `app.addStackCloudTrailLogs` creates one: a
 * fresh deploy into a Region that already holds five fails on the trail, late in the core stack.
 *
 * It also reads the free addresses of the imported subnets (see checkImportedSubnetAddresses) and compares
 * them with what the enabled features place in each subnet group (scripts/subnetAddressEstimate.ts): a
 * fresh deploy into subnets that are too small fails about 25 minutes in. Below the low-end figure fails;
 * below the high-end figure warns.
 *
 * It also compares the account's IAM role headroom (`iam:GetAccountSummary`, Roles against RolesQuota,
 * an account-wide figure) with the number of roles a fresh stack creates: a deploy that runs into the
 * quota fails late and rolls back. The check warns and does not block when the caller may not read the
 * summary.
 *
 * It also counts the Region's VPCs, internet gateways and Elastic IP addresses when VAMS creates the VPC
 * (see checkVpcResourceQuotas): a deploy into a Region already at one of those quotas fails when it
 * creates the VPC or the NAT gateways' addresses, and rolls back.
 *
 * Usage: `npm run check.quotas [-- --config-file <name>]` (or `--config-file=<name>`), with the same value
 * the deploy passes as CDK context `configFile` (default `config.json`).
 *
 * Exit codes: 0 pass, 1 a configured value exceeds the Region's quota, 2 the check could not be performed.
 * A check that could not run is NOT a pass — the caller must be able to tell the difference.
 */

import { execFileSync } from "child_process";
import * as fs from "fs";
import * as path from "path";
import { configFileFromArgs, resolveConfigFilePath } from "../config/configFile";
import {
    availabilityZoneCount,
    estimateSubnetAddresses,
    SubnetGroup,
} from "./subnetAddressEstimate";

/** One quota that a config value must fit inside. */
interface QuotaCheck {
    /** Where the value comes from, for the message. */
    configPath: string;
    serviceCode: string;
    quotaCode: string;
    quotaName: string;
    /** The configured value, already converted to the quota's units. */
    configured: number | undefined;
    units: string;
    /** What the operator has to do when it does not fit. */
    remedy: string;
}

function readConfig(): any {
    // `--config-file <name>` takes the same value as the CDK context `configFile` of the deploy.
    let p: string;
    try {
        p = resolveConfigFilePath(configFileFromArgs(process.argv.slice(2)));
    } catch (error) {
        console.log(`assertDeployQuotas: ${(error as Error).message}`);
        process.exit(2);
    }
    if (!fs.existsSync(p)) {
        console.log(`assertDeployQuotas: no configuration file at ${p} — nothing to check.`);
        process.exit(2);
    }
    console.log(`assertDeployQuotas: configuration file ${p}`);
    try {
        return JSON.parse(fs.readFileSync(p, "utf8"));
    } catch (error) {
        const reason = (error as Error).message;
        console.log(`assertDeployQuotas: cannot read ${p} as JSON (${reason}) — nothing checked.`);
        process.exit(2);
    }
}

function appliedQuota(region: string, serviceCode: string, quotaCode: string): number | undefined {
    // The applied value is what the account actually has. `get-service-quota` returns the applied value
    // when an increase was granted and the default otherwise, which is exactly the number that matters.
    try {
        const out = execFileSync(
            "aws",
            [
                "service-quotas",
                "get-service-quota",
                "--region",
                region,
                "--service-code",
                serviceCode,
                "--quota-code",
                quotaCode,
                "--query",
                "Quota.Value",
                "--output",
                "text",
            ],
            { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }
        ).trim();
        const value = Number(out);
        return Number.isFinite(value) ? value : undefined;
    } catch {
        return undefined;
    }
}

/**
 * AWS CloudTrail allows five trails per Region (a fixed limit, not a Service Quotas value). Trails
 * homed in the Region count against it. Whether a shadow trail (a multi-Region trail homed in another
 * Region, or an organization trail seen from a member account) also counts is not settled by the AWS
 * documentation, so a count that only reaches the limit with shadow trails is reported as UNKNOWN.
 */
export const CLOUDTRAIL_TRAILS_PER_REGION = 5;

/** Runs a command and returns its stdout; throws on a non-zero exit, like `execFileSync`. */
export type ExecFn = (file: string, args: string[]) => string;

const runAws: ExecFn = (file, args) =>
    execFileSync(file, args, { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });

export interface TrailCheckResult {
    status: "SKIP" | "OK" | "FAIL" | "UNKNOWN";
    message: string;
}

interface TrailSummary {
    Name?: string;
    TrailARN?: string;
    HomeRegion?: string;
}

/** `describe-trails` in `region`, with or without shadow trails; undefined when it could not run. */
function describeTrails(
    region: string,
    includeShadow: boolean,
    exec: ExecFn
): TrailSummary[] | undefined {
    try {
        const out = exec("aws", [
            "cloudtrail",
            "describe-trails",
            "--region",
            region,
            includeShadow ? "--include-shadow-trails" : "--no-include-shadow-trails",
            "--output",
            "json",
        ]);
        return (JSON.parse(out).trailList ?? []) as TrailSummary[];
    } catch {
        return undefined;
    }
}

const trailKey = (t: TrailSummary) => t.TrailARN ?? t.Name ?? "";

/**
 * The account's trails homed in `region`, and the shadow trails visible there (multi-Region trails
 * homed elsewhere, organization trails owned by another account). Undefined when either listing failed.
 */
function regionTrails(
    region: string,
    exec: ExecFn
): { home: string[]; shadow: string[] } | undefined {
    const own = describeTrails(region, false, exec);
    if (own === undefined) return undefined;
    const homeTrails = own.filter((t) => (t.HomeRegion ?? region) === region);
    const all = describeTrails(region, true, exec);
    if (all === undefined) return undefined;
    const homeKeys = new Set(homeTrails.map(trailKey));
    return {
        home: homeTrails.map((t) => t.Name ?? ""),
        shadow: all.filter((t) => !homeKeys.has(trailKey(t))).map((t) => t.Name ?? trailKey(t)),
    };
}

/**
 * Whether the core stack already holds a trail (an upgrade, which creates none). False when the stack
 * does not exist; undefined when that could not be determined.
 */
function stackHasTrail(region: string, stackName: string, exec: ExecFn): boolean | undefined {
    try {
        const out = exec("aws", [
            "cloudformation",
            "list-stack-resources",
            "--region",
            region,
            "--stack-name",
            stackName,
            "--query",
            "StackResourceSummaries[?ResourceType=='AWS::CloudTrail::Trail'].PhysicalResourceId",
            "--output",
            "json",
        ]);
        const ids = JSON.parse(out) as unknown[];
        return Array.isArray(ids) && ids.length > 0;
    } catch (error) {
        const stderr = String((error as { stderr?: unknown })?.stderr ?? (error as Error)?.message);
        return /does not exist/i.test(stderr) ? false : undefined;
    }
}

/**
 * `app.addStackCloudTrailLogs` (default true) creates one single-Region trail in the core stack. A
 * fresh deployment into a Region that already holds five trails fails late, after most of the core
 * stack has been created, so the count is checked before the deploy.
 */
export function checkCloudTrailTrails(
    config: any,
    region: string,
    exec: ExecFn = runAws,
    env: NodeJS.ProcessEnv = process.env
): TrailCheckResult {
    if (config?.app?.addStackCloudTrailLogs === false) {
        return {
            status: "SKIP",
            message: "app.addStackCloudTrailLogs is false — no trail is created",
        };
    }
    const trails = regionTrails(region, exec);
    if (trails === undefined) {
        return {
            status: "UNKNOWN",
            message:
                "could not list the Region's CloudTrail trails. Grant cloudtrail:DescribeTrails or check manually.",
        };
    }
    const count = trails.home.length;
    const shadowCount = trails.shadow.length;
    const limit = CLOUDTRAIL_TRAILS_PER_REGION;
    if (count + shadowCount < limit) {
        const shadowNote = shadowCount > 0 ? ` (plus ${shadowCount} shadow trail(s))` : "";
        return {
            status: "OK",
            message: `CloudTrail trails in ${region}: ${count} of ${limit}${shadowNote}`,
        };
    }

    const baseStackName = config?.app?.baseStackName || env.STACK_NAME;
    const owned =
        config?.name && baseStackName
            ? stackHasTrail(region, `${config.name}-core-${baseStackName}-${region}`, exec)
            : undefined;
    if (owned === true) {
        return {
            status: "OK",
            message: `CloudTrail trails in ${region}: ${count} of ${limit}, including this stack's own trail`,
        };
    }
    if (owned === undefined) {
        return {
            status: "UNKNOWN",
            message:
                `CloudTrail trails in ${region}: ${count} of ${limit}, and it could not be determined ` +
                "whether one belongs to this stack. Grant cloudformation:ListStackResources or check manually.",
        };
    }
    if (count < limit) {
        return {
            status: "UNKNOWN",
            message:
                `CloudTrail trails in ${region}: ${count} of ${limit} homed here, plus ${shadowCount} ` +
                `multi-Region or organization trail(s) homed elsewhere (${trails.shadow.join(
                    ", "
                )}). ` +
                "If AWS counts those against this Region the stack's trail cannot be created; check " +
                "manually, or set app.addStackCloudTrailLogs to false.",
        };
    }
    return {
        status: "FAIL",
        message:
            `${region} already has ${count} CloudTrail trails and AWS CloudTrail allows ${limit} per ` +
            "Region, so the stack's trail cannot be created. Set app.addStackCloudTrailLogs to false, or " +
            "delete a trail in this Region.",
    };
}

export interface SubnetCheckResult {
    status: "SKIP" | "OK" | "WARN" | "FAIL" | "UNKNOWN";
    message: string;
}

/** Whether the core stack exists (an upgrade). False when it does not; undefined when unknown. */
function coreStackExists(region: string, stackName: string, exec: ExecFn): boolean | undefined {
    try {
        exec("aws", [
            "cloudformation",
            "describe-stacks",
            "--region",
            region,
            "--stack-name",
            stackName,
            "--output",
            "json",
        ]);
        return true;
    } catch (error) {
        const stderr = String((error as { stderr?: unknown })?.stderr ?? (error as Error)?.message);
        return /does not exist/i.test(stderr) ? false : undefined;
    }
}

/** The configuration keys that list the imported subnets of each group. */
const SUBNET_ID_KEYS: Record<SubnetGroup, string> = {
    isolated: "optionalExternalIsolatedSubnetIds",
    private: "optionalExternalPrivateSubnetIds",
    public: "optionalExternalPublicSubnetIds",
};

function listedSubnetIds(vpc: any, group: SubnetGroup): string[] {
    return String(vpc?.[SUBNET_ID_KEYS[group]] ?? "")
        .split(",")
        .map((id) => id.trim())
        .filter((id) => id !== "" && id !== "UNDEFINED" && id !== "null");
}

/**
 * Imported subnets must have room for what the enabled features place in them. A synth cannot see free
 * addresses (it runs offline), so a subnet that is too small used to fail a fresh deployment about 25
 * minutes in with "subnet ... is out of IP addresses", roll the stack back, and meanwhile use up
 * addresses other workloads in a shared subnet needed. The gate asks EC2 before the deploy.
 *
 * The need comes from the configuration (estimateSubnetAddresses, the figures of the networking page):
 * a subnet with fewer free addresses than the low-end figure FAILS; one between the low-end and the
 * high-end figure (twice the low-end, the buffer for replacement during an upgrade and uneven spread)
 * WARNS and the check still passes. An upgrade already holds its interfaces in the subnets, so a count
 * below the low-end is a warning there.
 */
export function checkImportedSubnetAddresses(
    config: any,
    region: string,
    exec: ExecFn = runAws,
    env: NodeJS.ProcessEnv = process.env
): SubnetCheckResult {
    const vpc = config?.app?.useGlobalVpc;
    const vpcId = String(vpc?.optionalExternalVpcId ?? "").trim();
    if (!vpc?.enabled || !vpcId || vpcId === "UNDEFINED" || vpcId === "null") {
        return {
            status: "SKIP",
            message:
                "imported subnet addresses: not checked (needs useGlobalVpc with an external VPC)",
        };
    }
    const estimate = estimateSubnetAddresses(config);
    const groups = (["isolated", "private", "public"] as SubnetGroup[]).filter(
        (g) => listedSubnetIds(vpc, g).length > 0 && estimate[g].low > 0
    );
    if (groups.length === 0) {
        return {
            status: "SKIP",
            message:
                "imported subnet addresses: no imported subnet group needs addresses for the enabled features",
        };
    }

    const failing: string[] = [];
    const flagged = new Set<SubnetGroup>();
    const warning: string[] = [];
    const ok: string[] = [];
    const unknown: string[] = [];
    for (const group of groups) {
        const need = estimate[group];
        let subnets: { SubnetId?: string; AvailableIpAddressCount?: number }[];
        try {
            const out = exec("aws", [
                "ec2",
                "describe-subnets",
                "--region",
                region,
                "--subnet-ids",
                ...listedSubnetIds(vpc, group),
                "--output",
                "json",
            ]);
            subnets = JSON.parse(out).Subnets ?? [];
        } catch (error) {
            const stderr = String(
                (error as { stderr?: unknown })?.stderr ?? (error as Error)?.message
            );
            if (/InvalidSubnetID\.NotFound/i.test(stderr)) {
                // A wrong id is a configuration error, not a missing permission.
                const named = stderr.match(/subnet-[0-9a-z]+/gi) ?? [];
                unknown.push(
                    `imported ${group} subnet id(s) not found in ${region}` +
                        (named.length > 0 ? ` (${Array.from(new Set(named)).join(", ")})` : "") +
                        `: check ${SUBNET_ID_KEYS[group]} and env.region`
                );
                continue;
            }
            // Keep going: a FAIL already found for another group must not be dropped (exit 1 beats exit 2).
            unknown.push(
                `could not describe the imported ${group} subnets. Grant ec2:DescribeSubnets or check ` +
                    `manually that each has at least ${need.low} free addresses (${need.high} recommended)`
            );
            continue;
        }
        const free = (s: { AvailableIpAddressCount?: number }) => s.AvailableIpAddressCount ?? 0;
        const below = subnets.filter((s) => free(s) < need.low);
        const between = subnets.filter((s) => free(s) >= need.low && free(s) < need.high);
        const describe = (list: typeof subnets) =>
            list.map((s) => `${s.SubnetId} has ${free(s)}`).join(", ");
        if (below.length > 0 || between.length > 0) flagged.add(group);
        if (below.length > 0) {
            failing.push(
                `imported ${group} subnet(s) with too few free addresses (${describe(below)}; ` +
                    `${need.low} needed, ${need.high} recommended)`
            );
        }
        if (between.length > 0) {
            warning.push(
                `imported ${group} subnet(s) below the recommended free addresses (${describe(
                    between
                )}; ` + `${need.low} needed, ${need.high} recommended)`
            );
        }
        if (below.length === 0 && between.length === 0) {
            ok.push(
                `${group}: ${subnets.length} checked, each has at least ${need.high} free addresses`
            );
        }
    }

    // The advice names only what drives the flagged groups: the Lambda pairings count in the isolated
    // subnets, and in the private subnets for the private pipelines' functions, only with useForAllLambdas.
    const lambdaPairs =
        vpc.useForAllLambdas === true && (flagged.has("isolated") || flagged.has("private"));
    const advice =
        "The need follows the enabled features (see 'IP Addresses by Option' in the networking " +
        "documentation)" +
        (lambdaPairs
            ? "; with useForAllLambdas Lambda keeps one network interface per distinct subnet and " +
              "security group pair in each subnet"
            : "") +
        ". Use larger or emptier subnets, or turn off a feature or lower its concurrency.";
    const unknownText = unknown.length > 0 ? ` ${unknown.join("; ")}.` : "";
    if (failing.length > 0) {
        const message = `${failing.concat(warning).join("; ")}. ${advice}${unknownText}`;
        const baseStackName = config?.app?.baseStackName || env.STACK_NAME;
        const exists =
            config?.name && baseStackName
                ? coreStackExists(region, `${config.name}-core-${baseStackName}-${region}`, exec)
                : undefined;
        if (exists === true) {
            return {
                // A group that could not be read is not verified, so it still ends in exit 2.
                status: unknown.length > 0 ? "UNKNOWN" : "WARN",
                message: `${message} This stack already exists, so its interfaces may be part of the count.`,
            };
        }
        return { status: "FAIL", message };
    }
    if (unknown.length > 0) {
        const found = warning.length > 0 ? `${warning.join("; ")}. ${advice}` : "";
        return { status: "UNKNOWN", message: `${found}${unknownText}`.trim() };
    }
    if (warning.length > 0) {
        return { status: "WARN", message: `${warning.join("; ")}. ${advice}` };
    }
    return { status: "OK", message: `imported subnets: ${ok.join("; ")}` };
}

/**
 * Roles a fresh stack creates when no synthesized output is available. A measured fresh deployment
 * created about 143; the count varies with the enabled features, so this is an estimate.
 */
export const ESTIMATED_ROLES_PER_STACK = 150;

export interface RoleCheckResult {
    status: "OK" | "FAIL" | "WARN";
    message: string;
}

export interface SynthRoleCount {
    roles: number;
    /** true when the count covers only this configuration's core stack and its nested stacks */
    confident: boolean;
}

/**
 * Counts `AWS::IAM::Role` resources of the core stack `coreStackName` and the nested stacks its template
 * references (`aws:asset:path` metadata), so templates of another configuration in the same `cdkOutDir`
 * are not counted. When no core stack name is given, or a nested stack cannot be resolved to a template
 * file, the count covers every template in the directory and `confident` is false. Returns undefined when
 * the directory holds no template, a counted template is older than the configuration file (a stale
 * synth), or the core stack's template is absent (a synth of another configuration).
 */
export function countSynthesizedRoles(
    cdkOutDir: string,
    configMtimeMs: number,
    coreStackName?: string
): SynthRoleCount | undefined {
    try {
        const files = fs.readdirSync(cdkOutDir).filter((f) => f.endsWith(".template.json"));
        if (files.length === 0) return undefined;
        if (coreStackName && !files.includes(`${coreStackName}.template.json`)) return undefined;
        const countRoles = (resources: any): number =>
            Object.values(resources ?? {}).filter((r: any) => r?.Type === "AWS::IAM::Role").length;
        const load = (f: string): any => {
            const full = path.join(cdkOutDir, f);
            if (fs.statSync(full).mtimeMs < configMtimeMs) throw new Error("stale");
            return JSON.parse(fs.readFileSync(full, "utf8"));
        };
        let roles = 0;
        let confident = false;
        if (coreStackName) {
            confident = true;
            const seen = new Set<string>();
            const queue = [`${coreStackName}.template.json`];
            while (queue.length > 0) {
                const f = queue.pop() as string;
                if (seen.has(f)) continue;
                seen.add(f);
                const resources = load(f).Resources ?? {};
                roles += countRoles(resources);
                for (const r of Object.values<any>(resources)) {
                    if (r?.Type !== "AWS::CloudFormation::Stack") continue;
                    const nested = r?.Metadata?.["aws:asset:path"];
                    if (typeof nested === "string" && files.includes(nested)) queue.push(nested);
                    else confident = false;
                }
            }
        }
        if (!confident) {
            roles = 0;
            for (const f of files) roles += countRoles(load(f).Resources);
        }
        return roles > 0 ? { roles, confident } : undefined;
    } catch {
        return undefined;
    }
}

/**
 * An account allows a fixed number of IAM roles (default 1000, adjustable), shared by every stack in it.
 * A fresh deployment needs about ESTIMATED_ROLES_PER_STACK, or the count in the synthesized templates
 * when they are current; one that does not fit fails late and rolls back. An existing core stack already
 * holds its roles, so only the headroom is reported then. IAM is global, so the check is the same in
 * every partition. A caller without `iam:GetAccountSummary` gets a warning, not a failure. Only a count from
 * a current synthesized output of this configuration can fail the check: the estimate, or any count while
 * `app.iamRoleConfig.useCustomVamsStackRoles` supplies the roles, is reported as a warning.
 */
export function checkIamRoleHeadroom(
    config: any,
    region: string,
    exec: ExecFn = runAws,
    env: NodeJS.ProcessEnv = process.env,
    synthesizedRoles?: number,
    synthesisConfident = true
): RoleCheckResult {
    let summary: { Roles?: number; RolesQuota?: number };
    try {
        summary = JSON.parse(
            exec("aws", [
                "iam",
                "get-account-summary",
                "--region",
                region,
                "--query",
                "SummaryMap",
                "--output",
                "json",
            ])
        );
    } catch {
        return {
            status: "WARN",
            message:
                "could not read the account's IAM role count (iam:GetAccountSummary), so the role quota " +
                `was not checked. A fresh deployment needs roughly ${ESTIMATED_ROLES_PER_STACK} IAM roles.`,
        };
    }
    const used = summary?.Roles;
    const quota = summary?.RolesQuota;
    if (typeof used !== "number" || typeof quota !== "number") {
        return {
            status: "WARN",
            message: "the IAM account summary has no Roles or RolesQuota value; not checked.",
        };
    }
    const headroom = quota - used;
    const baseStackName = config?.app?.baseStackName || env.STACK_NAME;
    const exists =
        config?.name && baseStackName
            ? coreStackExists(region, `${config.name}-core-${baseStackName}-${region}`, exec)
            : undefined;
    if (exists === true) {
        return {
            status: "OK",
            message: `IAM roles in the account: ${used} of ${quota} (${headroom} free); the core stack exists, so an update adds few roles`,
        };
    }
    const needed = synthesizedRoles ?? ESTIMATED_ROLES_PER_STACK;
    const source = synthesizedRoles !== undefined ? "from the synthesized templates" : "estimated";
    if (needed <= headroom) {
        return {
            status: "OK",
            message: `IAM roles in the account: ${used} of ${quota} (${headroom} free), a fresh stack needs about ${needed} (${source})`,
        };
    }
    if (
        synthesizedRoles === undefined ||
        !synthesisConfident ||
        config?.app?.iamRoleConfig?.useCustomVamsStackRoles
    ) {
        return {
            status: "WARN",
            message:
                `the account has ${used} of ${quota} IAM roles (${headroom} free) and a fresh stack needs ` +
                `about ${needed} (${source}). The count is not confirmed: run the synth for this configuration ` +
                (synthesisConfident
                    ? ""
                    : "(the synthesized figure counts every template in cdk.out because this configuration's stack tree could not be identified, so it may include other configurations) ") +
                "for an exact figure; with app.iamRoleConfig.useCustomVamsStackRoles the stack creates few roles.",
        };
    }
    return {
        status: "FAIL",
        message:
            `the account has ${used} of ${quota} IAM roles (${headroom} free) and a fresh stack needs ` +
            `about ${needed} (${source}), so the deploy would fail on the role quota. Delete unused ` +
            "roles or request an increase of the IAM 'Roles per account' quota.",
    };
}

/**
 * Whether a VAMS-created VPC gets public and private subnets, and with them an internet gateway and a NAT
 * gateway (with an Elastic IP address) in each Availability Zone. Mirrors vpcHasPrivateAndPublicSubnets
 * (lib/helper/vpcSubnetLayout.ts), which needs the full `getConfig()` result; this reads the raw file, so
 * every key may be absent. test/config/deployQuotasVpcResources.test.ts keeps the two in step.
 */
export function createsPublicAndPrivateSubnets(config: any): boolean {
    const app = config?.app ?? {};
    const p = app.pipelines ?? {};
    const on = (o: any) => o?.enabled === true;
    const edh = app.addons?.useEdhWorkstations;
    return (
        (on(app.useAlb) && app.useAlb.usePublicSubnet === true) ||
        on(p.useRapidPipeline?.useEcs) ||
        on(p.useRapidPipeline?.useEks) ||
        on(p.useModelOps) ||
        on(p.useSplatToolbox) ||
        on(p.useIsaacLabTraining) ||
        on(p.useNvidiaCosmos) ||
        on(p.useNvidiaCosmos3) ||
        on(p.useNvidiaGr00t) ||
        on(p.useNvidiaFoundationFlow) ||
        (on(p.useGenAiCadStepAgent) && p.useGenAiCadStepAgent.runtime === "fargate") ||
        on(p.useImageTo3d) ||
        (on(edh) && edh.lambdaSubnets === "private") ||
        app.addons?.useMirisStreaming?.upload?.enabled === true
    );
}

export interface VpcQuotaCheckResult {
    status: "SKIP" | "OK" | "WARN" | "FAIL" | "UNKNOWN";
    message: string;
}

/** One Region-level count that a VAMS-created VPC adds to. */
interface VpcQuota {
    what: string;
    serviceCode: string;
    quotaCode: string;
    quotaName: string;
    /** How many this deploy adds. */
    adds: number;
    /** The describe call, and how to count its output. */
    describe: string[];
    count: (out: any) => number;
    permission: string;
}

/** The applied value of a Service Quotas quota through `exec`; undefined when it could not be read. */
function readQuota(
    region: string,
    serviceCode: string,
    quotaCode: string,
    exec: ExecFn
): number | undefined {
    try {
        const out = exec("aws", [
            "service-quotas",
            "get-service-quota",
            "--region",
            region,
            "--service-code",
            serviceCode,
            "--quota-code",
            quotaCode,
            "--query",
            "Quota.Value",
            "--output",
            "text",
        ]).trim();
        const value = Number(out);
        return out !== "" && Number.isFinite(value) ? value : undefined;
    } catch {
        return undefined;
    }
}

/**
 * A VPC that VAMS creates (`app.useGlobalVpc.enabled` without `optionalExternalVpcId`) adds one VPC to the
 * Region, and when it also has public and private subnets (createsPublicAndPrivateSubnets) one internet
 * gateway and one NAT gateway, with an Elastic IP address, per Availability Zone (the CDK default; the VPC
 * builder sets no `natGateways`). A Region already at one of those quotas fails the deploy when it creates
 * the resource, and rolls it back, so the counts are compared with the quotas before the deploy.
 *
 * An existing core stack already holds its VPC, and may already hold the gateway and the addresses, so a
 * count that leaves no room for them is a warning there. A count or a quota that cannot be read is
 * UNKNOWN (exit 2).
 */
export function checkVpcResourceQuotas(
    config: any,
    region: string,
    exec: ExecFn = runAws,
    env: NodeJS.ProcessEnv = process.env
): VpcQuotaCheckResult {
    const vpc = config?.app?.useGlobalVpc;
    const vpcId = String(vpc?.optionalExternalVpcId ?? "").trim();
    if (vpc?.enabled !== true) {
        return { status: "SKIP", message: "VPC quotas: not checked (app.useGlobalVpc is off)" };
    }
    if (vpcId && vpcId !== "UNDEFINED" && vpcId !== "null") {
        return {
            status: "SKIP",
            message: `VPC quotas: not checked (the deploy uses the existing VPC ${vpcId})`,
        };
    }
    const publicAndPrivate = createsPublicAndPrivateSubnets(config);
    const zones = availabilityZoneCount(config);
    const quotas: VpcQuota[] = [
        {
            what: "VPCs",
            serviceCode: "vpc",
            quotaCode: "L-F678F1CE",
            quotaName: "VPCs per Region",
            adds: 1,
            describe: ["ec2", "describe-vpcs", "--query", "Vpcs[].VpcId"],
            count: (ids) => (Array.isArray(ids) ? ids.length : 0),
            permission: "ec2:DescribeVpcs",
        },
    ];
    if (publicAndPrivate) {
        quotas.push(
            {
                what: "internet gateways",
                serviceCode: "vpc",
                quotaCode: "L-A4707A72",
                quotaName: "Internet gateways per Region",
                adds: 1,
                describe: [
                    "ec2",
                    "describe-internet-gateways",
                    "--query",
                    "InternetGateways[].InternetGatewayId",
                ],
                count: (ids) => (Array.isArray(ids) ? ids.length : 0),
                permission: "ec2:DescribeInternetGateways",
            },
            {
                what: "Elastic IP addresses",
                serviceCode: "ec2",
                quotaCode: "L-0263D0A3",
                quotaName: "EC2-VPC Elastic IPs",
                adds: zones,
                // The addresses Elastic Load Balancing manages for internet-facing load balancers carry
                // ServiceManaged and do not count against this quota.
                describe: [
                    "ec2",
                    "describe-addresses",
                    "--query",
                    "Addresses[].{id: AllocationId, managed: ServiceManaged}",
                ],
                count: (list) =>
                    Array.isArray(list) ? list.filter((a: any) => !a?.managed).length : 0,
                permission: "ec2:DescribeAddresses",
            }
        );
    }

    const short: { q: VpcQuota; used: number; limit: number }[] = [];
    const ok: string[] = [];
    const unknown: string[] = [];
    for (const q of quotas) {
        let used: number;
        try {
            used = q.count(
                JSON.parse(
                    exec("aws", [
                        q.describe[0],
                        q.describe[1],
                        "--region",
                        region,
                        ...q.describe.slice(2),
                        "--output",
                        "json",
                    ])
                )
            );
        } catch {
            unknown.push(
                `could not count the Region's ${q.what}. Grant ${q.permission} or check manually`
            );
            continue;
        }
        const limit = readQuota(region, q.serviceCode, q.quotaCode, exec);
        if (limit === undefined) {
            unknown.push(
                `could not read the '${q.quotaName}' quota (${q.quotaCode}). Grant ` +
                    "servicequotas:GetServiceQuota or check manually"
            );
            continue;
        }
        if (used + q.adds > limit) short.push({ q, used, limit });
        else ok.push(`${q.what} ${used} of ${limit} (this deploy adds ${q.adds})`);
    }

    const unknownText = unknown.length > 0 ? ` ${unknown.join("; ")}.` : "";
    if (short.length > 0) {
        const findings = short
            .map(
                ({ q, used, limit }) =>
                    `${region} has ${used} ${q.what} and its '${q.quotaName}' quota (${q.quotaCode}) is ` +
                    `${limit}, so the ${q.adds} this VPC adds do not fit`
            )
            .join("; ");
        const remedy =
            " Request an increase of that quota, or deploy into an existing VPC with " +
            "app.useGlobalVpc.optionalExternalVpcId.";
        const baseStackName = config?.app?.baseStackName || env.STACK_NAME;
        const exists =
            config?.name && baseStackName
                ? coreStackExists(region, `${config.name}-core-${baseStackName}-${region}`, exec)
                : undefined;
        if (exists === true) {
            return {
                status: unknown.length > 0 ? "UNKNOWN" : "WARN",
                message:
                    `${findings}.${remedy} This stack already exists, so its VPC, and any gateway and ` +
                    `addresses it already has, are part of the count.${unknownText}`,
            };
        }
        return { status: "FAIL", message: `${findings}.${remedy}${unknownText}` };
    }
    if (unknown.length > 0) {
        return { status: "UNKNOWN", message: `VPC quotas:${unknownText}` };
    }
    return { status: "OK", message: `VPC quotas in ${region}: ${ok.join("; ")}` };
}

function configMtimeMs(): number {
    try {
        return fs.statSync(resolveConfigFilePath(configFileFromArgs(process.argv.slice(2))))
            .mtimeMs;
    } catch {
        return Infinity;
    }
}

function main(): void {
    const config = readConfig();
    const region: string | undefined =
        config?.env?.region || process.env.AWS_REGION || process.env.AWS_DEFAULT_REGION;
    if (!region) {
        console.log("assertDeployQuotas: no region in config.env.region or the environment.");
        process.exit(2);
    }

    const timeoutSeconds = config?.app?.api?.apiGatewayRest?.apiGatewayTimeoutTime;

    const checks: QuotaCheck[] = [
        {
            configPath: "app.api.apiGatewayRest.apiGatewayTimeoutTime",
            serviceCode: "apigateway",
            quotaCode: "L-E5AE38E3",
            quotaName: "Maximum integration timeout in milliseconds",
            configured: typeof timeoutSeconds === "number" ? timeoutSeconds * 1000 : undefined,
            units: "ms",
            remedy:
                "request an increase to the Amazon API Gateway 'Maximum integration timeout' quota " +
                "(L-E5AE38E3) in this Region and wait for approval, or lower the configured value to " +
                "the Region's current limit",
        },
    ];

    console.log(`assertDeployQuotas: region ${region}`);
    const failures: string[] = [];
    let checked = 0;

    for (const check of checks) {
        if (check.configured === undefined) {
            console.log(`  SKIP ${check.configPath} — not set in the configuration file`);
            continue;
        }
        const limit = appliedQuota(region, check.serviceCode, check.quotaCode);
        if (limit === undefined) {
            // Not a pass. An unreadable quota is reported and exits 2, so a missing permission cannot
            // masquerade as a clean gate.
            console.log(
                `  UNKNOWN ${check.quotaName} (${check.quotaCode}) — could not read the quota. ` +
                    `Grant servicequotas:GetServiceQuota or check manually.`
            );
            process.exitCode = 2;
            continue;
        }
        checked++;
        const ok = check.configured <= limit;
        console.log(
            `  ${ok ? "OK  " : "FAIL"} ${check.configPath} = ${check.configured}${check.units}, ` +
                `quota ${check.quotaCode} = ${limit}${check.units}`
        );
        if (!ok) {
            failures.push(
                `${check.configPath} is ${check.configured}${check.units} but this Region's ` +
                    `"${check.quotaName}" quota is ${limit}${check.units}. ${check.remedy}.`
            );
        }
    }

    const trails = checkCloudTrailTrails(config, region);
    console.log(`  ${trails.status === "OK" ? "OK  " : trails.status} ${trails.message}`);
    if (trails.status === "OK") checked++;
    if (trails.status === "UNKNOWN") process.exitCode = 2;
    if (trails.status === "FAIL") failures.push(trails.message);

    const subnetsResult = checkImportedSubnetAddresses(config, region);
    console.log(
        `  ${subnetsResult.status === "OK" ? "OK  " : subnetsResult.status} ${
            subnetsResult.message
        }`
    );
    if (subnetsResult.status === "OK") checked++;
    if (subnetsResult.status === "UNKNOWN") process.exitCode = 2;
    if (subnetsResult.status === "FAIL") failures.push(subnetsResult.message);

    const vpcResult = checkVpcResourceQuotas(config, region);
    console.log(`  ${vpcResult.status === "OK" ? "OK  " : vpcResult.status} ${vpcResult.message}`);
    if (vpcResult.status === "OK") checked++;
    if (vpcResult.status === "UNKNOWN") process.exitCode = 2;
    if (vpcResult.status === "FAIL") failures.push(vpcResult.message);

    const synthCount = countSynthesizedRoles(
        path.join(__dirname, "..", "cdk.out"),
        configMtimeMs(),
        config?.name && (config?.app?.baseStackName || process.env.STACK_NAME)
            ? `${config.name}-core-${
                  config?.app?.baseStackName || process.env.STACK_NAME
              }-${region}`
            : undefined
    );
    const roles = checkIamRoleHeadroom(
        config,
        region,
        runAws,
        process.env,
        synthCount?.roles,
        synthCount?.confident
    );
    console.log(`  ${roles.status === "OK" ? "OK  " : roles.status} ${roles.message}`);
    if (roles.status === "OK") checked++;
    if (roles.status === "FAIL") failures.push(roles.message);

    if (failures.length > 0) {
        console.log("\nassertDeployQuotas: FAILED — the deploy would be rejected:");
        for (const f of failures) console.log(`  - ${f}`);
        process.exit(1);
    }
    if (process.exitCode === 2) {
        console.log("\nassertDeployQuotas: could not verify every quota (see UNKNOWN above).");
        return;
    }
    console.log(`assertDeployQuotas: OK — ${checked} quota check(s) passed for ${region}.`);
}

if (require.main === module) {
    main();
}
