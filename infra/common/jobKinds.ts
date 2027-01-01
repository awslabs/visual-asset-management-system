/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { Stack } from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import type * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import type * as lambda from "aws-cdk-lib/aws-lambda";
import type * as s3 from "aws-cdk-lib/aws-s3";
import type * as Config from "../config/config";
import type { storageResources } from "../lib/nestedStacks/storage/storageBuilder-nestedStack";
import { ADDON_JOB_KIND_DEPLOYMENTS } from "./addonJobKinds";
import { CUSTOM_JOB_KIND_DEPLOYMENTS } from "./customJobKinds";
import * as apigateway from "aws-cdk-lib/aws-apigatewayv2";
import { RouteRegistry, attachFunctionToApi } from "../lib/nestedStacks/apiLambda/apiRouteRegistry";

/**
 * The deploy side of a job kind of the core Jobs framework (backend `common/jobs`).
 *
 * The backend registers a kind in Python (`common/jobKinds.py`, `common/addonJobKinds.py`,
 * `custom/customJobKinds.py`). A kind that starts a backend run from the shared `jobsService` function
 * needs that function's role to hold the grants for it (invoke the feature's own function, start a state
 * machine, read a table) and its environment to carry the names it reads. Those are declared here, one
 * entry per kind, in three lanes merged in the order core, add-on, custom:
 *
 * - core: `CORE_JOB_KIND_DEPLOYMENTS` below (core VAMS ships it empty; a core kind adds its entry here);
 * - add-on: `addonJobKinds.ts`;
 * - fork: `customJobKinds.ts` (shipped empty, never edited upstream).
 *
 * The resources a kind grants on are often built in another nested stack (the zip service in
 * ApiBuilder2, an add-on's function in its add-on stack). Those stacks publish them by key into one
 * {@link JobKindResources} registry the core stack creates; `core-stack.ts` applies the lanes with
 * {@link applyJobKindDeployments} after every stack is built, and the entry reads the resource by key. Each
 * stack a kind reads a resource from becomes an explicit dependency of the jobs service's stack (Rule 9).
 *
 * `grant` must do nothing when the kind's own feature is off (an add-on kind tests its own switch): the
 * jobs function is built in every deployment, so an add-on's grant must not appear without the add-on. A
 * resource that is not published (its feature is off) is `undefined` from `resources.optional*`, and
 * `resources.function(key)` throws, so a kind that needs a resource fails synth instead of deploying a
 * grant on nothing. Core job code names no add-on and no pipeline; only the lane files and the stacks that
 * publish a resource do.
 *
 * `infra/test/jobs/jobKindLanes.test.ts` keeps the lanes merged, disjoint and in their own prefix, and the
 * resource registry explicit.
 */
export interface JobKindDeployment {
    /** The kind id the backend registers, `<core|addon|custom>.<Name>`. */
    kindId: string;
    /** Adds the IAM statements and environment variables the kind's launch, reconcile and cancel need. */
    grant: (fn: lambda.Function, deployment: JobKindDeploymentContext) => void;
    /**
     * The kind's own create routes (backend `common/jobs/createRoutes.py`, declared in the same lane), attached
     * to the jobs service beside `POST /jobs`. The jobs service serves them with the same create. Each route must
     * also be an `ApiRoute` of the backend registry. Return none while the kind's switch is off.
     */
    createRoutes?: (
        config: Config.Config
    ) => ReadonlyArray<{ routePath: string; method: apigateway.HttpMethod }>;
}

export interface JobKindDeploymentContext {
    config: Config.Config;
    storageResources: storageResources;
    /** The resources other stacks published for job kinds, by key. */
    resources: JobKindResources;
    /** The API route registry the kinds' create routes are attached to (required when an entry declares one). */
    registry?: RouteRegistry;
}

type Kind = "function" | "table" | "bucket";

/**
 * Resources other nested stacks publish for job kinds, by key. A key is owned by the stack that publishes
 * it (a core stack uses a plain name such as `zipDownloadService`; an add-on or a fork prefixes its own
 * name). Publishing the same key twice fails synth. Reading a key records it, so the lane application can
 * make the jobs service's stack depend on the stack that holds it.
 */
export class JobKindResources {
    private readonly entries = new Map<string, { kind: Kind; value: any }>();
    private readonly read = new Set<string>();

    public addFunction(key: string, fn: lambda.IFunction): void {
        this.add(key, "function", fn);
    }

    public addTable(key: string, table: dynamodb.ITable): void {
        this.add(key, "table", table);
    }

    public addBucket(key: string, bucket: s3.IBucket): void {
        this.add(key, "bucket", bucket);
    }

    /** The function published under `key`; throws when none is. */
    public function(key: string): lambda.IFunction {
        return this.get(key, "function", true);
    }

    /** The function published under `key`, or undefined (its feature is off). */
    public optionalFunction(key: string): lambda.IFunction | undefined {
        return this.get(key, "function", false);
    }

    public table(key: string): dynamodb.ITable {
        return this.get(key, "table", true);
    }

    public optionalTable(key: string): dynamodb.ITable | undefined {
        return this.get(key, "table", false);
    }

    public bucket(key: string): s3.IBucket {
        return this.get(key, "bucket", true);
    }

