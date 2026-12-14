/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `UserRolesStorageTable` carries one GSI, `UserRolesByCreatedOnGSI` (allListPartition, userListKey),
 * which the user-role listing queries by name (backend/common/userRoleListing.py). It is the only
 * change to the table, which keeps the deploy inside CloudFormation's rule of one index change per
 * update on a table, and it is created in place on an existing table. The backend queries the index
 * by name, so a renamed or dropped index is a runtime `ValidationException` rather than a synth
 * error; the key schema and the ALL projection are pinned too, because the listing reads every
 * attribute of the row from the index.
 *
 * The Lambdas that read the table are granted its indexes by the table grant (`.../index/*`), in every
 * partition template and with the KMS CMK on or off, so the Query needs no extra statement.
 */

import { SEED_USER_LIST_KEY_TIME } from "../../lib/helper/seedCustomResource";
import {
    SynthResult,
    TemplateName,
    actionsOf,
    lambdaByHandler,
    resourcesOf,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const USER_ROLES_TABLE_ID = /UserRolesStorageTable/;

type KeyElement = { AttributeName: string; KeyType: string };
type Gsi = { IndexName: string; KeySchema: KeyElement[]; Projection: { ProjectionType: string } };

function userRolesTable(s: SynthResult) {
    const matches = s.where("AWS::DynamoDB::Table", (r) => USER_ROLES_TABLE_ID.test(r.logicalId));
    expect(matches).toHaveLength(1);
    return matches[0];
}

describe.each(TEMPLATES)("UserRolesStorageTable listing index (%s)", (name) => {
    const synth = () => synthTemplate(name);

    test("[control] the table keeps its userId/roleName key", () => {
        expect(userRolesTable(synth()).properties.KeySchema).toEqual([
            { AttributeName: "userId", KeyType: "HASH" },
            { AttributeName: "roleName", KeyType: "RANGE" },
        ]);
    });

    test("carries exactly one GSI, so a deploy makes one index change on the table", () => {
        const gsis = userRolesTable(synth()).properties.GlobalSecondaryIndexes as Gsi[];
        expect(gsis.map((g) => g.IndexName)).toEqual(["UserRolesByCreatedOnGSI"]);
    });

    test("keys on (allListPartition, userListKey) with an ALL projection", () => {
        const [gsi] = userRolesTable(synth()).properties.GlobalSecondaryIndexes as Gsi[];
        expect(gsi.KeySchema).toEqual([
            { AttributeName: "allListPartition", KeyType: "HASH" },
            { AttributeName: "userListKey", KeyType: "RANGE" },
        ]);
        expect(gsi.Projection).toEqual({ ProjectionType: "ALL" });
    });

    test("is on demand, so the index sets no throughput of its own", () => {
        const table = userRolesTable(synth());
        expect(table.properties.BillingMode).toBe("PAY_PER_REQUEST");
        const [gsi] = table.properties.GlobalSecondaryIndexes as Array<
            Gsi & { ProvisionedThroughput?: unknown }
        >;
        expect(gsi.ProvisionedThroughput).toBeUndefined();
    });

    test("the listing Lambda can Query the index", () => {
        const s = synth();
        const fn = lambdaByHandler(s, "handlers.userRoles.userRolesService.lambda_handler");
        const grantsIndexQuery = statementsOf(s, fn).some(
            (st) =>
                actionsOf(st).includes("dynamodb:Query") &&
                resourcesOf(st).some((r) => r.endsWith("/index/*"))
        );
        expect(grantsIndexQuery).toBe(true);
    });

    test("the seeded user-role rows carry the index keys, so a deploy keeps them listed", () => {
        const s = synth();
        const seeds = s
            .ofType("Custom::AWS")
            .map((r) => SynthResult.flatten(r.properties.Create))
            .filter(
                (c) =>
                    c.includes('"action":"putItem"') &&
                    c.includes('"object__type":{"S":"userRole"}')
            );
        expect(seeds).toHaveLength(2);
        for (const seed of seeds) {
            expect(seed).toContain('"allListPartition":{"S":"userRole"}');
            const userId = /"userId":\{"S":"([^"]+)"\}/.exec(seed)?.[1];
            expect(userId).toBeDefined();
            expect(seed).toContain(`"userListKey":{"S":"${SEED_USER_LIST_KEY_TIME}#${userId}"}`);
        }
    });

    test("a seeded row that already carries a listing key keeps it, so a re-run cannot split the user", () => {
        const s = synth();
        const seeds = s
            .ofType("Custom::AWS")
            .map((r) => SynthResult.flatten(r.properties.Create))
            .filter(
                (c) =>
                    c.includes('"action":"putItem"') &&
                    c.includes('"object__type":{"S":"userRole"}')
            );
        expect(seeds).toHaveLength(2);
        for (const seed of seeds) {
            expect(seed).toContain('"ConditionExpression":"attribute_not_exists(userListKey)"');
            expect(seed).toContain('"ignoreErrorCodesMatching":"ConditionalCheckFailedException"');
        }
    });
});
