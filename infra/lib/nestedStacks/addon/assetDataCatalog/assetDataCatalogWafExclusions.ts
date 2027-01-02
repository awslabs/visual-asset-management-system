/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as Config from "../../../../config/config";
import {
    AWS_MANAGED_RULE_LABELS,
    WafScopedRuleExclusion,
} from "../../../constructs/wafv2-basic-construct";

/**
 * Web ACL rule exclusion for the Asset Data Catalog add-on, applied to both web ACLs: the regional one on
 * the API stage and, with CloudFront, the CloudFront one, which evaluates a request to
 * `<distribution>/api/*` first on the same path.
 *
 * The query start routes take a JSON query whose literals are caller text, so a literal that looks like SQL is
 * ordinary data in a body. A catalog query is a core job (kind `addon.assetDataCatalog.query`); it starts on the
 * add-on's two query routes, which the core jobs service serves as the kind's create routes, and not on
 * `POST /jobs`, so that the exemption stays on this prefix and every other job create keeps the rules. The query compiler never concatenates a literal into SQL as written: every
 * literal is rendered, quoted and escaped as one Athena execution parameter, and each compiled statement is
 * re-read and checked against the request before it runs. The SQL injection managed rule group looks at the
 * body for the shape of an injection and cannot tell a quoted literal from an attack, so an operator who
 * adds `AWSManagedRulesSQLiRuleSet` in block mode would block valid queries.
 * The two body rules, `SQLi_BODY` and `SQLiExtendedPatterns_BODY`, are therefore relaxed on the two
 * routes that start a query, `POST /addon/data-catalog/database/{databaseId}/queries` and
 * `POST /addon/data-catalog/database/{databaseId}/assets/{assetId}/queries`, matched as route shapes (the
 * method and the whole path, as received and after decoding and normalization), and re-blocked on every
 * other path. That includes the other catalog routes: reprocess (one validated file key), the status and
 * schema reads, and the query routes under `/addon/data-catalog/queries` (results and file resolution),
 * and the core `/jobs` routes (a query job's status and cancel), whose bodies and
 * query strings hold no caller literal. File resolution takes only an opaque paging
 * token and a page size. The group's other rules (query arguments, header, cookie, URI path) keep their
 * action everywhere.
 *
 * The shipped policy carries no SQL injection group, so the exclusion changes nothing there: the web ACLs
 * synthesize exactly as without the add-on. No `unrelaxedRules` are named: the shipped policy already counts
 * `SizeRestrictions_BODY`, so the 64 KB query body is not blocked by another rule of the groups the policy
 * runs. None while the add-on is off.
 */
export function buildAssetDataCatalogWafRuleExclusions(
    config: Config.Config
): WafScopedRuleExclusion[] {
    if (!config.app.addons?.useAssetDataCatalog?.enabled) {
        return [];
    }
    const labels = AWS_MANAGED_RULE_LABELS.AWSManagedRulesSQLiRuleSet;
    const stage = Config.API_GATEWAY_STAGE_NAME;
    return [
        {
            managedRuleGroupName: "AWSManagedRulesSQLiRuleSet",
            rules: [
                { name: "SQLi_BODY", label: labels.SQLi_BODY },
                { name: "SQLiExtendedPatterns_BODY", label: labels.SQLiExtendedPatterns_BODY },
            ],
            uriPathPrefixes: [],
            routes: [
                {
                    method: "POST",
                    segments: [stage, "addon", "data-catalog", "database", "*", "queries"],
                },
                {
                    method: "POST",
                    segments: [
                        stage,
                        "addon",
                        "data-catalog",
                        "database",
                        "*",
                        "assets",
                        "*",
                        "queries",
                    ],
                },
            ],
            reapplyRuleName: "AssetDataCatalogSqliBodyReblock",
        },
    ];
}
