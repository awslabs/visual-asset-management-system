/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The seeded `basicReadOnly` role reaches the Transfers page (`/transfers`, a web route) exactly
 * when the upload sessions feature is on, as the shipped read-only permission templates do. The
 * route is absent with `app.uploadSessions.enabled: false`, the same switch that hides the page.
 * The role gets no `/uploads/sessions` API grant: a read-only user has no uploads to list.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import { Template } from "aws-cdk-lib/assertions";
import { DynamoDbAuthDefaultsROConstructStack } from "../../lib/nestedStacks/auth/constructs/dynamodb-authdefaults-ro-construct";
import { newTestApp } from "../support/testApp";

const STORAGE = {
    dynamo: {
        rolesStorageTable: { tableName: "tr-roles" },
        userRolesStorageTable: { tableName: "tr-user-roles" },
        constraintsStorageTable: { tableName: "tr-constraints" },
    },
} as any;

function synth(uploadSessions: any, name: string): any[] {
    const app = newTestApp();
    const stack = new cdk.Stack(app, name);
    new DynamoDbAuthDefaultsROConstructStack(stack, "AuthDefaultsRO", {
        customResourceRole: new iam.Role(stack, "CustomResourceRole", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        }),
        lambdaCommonBaseLayer: undefined as any,
        storageResources: STORAGE,
        config: {
            app: {
                adminUserId: "tr-admin@example.com",
                authProvider: { useCognito: { enabled: false, useSaml: false, useOidc: false } },
                addons: {
                    usePhysnaSync: { enabled: false },
                    useEdhWorkstations: { enabled: false },
                },
                ...(uploadSessions === undefined ? {} : { uploadSessions }),
            },
        } as any,
    });
    const template = Template.fromStack(stack);
    return Object.values(template.findResources("Custom::AWS")).map((r: any) =>
        JSON.parse(r.Properties.Create ?? r.Properties.Update)
    );
}

const webPathValues = (payloads: any[]): string[] => {
    const row =
        payloads
            .map((p) => p.parameters?.Item)
            .find((i) => i?.constraintId?.S === "initial_basicro_allow_web_paths_get") ??
        payloads
            .map((p) => p.parameters?.Item)
            .find((i) => String(i?.constraintId?.S ?? "").includes("allow_web_paths_get"));
    if (!row) throw new Error("web paths constraint not found");
    return JSON.parse(row.criteriaOr.S).map((c: any) => c.value);
};

const apiValues = (payloads: any[]): string[] =>
    payloads
        .map((p) => p.parameters?.Item)
        .filter((i) => i && "constraintId" in i && String(i.constraintId.S).includes("api"))
        .flatMap((i) => [...JSON.parse(i.criteriaOr.S), ...JSON.parse(i.criteriaAnd.S)])
        .map((c: any) => c.value);

describe("seeded read-only role and the Transfers web route", () => {
    test("control: the long-standing web routes are present", () => {
        expect(webPathValues(synth({ enabled: true }, "TrControl"))).toEqual(
            expect.arrayContaining(["/assets", "/databases", "/search"])
        );
    });

    test("/transfers is seeded with uploadSessions enabled", () => {
        expect(webPathValues(synth({ enabled: true }, "TrOn"))).toContain("/transfers");
    });

    test("/transfers is seeded when the block is absent (the default is on)", () => {
        expect(webPathValues(synth(undefined, "TrAbsent"))).toContain("/transfers");
    });

    test("/transfers is not seeded with uploadSessions disabled", () => {
        expect(webPathValues(synth({ enabled: false }, "TrOff"))).not.toContain("/transfers");
    });

    test("the role has no upload session API grant", () => {
        expect(
            apiValues(synth({ enabled: true }, "TrApi")).some((v) => /uploads\/sessions/.test(v))
        ).toBe(false);
    });
});
