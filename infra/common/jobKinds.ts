/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type * as lambda from "aws-cdk-lib/aws-lambda";
import type * as Config from "../config/config";
import type { storageResources } from "../lib/nestedStacks/storage/storageBuilder-nestedStack";
import { ADDON_JOB_KIND_DEPLOYMENTS } from "./addonJobKinds";
import { CUSTOM_JOB_KIND_DEPLOYMENTS } from "./customJobKinds";

/**
 * The deploy side of a job kind of the core Jobs framework (backend `common/jobs`).
 *
 * The backend registers a kind in Python (`common/jobKinds.py`, `common/addonJobKinds.py`,
 * `custom/customJobKinds.py`). A kind that starts a backend run from the shared `jobsService` function
 * needs that function's role to hold the grants for it (start a state machine, submit a Batch job, run
 * an Athena query) and its environment to carry the names it reads. Those are declared here, one entry
 * per kind, in three lanes merged in the order core, add-on, custom:
 *
 * - core: `CORE_JOB_KIND_DEPLOYMENTS` below (core VAMS ships it empty; a core kind adds its entry here);
 * - add-on: `addonJobKinds.ts`;
 * - fork: `customJobKinds.ts` (shipped empty, never edited upstream).
 *
 * `grant` receives the function and the deployment and must do nothing when the kind's own feature is
 * off (an add-on kind tests its own `config.app.addons.*` switch): the function is built in every
 * deployment, so an add-on's grant must not appear without the add-on. Core job code names no add-on and
 * no pipeline; only the lane files do.
 *
 * `infra/test/jobs/jobKindLanes.test.ts` keeps the lanes merged, disjoint and in their own prefix.
 */
export interface JobKindDeployment {
    /** The kind id the backend registers, `<core|addon|custom>.<Name>`. */
    kindId: string;
    /** Adds the IAM statements and environment variables the kind's launch, reconcile and cancel need. */
    grant: (fn: lambda.Function, deployment: JobKindDeploymentContext) => void;
}

export interface JobKindDeploymentContext {
    config: Config.Config;
    storageResources: storageResources;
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
