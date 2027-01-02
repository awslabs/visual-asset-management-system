/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The queue status route (`GET /workflows/executions/queue`) needs no seed row of its own: read back from
 * the synthesized `Custom::AWS` seed resources, the `admin` role's api row matches every path and the
 * `basicReadOnly` role's GET api row matches it through its `/workflows` prefix, and no read-only deny row
 * (the execution logs deny) matches it. Both seeded roles see every database, so the system-wide figures
 * are meant for them. The backend test
 * `tests/handlers/auth/test_execution_queue_route_seeds_and_templates.py` evaluates the same rows with
 * Casbin, and the shipped templates too.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import { Template } from "aws-cdk-lib/assertions";
import { DynamoDbAuthDefaultsAdminConstructStack } from "../../lib/nestedStacks/auth/constructs/dynamodb-authdefaults-admin-construct";
import { DynamoDbAuthDefaultsROConstructStack } from "../../lib/nestedStacks/auth/constructs/dynamodb-authdefaults-ro-construct";
import { newTestApp } from "../support/testApp";

const QUEUE_PATH = "/workflows/executions/queue";

const STORAGE = {
    dynamo: {
        rolesStorageTable: { tableName: "q-roles" },
        userRolesStorageTable: { tableName: "q-user-roles" },
        constraintsStorageTable: { tableName: "q-constraints" },
    },
} as any;

const seedConfig: any = {
    app: {
        adminUserId: "q-admin@example.com",
        authProvider: { useCognito: { enabled: false, useSaml: false, useOidc: false } },
        addons: { usePhysnaSync: { enabled: false }, useEdhWorkstations: { enabled: false } },
    },
};

function synth(kind: "admin" | "ro"): Template {
    const app = newTestApp();
    const stack = new cdk.Stack(app, `QueueSeedStack${kind}`);
    const props = {
        customResourceRole: new iam.Role(stack, "CustomResourceRole", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        }),
        lambdaCommonBaseLayer: undefined as any,
        storageResources: STORAGE,
        config: seedConfig,
    };
    if (kind === "admin") new DynamoDbAuthDefaultsAdminConstructStack(stack, "Admin", props);
    else new DynamoDbAuthDefaultsROConstructStack(stack, "RO", props);
    return Template.fromStack(stack);
}

function apiRows(template: Template): any[] {
    const rows: any[] = [];
    for (const resource of Object.values(template.findResources("Custom::AWS")) as any[]) {
        const item = JSON.parse(resource.Properties.Create ?? resource.Properties.Update).parameters
            ?.Item;
        if (item && "constraintId" in item && item.objectType.S === "api") rows.push(item);
    }
    return rows;
}

const routeCriteria = (row: any): any[] =>
    [...JSON.parse(row.criteriaOr.S), ...JSON.parse(row.criteriaAnd.S)].filter(
        (c: any) => c.field === "route__path"
    );
const permissions = (row: any): string[] =>
    JSON.parse(row.groupPermissions.S).map((p: any) => `${p.permissionType}:${p.permission}`);

function matches(operator: string, value: string, path: string): boolean {
    if (operator === "starts_with") return path.startsWith(value);
    if (operator === "ends_with") return path.endsWith(value);
    if (operator === "equals") return new RegExp(`^${value}$`).test(path);
    if (operator === "contains") return new RegExp(value).test(path);
    throw new Error(`unexpected operator ${operator}`);
}

/** A row matches when any OR criterion matches and every AND criterion matches. */
function rowMatches(row: any, path: string): boolean {
    const or = JSON.parse(row.criteriaOr.S).filter((c: any) => c.field === "route__path");
    const and = JSON.parse(row.criteriaAnd.S).filter((c: any) => c.field === "route__path");
    const orOk = or.length === 0 || or.some((c: any) => matches(c.operator, c.value, path));
    const andOk = and.every((c: any) => matches(c.operator, c.value, path));
    return (or.length > 0 || and.length > 0) && orOk && andOk;
}

describe("the seeded roles reach the queue status route", () => {
    test("admin: an allow row for GET matches it", () => {
        const rows = apiRows(synth("admin")).filter((r) => rowMatches(r, QUEUE_PATH));
        expect(rows.some((r) => permissions(r).includes("allow:GET"))).toBe(true);
        expect(rows.some((r) => permissions(r).some((p) => p.startsWith("deny:")))).toBe(false);
    });

    test("read-only: the GET allow row matches it and no deny row does", () => {
        const rows = apiRows(synth("ro"));
        const matching = rows.filter((r) => rowMatches(r, QUEUE_PATH));
        expect(matching.some((r) => permissions(r).includes("allow:GET"))).toBe(true);
        expect(matching.filter((r) => permissions(r).some((p) => p.startsWith("deny:")))).toEqual(
            []
        );
        // Control: the execution logs deny row exists and matches the logs route.
        const logs = rows.filter(
            (r) =>
                permissions(r).includes("deny:GET") &&
                rowMatches(r, "/workflows/executions/e1/logs")
        );
        expect(logs).toHaveLength(1);
        expect(routeCriteria(logs[0]).length).toBeGreaterThan(0);
    });
});
