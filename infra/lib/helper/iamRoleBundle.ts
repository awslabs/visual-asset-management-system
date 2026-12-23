/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The IAM role bundle: `vams-iam-role-bundle.json`, written next to AWS CDK's `iam-policy-report`
 * when `app.iamRoleConfig.useCustomVamsStackRoles` is on (#2623, #2624).
 *
 * Why it exists. AWS CDK writes `iam-policy-report.{txt,json}` (see `iamRoleCustomization.ts`). The
 * report is CDK's file and VAMS cannot change its writer. Three things in it cannot be used as policy:
 *
 * - Unresolved tokens in `Resource` values (`${Token[TOKEN.n]}`): the DynamoDB index grant of a table
 *   with no index, and Batch job queue and job definition ARNs.
 * - Construct references (`(path/To/Resource.Arn)`) in place of ARNs.
 * - A role passed to another service (`iam:PassRole`) printed as `arn:<partition>:iam::<account>:role`
 *   with no name, so it cannot be told from any other role.
 *
 * The bundle is a second, documented contract an offline tool reads in preference to the report. It
 * lists every role with its status and mapped name, every `iam:PassRole` target with its construct path
 * and mapped name, and every identity-policy statement with its `Resource` values evaluated against the
 * synthesized resources. A value that cannot be evaluated (a generated physical name, a Batch ARN, a
 * pseudo parameter) is listed under `unresolved` with a kind and a reference. Nothing is widened to
 * `*`, and no bare token text reaches the file.
 *
 * Two calls bracket the synth in `bin/infra.ts`:
 *
 * 1. `captureIamRoleBundle(app, config)` BEFORE `app.synth()` builds the bundle. AWS CDK renders the
 *    report during synthesis by rewriting each role's statements in place (`resolveJsonObject`), and
 *    synthesis also swaps cross-stack references for nested stack parameters. Both would hide what the
 *    bundle reports, so the statements are copied and evaluated first, while their tokens still
 *    resolve to the resources they name.
 * 2. `writeIamRoleBundle(assembly, bundle, app)` AFTER `app.synth()` adds the roles CDK created during
 *    synthesis and writes the file into the assembly.
 *
 * With the switch off, `captureIamRoleBundle` returns undefined and nothing else runs.
 * The bundle never fails the synth: a problem lists the bundle as `status: "partial"` with a reason.
 *
 * Contract: documentation/docusaurus-site/docs/developer/iam-role-bundle-schema.md. Breaking changes
 * bump `IAM_ROLE_BUNDLE_SCHEMA_VERSION`.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as cxapi from "aws-cdk-lib/cx-api";
import { RegionInfo } from "aws-cdk-lib/region-info";
import * as fs from "fs";
import * as path from "path";
import * as Config from "../../config/config";
import { runtimeBucketAccessTagsOf } from "./security";

export const IAM_ROLE_BUNDLE_FILE = "vams-iam-role-bundle.json";
export const IAM_ROLE_BUNDLE_SCHEMA_VERSION = 1;
const IAM_POLICY_REPORT_FILE = "iam-policy-report.json";
const POLICY_SYNTHESIZER_ID = "PolicySynthesizer";

export type BundleRoleStatus = "to-create" | "mapped" | "service-linked";

export interface BundleRole {
    path: string;
    status: BundleRoleStatus;
    mappedName: string | null;
    /**
     * Tags the pre-created role must carry, present only when there are any: with
     * app.assetBuckets.runtimeRegistration on, the access tags of the buckets registered at run time
     * (`vams:assetBucketsRead`, `vams:assetBucketsWrite`) and `vams:stackname`, which a run-time bucket's
     * policy matches (#1735). AWS CDK puts them on the roles it creates; `vams-iam-roles` puts them on
     * the roles it creates and adds them to existing ones.
     */
    tags?: Record<string, string>;
}

/** The name of the top-level stack that holds `stack` (a nested stack's parent chain, to the end). */
function rootStackName(stack: cdk.Stack | undefined): string | undefined {
    let cursor = stack;
    while (cursor?.nestedStackParent) cursor = cursor.nestedStackParent;
    return cursor?.stackName;
}

export interface BundleUnresolved {
    kind: string;
    ref: string;
    /**
     * The `Resource` value with every part that could be evaluated filled in and every part that
     * could not written as `<kind:ref>`, for example
     * `arn:aws:dynamodb:us-east-1:111111111111:table/<generated-physical-name:path/To/Table/Resource>/index/*`.
     * Present only when the value is a composition (a Join), not a bare reference.
     */
    pattern?: string;
}

export interface BundleResolvedStatement {
    effect: string;
    actions: string[];
    resources: string[];
    /** Present only when the statement has a Condition. */
    conditions?: unknown;
}

export interface BundleStatement {
    rolePath: string;
    index: number;
    resolved: BundleResolvedStatement[];
    unresolved: BundleUnresolved[];
}

export interface BundlePassedRole {
    passedRolePath: string | null;
    passedBy: string;
    statementIndex: number;
    mappedName: string | null;
}

/**
 * A role whose trust names another VAMS role (`Principal.AWS` = that role's ARN). In a discovery report
 * the trusted role has no name yet (`arn:<partition>:iam::<account>:role`), so the trust guard of
 * `vams-iam-roles` cannot accept it; this entry tells the tool which role it is, and the tool writes that
 * role's planned name into the trust (#1735: the bucket validation canary trusts the validation
 * function's role).
 */
export interface BundleTrustedRole {
    trustingRolePath: string;
    trustedRolePath: string;
    mappedName: string | null;
}

export interface IamRoleBundle {
    cdkLibVersion: string;
    mode: "discovery" | "mapped";
    partition: string;
    partialReasons: string[];
    passedRoles: BundlePassedRole[];
    reportFile: string;
    roles: BundleRole[];
    schemaVersion: number;
    statements: BundleStatement[];
    status: "complete" | "partial";
    /** Present only when a role's trust names another VAMS role (see `recordTrustedRole`). */
    trustedRoles?: BundleTrustedRole[];
    vamsVersion: string;
}

// ---------------------------------------------------------------------------------------------
// Trusted-role registry
// ---------------------------------------------------------------------------------------------

interface TrustedRoleRecord {
    trustingPath: string;
    trustedPath: string;
}

const trustedRoleRecords = new WeakMap<object, TrustedRoleRecord[]>();

/**
 * Name the VAMS role that `trusting`'s trust policy names as its principal (`assumedBy: new
 * iam.ArnPrincipal(trusted.roleArn)`). A discovery report prints that principal as
 * `arn:<partition>:iam::<account>:role` with no name; the bundle entry lets `vams-iam-roles` write the
 * trusted role's planned name into the trust, so it stays one exact same-account role ARN. It changes no
 * template, and does nothing unless VAMS stack role customization is on.
 */
export function recordTrustedRole(trusting: iam.IRole, trusted: iam.IRole | undefined): void {
    if (!trusted) return;
    const root = trusting.node.root;
    if (!root.node.tryFindChild(POLICY_SYNTHESIZER_ID)) return;
    const list = trustedRoleRecords.get(root) ?? [];
    list.push({ trustingPath: trusting.node.path, trustedPath: trusted.node.path });
    trustedRoleRecords.set(root, list);
}

// ---------------------------------------------------------------------------------------------
// Passed-role registry
// ---------------------------------------------------------------------------------------------

interface PassedRoleRecord {
    granteePath: string;
    passedPath: string;
    /** `passedRole.roleArn`: a string whose tokens still resolve until the process ends. */
    passedArn: string;
}

const passedRoleRecords = new WeakMap<object, PassedRoleRecord[]>();

/**
 * Name the role a policy statement passes to another service.
 *
 * `grantee.addToRolePolicy(new PolicyStatement({actions: ["iam:PassRole"], resources: [role.roleArn]}))`
 * leaves the report with `arn:<partition>:iam::<account>:role` and nothing that says WHICH role: an
 * unmapped role has no name, and a role's ARN token carries no construct path. Call this beside such a
 * statement so the bundle can name the passed role. It changes no template. It does nothing unless
 * VAMS stack role customization is on (the CDK policy synthesizer exists only then).
 */
export function recordPassedRole(grantee: iam.IRole | undefined, passed: iam.IRole): void {
    if (!grantee) return;
    const root = grantee.node.root;
    if (!root.node.tryFindChild(POLICY_SYNTHESIZER_ID)) return;
    const list = passedRoleRecords.get(root) ?? [];
    list.push({
        granteePath: grantee.node.path,
        passedPath: passed.node.path,
        passedArn: passed.roleArn,
    });
    passedRoleRecords.set(root, list);
}

// ---------------------------------------------------------------------------------------------
// Capture (before app.synth())
// ---------------------------------------------------------------------------------------------

interface CapturedRole {
    path: string;
    roleName: string;
    missing: boolean;
    stack: cdk.Stack | undefined;
    statements: any[];
}

export interface IamRoleBundleInputs {
    app: cdk.App;
    roles: CapturedRole[];
    passed: PassedRoleRecord[];
    /** Roles whose trust names another VAMS role (`recordTrustedRole`); absent in older test inputs. */
    trusted?: TrustedRoleRecord[];
    mode: "discovery" | "mapped";
    reasons: string[];
}

/** The stack that owns a construct path: the deepest Stack (nested stacks included) on the way down. */
function stackOfPath(app: cdk.App, constructPath: string): cdk.Stack | undefined {
    let cursor: any = app;
    let stack: cdk.Stack | undefined;
    for (const segment of constructPath.split("/")) {
        cursor = cursor.node.tryFindChild(segment);
        if (!cursor) break;
        if (cdk.Stack.isStack(cursor)) stack = cursor;
    }
    return stack;
}

/**
 * Copy what the bundle needs out of the app, before synthesis rewrites it. Returns undefined, and does
 * nothing else, unless `app.iamRoleConfig.useCustomVamsStackRoles` is on.
 */
export function captureIamRoleBundleInputs(
    app: cdk.App,
    config: Config.Config
): IamRoleBundleInputs | undefined {
    if (!config.app.iamRoleConfig || !config.app.iamRoleConfig.useCustomVamsStackRoles) {
        return undefined;
    }
    const vamsStacks =
        (config.iamRoleCustomizationJSON && config.iamRoleCustomizationJSON.vamsStacks) || {};
    const inputs: IamRoleBundleInputs = {
        app,
        roles: [],
        passed: [...(passedRoleRecords.get(app) ?? [])],
        trusted: [...(trustedRoleRecords.get(app) ?? [])],
        mode: vamsStacks.generateReportOnly ? "discovery" : "mapped",
        reasons: [],
    };
    try {
        const synthesizer: any = app.node.tryFindChild(POLICY_SYNTHESIZER_ID);
        const roleReport: Record<string, any> | undefined = synthesizer?.roleReport;
        if (!roleReport || typeof roleReport !== "object") {
            inputs.reasons.push("the CDK policy report holds no role data");
            return inputs;
        }
        if (Object.keys(synthesizer.managedPolicyReport ?? {}).length > 0) {
            inputs.reasons.push("customer managed policy statements are not included");
        }
        for (const [rolePath, entry] of Object.entries(roleReport)) {
            let statements: any[] = [];
            try {
                statements = JSON.parse(JSON.stringify(entry.policyStatements ?? []));
            } catch {
                inputs.reasons.push(`a statement of ${rolePath} could not be copied`);
            }
            inputs.roles.push({
                path: rolePath,
                roleName: String(entry.roleName ?? ""),
                missing: !!entry.missing,
                stack: stackOfPath(app, rolePath),
                statements,
            });
        }
    } catch (e) {
        inputs.reasons.push(`capture failed: ${describeError(e)}`);
    }
    return inputs;
}

// ---------------------------------------------------------------------------------------------
// Evaluation of one resolved CloudFormation value
// ---------------------------------------------------------------------------------------------

class Unresolvable extends Error {
    constructor(readonly kind: string, readonly ref: string, readonly pattern?: string) {
        super(`${kind}: ${ref}`);
    }
}

interface ElementInfo {
    path: string;
    type: string | undefined;
    node: cdk.CfnElement;
}

interface ArnType {
    nameProperty: string;
    refIs: "name" | "arn" | "other";
    arn: (partition: string, region: string, account: string, name: string) => string;
}

/** Resource types whose ARN follows from a literal physical name. Anything else is listed, never guessed. */
const ARN_TYPES: Record<string, ArnType> = {
    "AWS::DynamoDB::Table": {
        nameProperty: "tableName",
        refIs: "name",
        arn: (p, r, a, n) => `arn:${p}:dynamodb:${r}:${a}:table/${n}`,
    },
    "AWS::S3::Bucket": {
        nameProperty: "bucketName",
        refIs: "name",
        arn: (p, _r, _a, n) => `arn:${p}:s3:::${n}`,
    },
    "AWS::SQS::Queue": {
        nameProperty: "queueName",
        refIs: "other",
        arn: (p, r, a, n) => `arn:${p}:sqs:${r}:${a}:${n}`,
    },
    "AWS::SNS::Topic": {
        nameProperty: "topicName",
        refIs: "arn",
        arn: (p, r, a, n) => `arn:${p}:sns:${r}:${a}:${n}`,
    },
    "AWS::Lambda::Function": {
        nameProperty: "functionName",
        refIs: "name",
        arn: (p, r, a, n) => `arn:${p}:lambda:${r}:${a}:function:${n}`,
    },
    "AWS::StepFunctions::StateMachine": {
        nameProperty: "stateMachineName",
        refIs: "arn",
        arn: (p, r, a, n) => `arn:${p}:states:${r}:${a}:stateMachine:${n}`,
    },
    // CloudFormation's `Arn` attribute of a log group ends in `:*`, as in the policies CDK writes.
    "AWS::Logs::LogGroup": {
        nameProperty: "logGroupName",
        refIs: "name",
        arn: (p, r, a, n) => `arn:${p}:logs:${r}:${a}:log-group:${n}:*`,
    },
    "AWS::ECR::Repository": {
        nameProperty: "repositoryName",
        refIs: "name",
        arn: (p, r, a, n) => `arn:${p}:ecr:${r}:${a}:repository/${n}`,
    },
    "AWS::CodeBuild::Project": {
        nameProperty: "name",
        refIs: "name",
        arn: (p, r, a, n) => `arn:${p}:codebuild:${r}:${a}:project/${n}`,
    },
    "AWS::Events::EventBus": {
        nameProperty: "name",
        refIs: "name",
        arn: (p, r, a, n) => `arn:${p}:events:${r}:${a}:event-bus/${n}`,
    },
};

/** Types listed as `unresolved` with their own kind (the Batch names are generated at deploy). */
const NAMED_UNRESOLVED_KINDS: Record<string, string> = {
    "AWS::Batch::JobQueue": "batch-job-queue-name",
    "AWS::Batch::JobDefinition": "batch-job-definition-name",
    // Secrets Manager appends six random characters to the name of every secret's ARN.
    "AWS::SecretsManager::Secret": "generated-arn-suffix",
};

const PSEUDO_PARAMETERS = new Set([
    "AWS::AccountId",
    "AWS::NoValue",
    "AWS::NotificationARNs",
    "AWS::Partition",
    "AWS::Region",
    "AWS::StackId",
    "AWS::StackName",
    "AWS::URLSuffix",
]);

/** Pseudo parameters with no deploy-time-free value (the others evaluate from the stack environment). */
const STACK_PSEUDO_PARAMETERS = new Set([
    "AWS::StackId",
    "AWS::StackName",
    "AWS::NotificationARNs",
]);

const isLiteral = (value: unknown): value is string =>
    typeof value === "string" && !cdk.Token.isUnresolved(value);

class StackEvaluator {
    private index: Map<string, ElementInfo> | undefined;

    constructor(readonly stack: cdk.Stack, private readonly allStacks: () => StackEvaluator[]) {}

    private elements(): Map<string, ElementInfo> {
        if (this.index) return this.index;
        const index = new Map<string, ElementInfo>();
        for (const node of this.stack.node.findAll()) {
            if (!cdk.CfnElement.isCfnElement(node) || cdk.Stack.of(node) !== this.stack) continue;
            const logicalId = this.stack.resolve((node as cdk.CfnElement).logicalId);
            if (typeof logicalId !== "string") continue;
            let type: string | undefined;
            if (cdk.CfnResource.isCfnResource(node)) {
                type = (node as cdk.CfnResource).cfnResourceType;
            }
            index.set(logicalId, { path: node.node.path, type, node: node as cdk.CfnElement });
        }
        this.index = index;
        return index;
    }

    /** The element a logical id names: this stack first, otherwise a logical id no other stack shares. */
    lookup(logicalId: string): ElementInfo | undefined {
        const own = this.elements().get(logicalId);
        if (own) return own;
        const others = this.allStacks()
            .filter((s) => s !== this)
            .map((s) => s.elements().get(logicalId))
            .filter((e): e is ElementInfo => !!e);
        return others.length === 1 ? others[0] : undefined;
    }

    private literalEnv(field: "account" | "region"): string {
        // A nested stack's own account and Region are tokens; the stack that holds it has them.
        let owner: cdk.Stack = this.stack;
        while (owner.nestedStackParent) owner = owner.nestedStackParent;
        const value = owner[field];
        if (!isLiteral(value)) {
            throw new Unresolvable("pseudo-parameter", `${this.stack.node.path}#${field}`);
        }
        return value;
    }

    /** The partition of the deployment Region (a nested stack's own `partition` is a token). */
    partition(): string {
        const fromRegion = RegionInfo.get(this.literalEnv("region")).partition;
        if (!fromRegion) {
            throw new Unresolvable("pseudo-parameter", `${this.stack.node.path}#partition`);
        }
        return fromRegion;
    }

    /** The element's properties as AWS CDK holds them (camelCase), resolved against this stack. */
    private propertiesOf(info: ElementInfo): any {
        try {
            return this.stack.resolve((info.node as any).cfnProperties);
        } catch {
            return undefined;
        }
    }

    private elementArn(info: ElementInfo): string {
        const arnType = info.type ? ARN_TYPES[info.type] : undefined;
        if (info.type && NAMED_UNRESOLVED_KINDS[info.type]) {
            throw new Unresolvable(NAMED_UNRESOLVED_KINDS[info.type], info.path);
        }
        if (!arnType) {
            throw new Unresolvable("unsupported-resource-type", `${info.path} (${info.type})`);
        }
        const name = this.stack.resolve(this.propertiesOf(info)?.[arnType.nameProperty]);
        if (!isLiteral(name)) {
            throw new Unresolvable("generated-physical-name", info.path);
        }
        return arnType.arn(
            this.partition(),
            this.literalEnv("region"),
            this.literalEnv("account"),
            name
        );
    }

    /** Evaluate a resolved CloudFormation value to a string. */
    evaluate(value: any): string {
        const result = this.evaluateAny(value);
        if (typeof result !== "string") {
            throw new Unresolvable("intrinsic-function", "non-string value");
        }
        return result;
    }

    private evaluateAny(value: any): string | string[] {
        if (typeof value === "string") {
            return value;
        }
        if (typeof value === "number" || typeof value === "boolean") {
            return String(value);
        }
        if (!value || typeof value !== "object" || Array.isArray(value)) {
            throw new Unresolvable("intrinsic-function", "unsupported value");
        }
        const keys = Object.keys(value);
        if (keys.length !== 1) {
            throw new Unresolvable("intrinsic-function", "unsupported object");
        }
        const [fn] = keys;
        const arg = value[fn];
        switch (fn) {
            case "Fn::Join": {
                const [separator, parts] = arg as [string, any[]];
                let first: Unresolvable | undefined;
                const pieces = parts.map((part) => {
                    try {
                        return this.evaluate(part);
                    } catch (e) {
                        if (!(e instanceof Unresolvable)) throw e;
                        first = first ?? e;
                        return `<${e.kind}:${e.ref}>`;
                    }
                });
                if (first) {
                    throw new Unresolvable(first.kind, first.ref, pieces.join(separator));
                }
                return pieces.join(separator);
            }
            case "Fn::Sub": {
                if (typeof arg === "string" && !arg.includes("${")) return arg;
                throw new Unresolvable("intrinsic-function", "Fn::Sub with variables");
            }
            case "Fn::Select": {
                const [position, list] = arg as [number | string, any];
                const items = this.evaluateAny(list);
                const picked = Array.isArray(items) ? items[Number(position)] : undefined;
                if (picked === undefined) {
                    throw new Unresolvable("intrinsic-function", "Fn::Select out of range");
                }
                return picked;
            }
            case "Fn::Split": {
                const [delimiter, text] = arg as [string, any];
                return this.evaluate(text).split(delimiter);
            }
            case "Ref":
                return this.evaluateRef(String(arg));
            case "Fn::GetAtt":
                return this.evaluateGetAtt(arg);
            default:
                throw new Unresolvable("intrinsic-function", fn);
        }
    }

    private evaluateRef(target: string): string {
        if (target === "AWS::Partition") return this.partition();
        if (target === "AWS::AccountId") return this.literalEnv("account");
        if (target === "AWS::Region") return this.literalEnv("region");
        if (PSEUDO_PARAMETERS.has(target)) {
            throw new Unresolvable("pseudo-parameter", `${this.stack.node.path}#${target}`);
        }
        const info = this.lookup(target);
        if (!info) {
            throw new Unresolvable("cross-stack-reference", target);
        }
        if (!info.type) {
            throw new Unresolvable("parameter-reference", info.path);
        }
        if (NAMED_UNRESOLVED_KINDS[info.type]) {
            throw new Unresolvable(NAMED_UNRESOLVED_KINDS[info.type], info.path);
        }
        const arnType = ARN_TYPES[info.type];
        if (!arnType || arnType.refIs === "other") {
            throw new Unresolvable("unsupported-resource-type", `${info.path} (${info.type})`);
        }
        if (arnType.refIs === "arn") return this.elementArn(info);
        const name = this.stack.resolve(this.propertiesOf(info)?.[arnType.nameProperty]);
        if (!isLiteral(name)) {
            throw new Unresolvable("generated-physical-name", info.path);
        }
        return name;
    }

    private evaluateGetAtt(arg: any): string {
        const [target, attribute] = Array.isArray(arg) ? arg : String(arg).split(".");
        const info = this.lookup(String(target));
        if (!info) {
            throw new Unresolvable("cross-stack-reference", String(target));
        }
        if (attribute !== "Arn") {
            if (info.type && NAMED_UNRESOLVED_KINDS[info.type]) {
                throw new Unresolvable(
                    NAMED_UNRESOLVED_KINDS[info.type],
                    `${info.path}.${attribute}`
                );
            }
            throw new Unresolvable("unsupported-attribute", `${info.path}.${attribute}`);
        }
        return this.elementArn(info);
    }
}

// ---------------------------------------------------------------------------------------------
// Statement resolution
// ---------------------------------------------------------------------------------------------

const asArray = (value: unknown): any[] =>
    value === undefined || value === null ? [] : Array.isArray(value) ? value : [value];

const sortedUnique = (values: string[]): string[] => Array.from(new Set(values)).sort();

/** An IAM role ARN with no role name: what an unmapped role's `roleArn` evaluates to. */
const NAMELESS_ROLE_ARN = /^arn:[^:]+:iam::[^:]*:role$/;

/**
 * Evaluate the values of a Condition block. A value that cannot be evaluated is replaced by a
 * `<kind:ref>` marker that matches no real value, and is listed as `condition-value`: never emitted
 * as a raw CloudFormation intrinsic, and never dropped (a dropped condition widens the statement).
 */
function evaluateConditions(
    evaluator: StackEvaluator,
    conditions: any,
    unresolved: BundleUnresolved[]
): any {
    const evaluateLeaf = (leaf: any, where: string): any => {
        if (leaf === null || typeof leaf !== "object") return leaf;
        if (Array.isArray(leaf)) return leaf.map((item) => evaluateLeaf(item, where));
        try {
            return evaluator.evaluate(leaf);
        } catch (e) {
            const kind = e instanceof Unresolvable ? e.kind : "intrinsic-function";
            const ref = e instanceof Unresolvable ? e.ref : describeError(e);
            const marker =
                e instanceof Unresolvable && e.pattern !== undefined
                    ? e.pattern
                    : `<${kind}:${ref}>`;
            unresolved.push({ kind: "condition-value", ref: where, pattern: marker });
            return marker;
        }
    };
    if (conditions === null || typeof conditions !== "object" || Array.isArray(conditions)) {
        return evaluateLeaf(conditions, "Condition");
    }
    const out: Record<string, any> = {};
    for (const [operator, keys] of Object.entries<any>(conditions)) {
        if (keys === null || typeof keys !== "object" || Array.isArray(keys)) {
            out[operator] = evaluateLeaf(keys, operator);
            continue;
        }
        out[operator] = {};
        for (const [key, value] of Object.entries<any>(keys)) {
            out[operator][key] = evaluateLeaf(value, `${operator}/${key}`);
        }
    }
    return out;
}

interface ResolvedStatement {
    statement: BundleStatement;
    /** Evaluated `Resource` strings, in statement order (for passed-role matching). */
    resources: string[];
    actions: string[];
}

function resolveStatement(
    evaluator: StackEvaluator,
    rolePath: string,
    index: number,
    raw: any
): ResolvedStatement {
    const unresolved: BundleUnresolved[] = [];
    const resources: string[] = [];
    const namelessRoleArns = new Set<string>();
    const resolvedStatement: any = evaluator.stack.resolve(raw);
    const actions = sortedUnique(asArray(resolvedStatement?.Action).map((a) => String(a)));
    const isDynamo = actions.length > 0 && actions.every((a) => a.startsWith("dynamodb:"));

    for (const element of ["NotAction", "NotResource", "Principal", "NotPrincipal"]) {
        if (resolvedStatement && resolvedStatement[element] !== undefined) {
            unresolved.push({ kind: "unsupported-statement-element", ref: element });
        }
    }

    const rawResources = asArray(raw?.Resource);
    const siblingRef = (): string => {
        const first = rawResources
            .map((item) => {
                try {
                    return evaluator.stack.resolve(item);
                } catch {
                    return undefined;
                }
            })
            .find((item) => item && typeof item === "object");
        const target =
            first?.["Fn::GetAtt"]?.[0] ?? first?.["Fn::Join"]?.[1]?.[0]?.["Fn::GetAtt"]?.[0];
        return target ? evaluator.lookup(String(target))?.path ?? "" : "";
    };

    for (const item of rawResources) {
        let value: any;
        try {
            value = evaluator.stack.resolve(item);
        } catch (e) {
            unresolved.push({ kind: "intrinsic-function", ref: describeError(e) });
            continue;
        }
        if (value === undefined) {
            // A token that resolves to nothing: the DynamoDB index grant of a table with no index.
            unresolved.push({
                kind: isDynamo ? "dynamodb-index-no-value" : "token-no-value",
                ref: siblingRef(),
            });
            continue;
        }
        // A pseudo parameter that is a reference to another stack names THAT stack (the parent's
        // AWS::StackId), which the resolved `{Ref: AWS::StackId}` alone cannot say.
        const pseudo = pseudoParameterReference(item);
        if (pseudo) {
            unresolved.push(pseudo);
            continue;
        }
        try {
            const evaluated = evaluator.evaluate(value);
            resources.push(evaluated);
            if (NAMELESS_ROLE_ARN.test(evaluated)) {
                // The ARN names no role: the `passedRoles` entry of this statement says which.
                namelessRoleArns.add(evaluated);
                unresolved.push({ kind: "role-name-not-mapped", ref: evaluated });
            }
        } catch (e) {
            if (e instanceof Unresolvable) {
                unresolved.push(
                    e.pattern === undefined
                        ? { kind: e.kind, ref: e.ref }
                        : { kind: e.kind, ref: e.ref, pattern: e.pattern }
                );
            } else {
                unresolved.push({ kind: "intrinsic-function", ref: describeError(e) });
            }
        }
    }

    const entry: BundleResolvedStatement = {
        effect: String(resolvedStatement?.Effect ?? "Allow"),
        actions,
        resources: sortedUnique(resources.filter((r) => !namelessRoleArns.has(r))),
    };
    if (resolvedStatement?.Condition !== undefined) {
        entry.conditions = evaluateConditions(evaluator, resolvedStatement.Condition, unresolved);
    }
    const sortedUnresolved = uniqueUnresolved(unresolved);
    return {
        statement: {
            rolePath,
            index,
            // Always one entry: the effect, the actions and the conditions are never lost, even when
            // no resource could be evaluated (`resources: []` is not "no permission").
            resolved: [entry],
            unresolved: sortedUnresolved,
        },
        resources,
        actions,
    };
}

function pseudoParameterReference(item: unknown): BundleUnresolved | undefined {
    if (typeof item !== "string" || !cdk.Token.isUnresolved(item)) return undefined;
    const fragments = cdk.Tokenization.reverseString(item);
    if (fragments.length !== 1 || !cdk.Reference.isReference(fragments.firstToken))
        return undefined;
    const reference = fragments.firstToken as cdk.Reference;
    if (!STACK_PSEUDO_PARAMETERS.has(reference.displayName)) return undefined;
    return {
        kind: "pseudo-parameter",
        ref: `${reference.target.node.path}#${reference.displayName}`,
    };
}

function uniqueUnresolved(list: BundleUnresolved[]): BundleUnresolved[] {
    const seen = new Map<string, BundleUnresolved>();
    for (const item of list)
        seen.set(`${item.kind}\u0000${item.ref}\u0000${item.pattern ?? ""}`, item);
    return Array.from(seen.values()).sort(
        (a, b) =>
            a.kind.localeCompare(b.kind) ||
            a.ref.localeCompare(b.ref) ||
            (a.pattern ?? "").localeCompare(b.pattern ?? "")
    );
}

function describeError(e: unknown): string {
    const message = e instanceof Error ? e.message : String(e);
    return message.replace(/\s+/g, " ").slice(0, 200);
}

// ---------------------------------------------------------------------------------------------
// Bundle
// ---------------------------------------------------------------------------------------------

function cdkLibVersion(): string {
    try {
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        return String(require("aws-cdk-lib/package.json").version);
    } catch {
        return "unknown";
    }
}

function roleStatus(role: CapturedRole): BundleRoleStatus {
    if (role.missing) return "to-create";
    return role.roleName.startsWith("AWSServiceRoleFor") ? "service-linked" : "mapped";
}

const isPassRole = (actions: string[]): boolean =>
    actions.some((a) => a.toLowerCase() === "iam:passrole");

/** The role name at the end of an IAM role ARN, or undefined for an ARN with no name. */
function roleNameOfArn(arn: string): string | undefined {
    const match = /^arn:[^:]+:iam::[^:]*:role\/(?:.*\/)?([^/]+)$/.exec(arn);
    return match ? match[1] : undefined;
}

/** Build the bundle in memory. Exported for tests. */
export function buildIamRoleBundle(inputs: IamRoleBundleInputs): IamRoleBundle {
    const reasons = [...inputs.reasons];
    const roles = [...inputs.roles].sort((a, b) => a.path.localeCompare(b.path));

    const stacks = new Map<cdk.Stack, StackEvaluator>();
    const allStacks = (): StackEvaluator[] => Array.from(stacks.values());
    const evaluatorFor = (stack: cdk.Stack): StackEvaluator => {
        let evaluator = stacks.get(stack);
        if (!evaluator) {
            evaluator = new StackEvaluator(stack, allStacks);
            stacks.set(stack, evaluator);
        }
        return evaluator;
    };
    // Every stack that owns a role is known up front so a cross-stack reference can find its target.
    for (const role of roles) if (role.stack) evaluatorFor(role.stack);
    for (const stack of inputs.app.node.findAll().filter((n) => cdk.Stack.isStack(n))) {
        evaluatorFor(stack as cdk.Stack);
    }

    const accessTags = runtimeBucketAccessTagsOf(inputs.app);
    const bundleRoles: BundleRole[] = roles.map((role) => {
        const status = roleStatus(role);
        const access = status === "service-linked" ? undefined : accessTags.get(role.path);
        const stackName = rootStackName(role.stack);
        if (access && !stackName) reasons.push(`no stack name for the tags of ${role.path}`);
        return {
            path: role.path,
            status,
            mappedName: status === "mapped" ? role.roleName : null,
            ...(access && stackName ? { tags: { ...access, "vams:stackname": stackName } } : {}),
        };
    });
    const listed = new Set(roles.map((role) => role.path));
    for (const tagged of accessTags.keys()) {
        if (!listed.has(tagged)) {
            reasons.push(
                `${tagged} carries run-time bucket access tags but is not in the CDK report`
            );
        }
    }
    const mappedNameOf = new Map(bundleRoles.map((r) => [r.path, r.mappedName]));
    const pathsByName = new Map<string, string[]>();
    for (const r of bundleRoles) {
        if (r.mappedName)
            pathsByName.set(r.mappedName, [...(pathsByName.get(r.mappedName) ?? []), r.path]);
    }

    const statements: BundleStatement[] = [];
    const passedRoles: BundlePassedRole[] = [];
    const partitions = new Set<string>();

    for (const role of roles) {
        if (!role.stack) {
            reasons.push(`no stack found for ${role.path}`);
            continue;
        }
        const evaluator = evaluatorFor(role.stack);
        const claimed = new Set<number>();
        const resolvedPassRole: Array<{ index: number; resources: string[] }> = [];

        role.statements.forEach((raw, index) => {
            let resolved: ResolvedStatement;
            try {
                resolved = resolveStatement(evaluator, role.path, index, raw);
            } catch (e) {
                reasons.push(`statement ${index} of ${role.path}: ${describeError(e)}`);
                return;
            }
            statements.push(resolved.statement);
            for (const resource of resolved.resources) {
                const arn = /^arn:(aws[a-z-]*):/.exec(resource);
                if (arn) partitions.add(arn[1]);
            }
            if (isPassRole(resolved.actions)) {
                resolvedPassRole.push({ index, resources: resolved.resources });
            }
        });

        // Roles named at a registered call site (the only way to name one that has no mapped name yet).
        for (const record of inputs.passed.filter((r) => r.granteePath === role.path)) {
            let arn: string | undefined;
            try {
                arn = evaluator.evaluate(evaluator.stack.resolve(record.passedArn));
            } catch {
                arn = undefined;
            }
            const hit = resolvedPassRole.find(
                (s) => arn !== undefined && s.resources.includes(arn) && !claimed.has(s.index)
            );
            if (!hit) {
                reasons.push(`no iam:PassRole statement matches a passed role of ${role.path}`);
                continue;
            }
            claimed.add(hit.index);
            passedRoles.push({
                passedRolePath: record.passedPath,
                passedBy: role.path,
                statementIndex: hit.index,
                mappedName: mappedNameOf.get(record.passedPath) ?? null,
            });
        }

        // Every other iam:PassRole statement: a mapped name leads back to its role; otherwise the
        // statement is listed with no path, because discovery mode gives the ARN no identity.
        for (const statement of resolvedPassRole.filter((s) => !claimed.has(s.index))) {
            for (const resource of statement.resources) {
                const name = roleNameOfArn(resource);
                const owners = name ? pathsByName.get(name) ?? [] : [];
                if (name && owners.length === 1) {
                    passedRoles.push({
                        passedRolePath: owners[0],
                        passedBy: role.path,
                        statementIndex: statement.index,
                        mappedName: name,
                    });
                } else {
                    passedRoles.push({
                        passedRolePath: null,
                        passedBy: role.path,
                        statementIndex: statement.index,
                        mappedName: name ?? null,
                    });
                    const target = statements.find(
                        (s) => s.rolePath === role.path && s.index === statement.index
                    );
                    target?.unresolved.push({
                        kind: "passed-role-unidentified",
                        ref: resource,
                    });
                }
            }
        }
    }

    // Roles whose trust names another VAMS role: the trusted role's path (and its mapped name, once
    // mapped), so the tool can name it in a discovery plan. Both must be roles of the report.
    const trustedRoles: BundleTrustedRole[] = [];
    for (const record of inputs.trusted ?? []) {
        if (!listed.has(record.trustingPath) || !listed.has(record.trustedPath)) {
            reasons.push(
                `the trusted role of ${record.trustingPath} (${record.trustedPath}) is not in the CDK report`
            );
            continue;
        }
        trustedRoles.push({
            trustingRolePath: record.trustingPath,
            trustedRolePath: record.trustedPath,
            mappedName: mappedNameOf.get(record.trustedPath) ?? null,
        });
    }
    trustedRoles.sort(
        (a, b) =>
            a.trustingRolePath.localeCompare(b.trustingRolePath) ||
            a.trustedRolePath.localeCompare(b.trustedRolePath)
    );

    for (const s of statements) s.unresolved = uniqueUnresolved(s.unresolved);
    statements.sort((a, b) =>
        a.rolePath === b.rolePath ? a.index - b.index : a.rolePath.localeCompare(b.rolePath)
    );
    passedRoles.sort(
        (a, b) =>
            a.passedBy.localeCompare(b.passedBy) ||
            a.statementIndex - b.statementIndex ||
            String(a.passedRolePath).localeCompare(String(b.passedRolePath))
    );

    return {
        cdkLibVersion: cdkLibVersion(),
        mode: inputs.mode,
        partition: partitions.size === 1 ? Array.from(partitions)[0] : "unknown",
        partialReasons: sortedUnique(reasons),
        passedRoles,
        reportFile: IAM_POLICY_REPORT_FILE,
        roles: bundleRoles,
        schemaVersion: IAM_ROLE_BUNDLE_SCHEMA_VERSION,
        statements,
        status: reasons.length === 0 ? "complete" : "partial",
        ...(trustedRoles.length > 0 ? { trustedRoles } : {}),
        vamsVersion: Config.VAMS_VERSION,
    };
}

/** JSON with every object's keys sorted: the same input always gives the same bytes. */
export function serializeIamRoleBundle(bundle: IamRoleBundle): string {
    const sort = (value: any): any => {
        if (Array.isArray(value)) return value.map(sort);
        if (value && typeof value === "object") {
            return Object.keys(value)
                .sort()
                .reduce<Record<string, any>>((acc, key) => {
                    acc[key] = sort(value[key]);
                    return acc;
                }, {});
        }
        return value;
    };
    return JSON.stringify(sort(bundle), undefined, 2) + "\n";
}

/**
 * Build the bundle from the app BEFORE `app.synth()`. Returns undefined, and does nothing else, unless
 * `app.iamRoleConfig.useCustomVamsStackRoles` is on. Never throws: a failure gives a bundle with
 * `status: "partial"` and a reason.
 */
export function captureIamRoleBundle(
    app: cdk.App,
    config: Config.Config
): IamRoleBundle | undefined {
    const inputs = captureIamRoleBundleInputs(app, config);
    if (!inputs) return undefined;
    try {
        return buildIamRoleBundle(inputs);
    } catch (e) {
        console.warn(`vams-iam-role-bundle: partial bundle (${describeError(e)})`);
        return {
            cdkLibVersion: cdkLibVersion(),
            mode: inputs.mode,
            partition: "unknown",
            partialReasons: [`bundle build failed: ${describeError(e)}`],
            passedRoles: [],
            reportFile: IAM_POLICY_REPORT_FILE,
            roles: [],
            schemaVersion: IAM_ROLE_BUNDLE_SCHEMA_VERSION,
            statements: [],
            status: "partial",
            vamsVersion: Config.VAMS_VERSION,
        };
    }
}

/** One statement of a role as AWS CDK renders it into the report, with no stack to evaluate against. */
function renderedStatement(
    rolePath: string,
    index: number,
    raw: any,
    partition: string
): BundleStatement {
    const unresolved: BundleUnresolved[] = [];
    const resources: string[] = [];
    const render = (text: string): string =>
        partition === "unknown" ? text : text.replace(/\(PARTITION\)/g, partition);
    const isReference = (text: string): boolean => /\(.*\)|\$\{Token\[/.test(text);
    for (const item of asArray(raw?.Resource)) {
        const text = typeof item === "string" ? item : JSON.stringify(item);
        const reference = /^\((.+)\.([A-Za-z0-9:]+)\)$/.exec(text);
        if (reference) {
            unresolved.push({
                kind: "rendered-reference",
                ref: `${reference[1]}.${reference[2]}`,
            });
        } else if (isReference(render(text))) {
            unresolved.push({
                kind: "rendered-reference",
                ref: render(text).replace(/\$\{Token\[[^\]]*\]\}/g, "<token>"),
            });
        } else {
            resources.push(render(text));
        }
    }
    const entry: BundleResolvedStatement = {
        effect: String(raw?.Effect ?? "Allow"),
        actions: sortedUnique(asArray(raw?.Action).map((a) => String(a))),
        resources: sortedUnique(resources),
    };
    if (raw?.Condition !== undefined) {
        // Values AWS CDK rendered as a reference or a token are not evaluated: list them, never emit them.
        const conditions: Record<string, any> = {};
        for (const [operator, keys] of Object.entries<any>(raw.Condition)) {
            conditions[operator] = {};
            for (const [key, value] of Object.entries<any>(keys ?? {})) {
                conditions[operator][key] =
                    asArray(value).length > 1 || Array.isArray(value)
                        ? asArray(value).map((v) => renderConditionLeaf(v, `${operator}/${key}`))
                        : renderConditionLeaf(value, `${operator}/${key}`);
            }
        }
        entry.conditions = conditions;
    }
    function renderConditionLeaf(leaf: any, where: string): any {
        if (typeof leaf !== "string" && (leaf === null || typeof leaf !== "object")) return leaf;
        const text = typeof leaf === "string" ? render(leaf) : JSON.stringify(leaf);
        if (typeof leaf === "string" && !isReference(text)) return text;
        const marker = `<rendered-reference:${text.replace(/\$\{Token\[[^\]]*\]\}/g, "<token>")}>`;
        unresolved.push({ kind: "condition-value", ref: where, pattern: marker });
        return marker;
    }
    return { rolePath, index, resolved: [entry], unresolved: uniqueUnresolved(unresolved) };
}

/**
 * Reconcile the bundle, built before `app.synth()`, with the role report AWS CDK holds after it.
 *
 * AWS CDK adds roles and statements DURING synthesis: the provider role of the S3 auto-delete custom
 * resource, and the `DenyEniChangesByFunctionCode` statement the Lambda network interface aspect
 * attaches to every VPC Lambda role. They exist only in the report by then, with their statements
 * already rendered: a construct reference arrives as `(path/To/Resource.Arn)` and the partition as
 * `(PARTITION)`. They are added from the report, a rendered reference is listed as
 * `rendered-reference`, and nothing else about such a statement needs evaluation.
 *
 * The bundle is then checked against the report: one bundle statement for each report statement of
 * each role. When it cannot be sure (a role or statement it holds that the report no longer has, or
 * a count that still differs) the bundle is `partial` with a reason.
 */
export function addLateRoles(bundle: IamRoleBundle, app: cdk.App): IamRoleBundle {
    const synthesizer: any = app.node.tryFindChild(POLICY_SYNTHESIZER_ID);
    const roleReport: Record<string, any> | undefined = synthesizer?.roleReport;
    if (!roleReport || typeof roleReport !== "object") {
        return {
            ...bundle,
            partialReasons: sortedUnique([
                ...bundle.partialReasons,
                "the CDK policy report could not be read after synthesis",
            ]),
            status: "partial",
        };
    }
    const reasons = [...bundle.partialReasons];
    const roles = [...bundle.roles];
    const statements = [...bundle.statements];
    const known = new Set(bundle.roles.map((r) => r.path));

    // Statements the bundle holds, per role: the next index to add is one past the last held.
    const held = new Map<string, number>();
    for (const statement of bundle.statements) {
        held.set(
            statement.rolePath,
            Math.max(held.get(statement.rolePath) ?? 0, statement.index + 1)
        );
    }

    for (const [rolePath, entry] of Object.entries(roleReport)) {
        const reported = asArray(entry.policyStatements);
        if (!known.has(rolePath)) {
            const status = roleStatus({
                path: rolePath,
                roleName: String(entry.roleName ?? ""),
                missing: !!entry.missing,
                stack: undefined,
                statements: [],
            });
            roles.push({
                path: rolePath,
                status,
                mappedName: status === "mapped" ? String(entry.roleName ?? "") : null,
            });
        }
        const have = held.get(rolePath) ?? 0;
        for (let index = have; index < reported.length; index++) {
            statements.push(renderedStatement(rolePath, index, reported[index], bundle.partition));
        }
        const count = statements.filter((s) => s.rolePath === rolePath).length;
        if (count !== reported.length) {
            reasons.push(
                `${rolePath}: the bundle has ${count} statements and the CDK report ${reported.length}`
            );
        }
    }
    for (const role of bundle.roles) {
        if (!(role.path in roleReport)) {
            reasons.push(`${role.path} is in the bundle but no longer in the CDK report`);
        }
    }
    roles.sort((a, b) => a.path.localeCompare(b.path));
    statements.sort((a, b) =>
        a.rolePath === b.rolePath ? a.index - b.index : a.rolePath.localeCompare(b.rolePath)
    );
    return {
        ...bundle,
        partialReasons: sortedUnique(reasons),
        roles,
        statements,
        status: reasons.length === 0 ? "complete" : "partial",
    };
}

/**
 * Write `vams-iam-role-bundle.json` into the cloud assembly that `app.synth()` returned. A no-op when
 * `bundle` is undefined (the switch is off). Never throws.
 */
export function writeIamRoleBundle(
    assembly: cxapi.CloudAssembly,
    bundle: IamRoleBundle | undefined,
    app?: cdk.App
): void {
    if (!bundle) return;
    try {
        const complete = app ? addLateRoles(bundle, app) : bundle;
        fs.writeFileSync(
            path.join(assembly.directory, IAM_ROLE_BUNDLE_FILE),
            serializeIamRoleBundle(complete)
        );
    } catch (e) {
        console.warn(`vams-iam-role-bundle: not written (${describeError(e)})`);
    }
}
