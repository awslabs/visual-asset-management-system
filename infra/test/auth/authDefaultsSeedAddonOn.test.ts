/*
 * Copyright 2027 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The admin seed with an add-on that seeds admin constraints on (EDH Workstations, containers on).
 *
 * Each seed custom resource is named and keyed by its position in the admin list
 * (`constraintsStorageTable_<role>CustomResource_<i>`). A new core item placed before the add-on items
 * would move every add-on item up one index: CloudFormation would see a changed body on each existing
 * add-on seed resource and re-put those defaults on the next deploy, over an administrator's edits. The
 * `job` constraint of the core Jobs framework is therefore seeded apart from the indexed list, under ids of
 * its own (`..._job_<n>`): appended to the list it would instead move itself each time an add-on is turned
 * on or off, and re-put its default over an edit.
 *
 * Guards:
 * - every seed resource other than the job one has exactly the logical id and body it had before the job
 *   constraint existed: the digest below was computed on the base of the authorization branch (72494c53b8),
 *   where the job item is absent, and must not change when an item is appended;
 * - the job constraint's resources have the same ids and bodies with the add-on on and off, and the indexed
 *   list keeps consecutive positions.
 */

import * as cdk from "aws-cdk-lib";
import * as crypto from "crypto";
import * as iam from "aws-cdk-lib/aws-iam";
import { Template } from "aws-cdk-lib/assertions";
import { DynamoDbAuthDefaultsAdminConstructStack } from "../../lib/nestedStacks/auth/constructs/dynamodb-authdefaults-admin-construct";
import { newTestApp } from "../support/testApp";

const STORAGE = {
    dynamo: {
        rolesStorageTable: { tableName: "seed-roles" },
        userRolesStorageTable: { tableName: "seed-user-roles" },
        constraintsStorageTable: { tableName: "seed-constraints" },
    },
} as any;

const seedConfig = (edhEnabled: boolean): any => ({
    app: {
        adminUserId: "seed-admin@example.com",
        authProvider: { useCognito: { enabled: false, useSaml: false, useOidc: false } },
        addons: {
            usePhysnaSync: { enabled: false },
            useEdhWorkstations: { enabled: edhEnabled, containers: { enabled: true } },
        },
    },
});

function synthAdmin(edhEnabled: boolean): Template {
    const app = newTestApp();
    const stack = new cdk.Stack(app, `SeedAddonOnAdmin${edhEnabled ? "Edh" : "Base"}`);
    new DynamoDbAuthDefaultsAdminConstructStack(stack, "AuthDefaultsAdmin", {
        customResourceRole: new iam.Role(stack, "CustomResourceRole", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        }),
        lambdaCommonBaseLayer: undefined as any,
        storageResources: STORAGE,
        config: seedConfig(edhEnabled),
    });
    return Template.fromStack(stack);
}

interface Seed {
    logicalId: string;
    index: number;
    constraintId: string;
    body: string;
}

/** The constraint seed resources by position, each with its body without the seed dates. */
function seeds(template: Template): Seed[] {
    return Object.entries(template.findResources("Custom::AWS"))
        .map(([logicalId, resource]: [string, any]) => {
            const props = resource.Properties;
            const payload = JSON.parse(props.Create ?? props.Update);
            const item = payload.parameters?.Item ?? {};
            const { dateCreated, dateModified, ...row } = item;
            const id = String(payload.physicalResourceId?.id ?? "");
            const index = /_job_\d+$/.test(id) ? -1 : Number(id.match(/_(\d+)$/)?.[1]);
            const calls = ["Create", "Update", "Delete"].filter((call) => call in props);
            return {
                logicalId,
                index,
                constraintId: String(item.constraintId?.S ?? ""),
                body: JSON.stringify({
                    calls,
                    row,
                    physicalResourceId: payload.physicalResourceId,
                }),
            };
        })
        .filter((seed) => seed.constraintId !== "")
        .sort((a, b) => a.index - b.index);
}

const isJob = (seed: Seed): boolean => seed.constraintId.startsWith("initial_admin_allow_all_jobs");

function digest(list: Seed[]): string {
    return crypto
        .createHash("sha256")
        .update(list.map((s) => `${s.logicalId}=${s.body}`).join("\n"))
        .digest("hex");
}

// The seed resources other than the job constraint's, with EDH on, as on the base commit 72494c53b8
// (computed there by this same function; the job item did not exist yet).
const PRE_JOB_DIGEST_EDH_ON = "638fef242c8482fde910e1dc14f0f85bbff174b2eec20bb41edc51b0ce6a1dba"; // pragma: allowlist secret - SHA-256 pin of seed bodies, not a secret

describe("admin seed with an add-on that seeds admin constraints on", () => {
    const withEdh = seeds(synthAdmin(true));
    const withoutEdh = seeds(synthAdmin(false));

    test("every seed resource that existed before the job constraint keeps its id and body", () => {
        const existing = withEdh.filter((s) => !isJob(s));
        // Control: the add-on items are in the list.
        expect(existing.some((s) => s.constraintId.includes("edhworkstations"))).toBe(true);
        console.log(`admin seed digest without the job item, EDH on: ${digest(existing)}`);
        expect(digest(existing)).toBe(PRE_JOB_DIGEST_EDH_ON);
    });

    test("the job constraint has ids no list position moves, the same with the add-on on and off", () => {
        const on = withEdh.filter(isJob);
        const off = withoutEdh.filter(isJob);
        expect(on.length).toBe(1);
        expect(on[0].logicalId).toMatch(/CustomResourcejob0[0-9A-F]{8}$/);
        expect(on).toEqual(off);
    });

    test.each([
        ["on", withEdh],
        ["off", withoutEdh],
    ])("the indexed list keeps consecutive positions with the add-on %s", (_name, list) => {
        const indexed = list.filter((s) => !isJob(s)).map((s) => s.index);
        expect(indexed).toEqual(indexed.map((_v, n) => n));
    });
});