    public optionalBucket(key: string): s3.IBucket | undefined {
        return this.get(key, "bucket", false);
    }

    /** The keys published so far (for tests and for the synth error of a missing key). */
    public keys(): string[] {
        return [...this.entries.keys()].sort();
    }

    /** The resources read through the getters since the registry was made. */
    public readResources(): Array<{ key: string; value: any }> {
        return [...this.read].map((key) => ({ key, value: this.entries.get(key)!.value }));
    }

    private add(key: string, kind: Kind, value: any): void {
        if (!/^[A-Za-z][A-Za-z0-9.]{0,63}$/.test(key)) {
            throw new Error(`Job kind resource key ${key} is not a plain name`);
        }
        if (this.entries.has(key)) {
            throw new Error(`Job kind resource ${key} is published twice`);
        }
        this.entries.set(key, { kind, value });
    }

    private get(key: string, kind: Kind, required: true): any;
    private get(key: string, kind: Kind, required: false): any | undefined;
    private get(key: string, kind: Kind, required: boolean): any {
        const entry = this.entries.get(key);
        if (!entry) {
            if (required) {
                throw new Error(
                    `Job kind resource ${key} is not published (published: ${
                        this.keys().join(", ") || "none"
                    })`
                );
            }
            return undefined;
        }
        if (entry.kind !== kind) {
            throw new Error(`Job kind resource ${key} is a ${entry.kind}, not a ${kind}`);
        }
        this.read.add(key);
        return entry.value;
    }
}

/**
 * The common grant of a kind whose backend is a function of its feature: `lambda:InvokeFunction` on that
 * one function (the unqualified ARN, no `:*`), and the function's name in `envName`.
 */
export function grantInvokeJobKindFunction(
    fn: lambda.Function,
    target: lambda.IFunction,
    envName: string
): void {
    fn.addToRolePolicy(
        new iam.PolicyStatement({
            effect: iam.Effect.ALLOW,
            actions: ["lambda:InvokeFunction"],
            resources: [target.functionArn],
        })
    );
    fn.addEnvironment(envName, target.functionName);
}

/** Core job kinds. Shipped empty: the framework registers none itself. */
export const CORE_JOB_KIND_DEPLOYMENTS: ReadonlyArray<JobKindDeployment> = [];

const KIND_ID_PATTERN = /^(core|addon|custom)(\.[A-Za-z][A-Za-z0-9]{0,31}){1,3}$/;

/**
 * The three lanes merged in order. Fails closed (throws, so `cdk synth` fails) on a malformed id, an id
 * outside its lane's prefix or a repeated id.
 */
export function mergeJobKindDeployments(
    core: ReadonlyArray<JobKindDeployment> = CORE_JOB_KIND_DEPLOYMENTS,
    addon: ReadonlyArray<JobKindDeployment> = ADDON_JOB_KIND_DEPLOYMENTS,
    custom: ReadonlyArray<JobKindDeployment> = CUSTOM_JOB_KIND_DEPLOYMENTS
): JobKindDeployment[] {
    const merged: JobKindDeployment[] = [];
    const seen = new Set<string>();
    for (const [lane, entries] of [
        ["core", core],
        ["addon", addon],
        ["custom", custom],
    ] as const) {
        for (const entry of entries) {
            if (!KIND_ID_PATTERN.test(entry.kindId) || entry.kindId.length > 64) {
                throw new Error(
                    `Job kind deployment ${entry.kindId} is not <core|addon|custom>.<Name>`
                );
            }
            if (!entry.kindId.startsWith(`${lane}.`)) {
                throw new Error(`Job kind deployment ${entry.kindId} is in the ${lane} lane`);
            }
            if (seen.has(entry.kindId)) {
                throw new Error(`Job kind deployment ${entry.kindId} is declared twice`);
            }
            seen.add(entry.kindId);
            merged.push(entry);
        }
    }
    return merged;
}

/**
 * Applies every lane entry to the jobs service, then makes the jobs service's stack depend explicitly on
 * each stack that holds a resource an entry read (Rule 9). Call it from `core-stack.ts` after every stack
 * that publishes into `context.resources` is built. Returns the stacks it added as dependencies.
 */
export function applyJobKindDeployments(
    jobsService: lambda.Function,
    context: JobKindDeploymentContext,
    deployments: ReadonlyArray<JobKindDeployment> = mergeJobKindDeployments()
): Stack[] {
    for (const deployment of deployments) {
        deployment.grant(jobsService, context);
        for (const route of deployment.createRoutes?.(context.config) ?? []) {
            if (!context.registry) {
                throw new Error(
                    `Job kind deployment ${deployment.kindId} declares a create route but no route registry was passed`
                );
            }
            attachFunctionToApi(Stack.of(jobsService), jobsService, {
                routePath: route.routePath,
                method: route.method,
                registry: context.registry,
            });
        }
    }
    const jobsStack = Stack.of(jobsService);
    const added: Stack[] = [];
    for (const { value } of context.resources.readResources()) {
        const stack = Stack.of(value);
        if (stack !== jobsStack && !added.includes(stack)) {
            jobsStack.addStackDependency(stack);
            added.push(stack);
        }
    }
    return added;
}
