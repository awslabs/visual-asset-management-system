/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog rows of the basic read-only role: one GET criterion for the add-on's route
 * prefix and three anchored POST criteria for the query-read routes, each present only while the add-on
 * is on, and equal to the criteria of the shipped `asset-data-catalog-readonly.json` template.
 */

import * as fs from "fs";
import * as path from "path";
import * as Config from "../../../config/config";
import {
    addonReadOnlyApiPostRouteCriteria,
    addonReadOnlyApiRouteCriteria,
} from "../../../lib/nestedStacks/addon/addonDefaultRoutes";
import { ALL_TEMPLATES, buildTemplateConfig } from "../../support/templateSynth";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";
import { enableRouteContributingAddons } from "../support/addonTestHooks";

const TEMPLATES_DIR = path.join(
    __dirname,
    "..",
    "..",
    "..",
    "..",
    "documentation",
    "permissionsTemplates"
);
const template = (name: string): any =>
    JSON.parse(fs.readFileSync(path.join(TEMPLATES_DIR, name), "utf8"));

const ids = (criteria: any[]) => criteria.map((c) => c.M.id.S);
const pairs = (criteria: any[]) => criteria.map((c) => [c.M.operator.S, c.M.value.S]);
const templateAddonPairs = (name: string, suffix: string) =>
    template(name)
        .constraints.find((c: any) => c.name.endsWith(suffix))
        .criteriaOr.filter((c: any) => c.value.startsWith("/addon/") || c.value.startsWith("/jobs"))
        .map((c: any) => [c.operator, c.value]);

const config = (mutate: (c: any) => void): Config.Config =>
    buildTemplateConfig("commercial", mutate);

describe("the read-only seed rows of the Asset Data Catalog add-on", () => {
    test("with the add-on alone on: two GET rows and two POST rows, in order", () => {
        // A catalog query is a core job: GET reads it (GET /jobs/{jobId}), POST starts it (POST /jobs).
        const c = config(enableAssetDataCatalog);
        expect(ids(addonReadOnlyApiRouteCriteria(c, "role"))).toEqual([
            "20_role_api_paths",
            "21_role_api_paths",
        ]);
        expect(ids(addonReadOnlyApiPostRouteCriteria(c, "role"))).toEqual([
            "18_role_api_paths_post",
            "20_role_api_paths_post",
        ]);
    });

    test("with every route-contributing add-on on: the GET ids keep their order and stay unique", () => {
        const c = config(enableRouteContributingAddons);
        const get = ids(addonReadOnlyApiRouteCriteria(c, "role"));
        expect(get).toEqual([
            "16_role_api_paths",
            "17_role_api_paths",
            "18_role_api_paths",
            "19_role_api_paths",
            "20_role_api_paths",
            "21_role_api_paths",
        ]);
        const post = ids(addonReadOnlyApiPostRouteCriteria(c, "role"));
        expect(new Set(post).size).toBe(post.length);
    });

    test("no POST row is a prefix or a suffix match", () => {
        const c = config(enableAssetDataCatalog);
        for (const op of pairs(addonReadOnlyApiPostRouteCriteria(c, "role")).map((p) => p[0])) {
            expect(["starts_with", "ends_with"]).not.toContain(op);
        }
    });

    test("the rows equal the criteria of the readonly template", () => {
        const c = config(enableAssetDataCatalog);
        const get = pairs(addonReadOnlyApiRouteCriteria(c, "role"));
        expect(get).toEqual([
            ["starts_with", "/addon/data-catalog/"],
            ["equals", "/jobs/[^/]+"],
        ]);
        for (const name of ["asset-data-catalog-readonly.json", "asset-data-catalog-user.json"]) {
            expect(templateAddonPairs(name, "-data-catalog-api-routes-get")).toEqual(get);
        }
        expect(pairs(addonReadOnlyApiPostRouteCriteria(c, "role"))).toEqual(
            templateAddonPairs("asset-data-catalog-readonly.json", "-data-catalog-api-routes-post")
        );
    });

    test.each(ALL_TEMPLATES)(
        "%s with the add-on off: no row names a data catalog route",
        (name) => {
            const c = buildTemplateConfig(name, (x: any) => {
                x.app.addons.useAssetDataCatalog.enabled = false;
            });
            const all = [
                ...addonReadOnlyApiRouteCriteria(c, "role"),
                ...addonReadOnlyApiPostRouteCriteria(c, "role"),
            ];
            // Control: the hooks still return the rows of an enabled add-on.
            expect(
                addonReadOnlyApiRouteCriteria(
                    buildTemplateConfig(name, enableAssetDataCatalog),
                    "role"
                )
            ).not.toEqual([]);
            expect(JSON.stringify(all)).not.toContain("/addon/data-catalog");
        }
    );
});
