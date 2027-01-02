/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * What the deploy seeds for the Asset Data Catalog, read back from the synthesized `Custom::AWS` seed
 * resources of the two auth-default constructs:
 *
 * - the `admin` role's api constraint matches every path (`contains .*`), so it covers every catalog
 *   route with no catalog row of its own, and the add-on adds no admin constraint (it has no object type);
 * - the `basicReadOnly` role's GET and POST api constraints carry the catalog criteria only while
 *   `app.addons.useAssetDataCatalog.enabled` is on, and the add-on adds no read-only constraint row.
 *
 * The backend test `tests/handlers/addon/assetDataCatalog/test_seeded_roles_data_catalog.py` evaluates
 * the same criteria with Casbin.
 */

import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import { Template } from "aws-cdk-lib/assertions";
import { DynamoDbAuthDefaultsAdminConstructStack } from "../../../lib/nestedStacks/auth/constructs/dynamodb-authdefaults-admin-construct";
import { DynamoDbAuthDefaultsROConstructStack } from "../../../lib/nestedStacks/auth/constructs/dynamodb-authdefaults-ro-construct";
import { newTestApp } from "../../support/testApp";

const STORAGE = {
    dynamo: {
        rolesStorageTable: { tableName: "dc-roles" },
        userRolesStorageTable: { tableName: "dc-user-roles" },
        constraintsStorageTable: { tableName: "dc-constraints" },
    },
} as any;

const seedConfig = (catalogEnabled: boolean, edhEnabled = false): any => ({
    app: {
        adminUserId: "dc-admin@example.com",
        authProvider: { useCognito: { enabled: false, useSaml: false, useOidc: false } },
        addons: {
            usePhysnaSync: { enabled: false },
            useEdhWorkstations: { enabled: edhEnabled, containers: { enabled: edhEnabled } },
            useAssetDataCatalog: { enabled: catalogEnabled },
        },
    },
});

let counter = 0;
function synth(kind: "admin" | "ro", catalogEnabled: boolean, edhEnabled = false): Template {
    const app = newTestApp();
    const stack = new cdk.Stack(
        app,
        `DcSeedStack${kind}${catalogEnabled ? "On" : "Off"}${edhEnabled ? "Edh" : ""}${counter++}`
    );
    const props = {
        customResourceRole: new iam.Role(stack, "CustomResourceRole", {
            assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
        }),
        lambdaCommonBaseLayer: undefined as any,
        storageResources: STORAGE,
        config: seedConfig(catalogEnabled, edhEnabled),
    };
    if (kind === "admin") {
        new DynamoDbAuthDefaultsAdminConstructStack(stack, "AuthDefaultsAdmin", props);
    } else {
        new DynamoDbAuthDefaultsROConstructStack(stack, "AuthDefaultsRO", props);
    }
    return Template.fromStack(stack);
}

/** The constraint rows the template seeds, by constraint id. */
function seededRows(template: Template): Map<string, any> {
    const rows = new Map<string, any>();
    for (const resource of Object.values(template.findResources("Custom::AWS")) as any[]) {
        const text = resource.Properties.Create ?? resource.Properties.Update;
        const item = JSON.parse(text).parameters?.Item;
        if (item && "constraintId" in item) rows.set(item.constraintId.S, item);
    }
    return rows;
}

const criteria = (row: any): any[] => [
    ...JSON.parse(row.criteriaOr.S),
    ...JSON.parse(row.criteriaAnd.S),
];
const permissions = (row: any): string[] =>
    JSON.parse(row.groupPermissions.S).map((p: any) => `${p.permissionType}:${p.permission}`);
/** The route criterion operators as the Casbin policy builder applies them to a request path. */
function matches(operator: string, value: string, path: string): boolean {
    if (operator === "starts_with") return path.startsWith(value);
    if (operator === "ends_with") return path.endsWith(value);
    if (operator === "equals") return new RegExp(`^${value}$`).test(path);
    if (operator === "contains") return new RegExp(value).test(path);
    throw new Error(`unexpected operator ${operator}`);
}
const catalogValues = (row: any): string[] =>
    criteria(row)
        .map((c: any) => c.value)
        .filter((v: string) => v.includes("/addon/data-catalog/"));

describe("the seeded roles and the Asset Data Catalog", () => {
    test("admin: the api row matches every path for every method, with the add-on on or off", () => {
        for (const on of [true, false]) {
            const rows = seededRows(synth("admin", on));
            const api = [...rows.values()].filter((r) => r.objectType.S === "api");
            const allPaths = api.filter((r) =>
                criteria(r).some(
                    (c: any) =>
                        c.field === "route__path" && c.operator === "contains" && c.value === ".*"
                )
            );
            expect(allPaths).toHaveLength(1);
            expect(permissions(allPaths[0]).sort()).toEqual(
                ["allow:DELETE", "allow:GET", "allow:POST", "allow:PUT"].sort()
            );
            // The add-on seeds no admin row of its own: the catalog has no object type.
            expect([...rows.keys()].filter((id) => /catalog/i.test(id))).toEqual([]);
        }
    });

    test("read-only: the GET and POST api rows carry the catalog criteria only with the add-on on", () => {
        const on = seededRows(synth("ro", true));
        const get = [...on.values()].find((r) => r.constraintId.S.includes("_allow_get_apis"));
        const post = [...on.values()].find((r) => r.constraintId.S.includes("_allow_post_apis"));
        expect(catalogValues(get)).toEqual(["/addon/data-catalog/"]);
        expect(catalogValues(post)).toEqual([
            "/addon/data-catalog/database/[^/]+/assets/[^/]+/queries",
            "/addon/data-catalog/database/[^/]+/queries",
            "/addon/data-catalog/queries/[^/]+/resolve",
        ]);
        expect(permissions(get)).toEqual(["allow:GET"]);
        expect(permissions(post)).toEqual(["allow:POST"]);

        const off = seededRows(synth("ro", false));
        for (const row of off.values()) expect(catalogValues(row)).toEqual([]);
        // Control: the GET row exists with the add-on off too.
        expect([...off.keys()].some((id) => id.includes("_allow_get_apis"))).toBe(true);
        // The add-on adds one constraint row (a catalog query's job, below) and criteria to the existing rows.
        const added = [...on.keys()].filter((id) => !off.has(id));
        expect(added).toEqual([
            "initial_basicro_allow_data_catalog_query_jobs#group#basicReadOnly",
        ]);
        expect([...off.keys()].filter((id) => !on.has(id))).toEqual([]);
    });

    test("read-only: a catalog query's job is seeded under a fixed id, so no seed row moves on any toggle", () => {
        // A catalog query is a core job: the role reads it with GET /jobs/{jobId}. The row is seeded apart from
        // the numbered list under a fixed id (wave 2, as the admin job constraint): turning the add-on on or off,
        // or another add-on (EDH) on or off, moves no numbered seed and never moves this one.
        const seeds = (template: Template): Map<string, string> => {
            const byId = new Map<string, string>();
            for (const [logicalId, resource] of Object.entries(
                template.findResources("Custom::AWS")
            ) as any[]) {
                const call = JSON.parse(resource.Properties.Create ?? resource.Properties.Update);
                const match = /_initializationbasicro_(.+)$/.exec(
                    call.physicalResourceId?.id ?? ""
                );
                const item = call.parameters?.Item;
                if (match && item?.constraintId) {
                    byId.set(match[1], `${logicalId} ${item.constraintId.S}`);
                }
            }
            return byId;
        };
        const JOBS = "initial_basicro_allow_data_catalog_query_jobs#group#basicReadOnly";
        const on = seeds(synth("ro", true));
        const off = seeds(synth("ro", false));
        const edh = seeds(synth("ro", true, true));
        const edhOff = seeds(synth("ro", false, true));
        expect(off.size).toBeGreaterThan(0);
        // The numbered seeds are the same with the catalog on or off, with EDH off and with EDH on.
        const numbered = (m: Map<string, string>) => [...m].filter(([key]) => /^\d+$/.test(key));
        expect(numbered(on)).toEqual(numbered(off));
        expect(numbered(edh)).toEqual(numbered(edhOff));
        expect(numbered(on).some(([, v]) => v.endsWith(JOBS))).toBe(false);
        // The query-jobs seed has the same fixed key and logical id whatever else is on.
        const fixed = on.get("dataCatalogQueryJobs_0");
        expect(fixed).toMatch(/CustomResourcedataCatalogQueryJobs0/);
        expect(fixed?.endsWith(JOBS)).toBe(true);
        expect(edh.get("dataCatalogQueryJobs_0")).toBe(fixed);
        expect(off.has("dataCatalogQueryJobs_0")).toBe(false);
        expect(edhOff.has("dataCatalogQueryJobs_0")).toBe(false);
        expect(on.size).toBe(off.size + 1);

        const row = seededRows(synth("ro", true)).get(
            "initial_basicro_allow_data_catalog_query_jobs#group#basicReadOnly"
        );
        expect(row.objectType.S).toBe("api");
        expect(permissions(row)).toEqual(["allow:GET"]);
        expect(criteria(row).map((c: any) => [c.operator, c.value])).toEqual([
            ["equals", "/jobs"],
            ["equals", "/jobs/[0-9A-HJKMNP-TV-Z]{26}"],
        ]);
    });

    test("read-only: no seeded row allows DELETE on a catalog path, so a query cannot be cancelled", () => {
        const rows = seededRows(synth("ro", true));
        const cancel = "/addon/data-catalog/queries/q1";
        const deleting = [...rows.values()].filter(
            (r) => r.objectType.S === "api" && permissions(r).includes("allow:DELETE")
        );
        // Control: a DELETE row exists (the API key self-service routes), and it names no catalog path.
        expect(deleting.length).toBeGreaterThan(0);
        for (const row of deleting) {
            for (const c of criteria(row).filter((c: any) => c.field === "route__path")) {
                expect(matches(c.operator, c.value, cancel)).toBe(false);
            }
        }
    });
});
