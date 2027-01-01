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
 * A catalog query is a core job (kind `addon.assetDataCatalog.query`): its JSON query arrives in the body of
 * `POST /jobs`, and its literals are caller text, so a literal that looks like SQL is ordinary data in a body. The query compiler never concatenates a literal into SQL as written: every
 * literal is rendered, quoted and escaped as one Athena execution parameter, and each compiled statement is
 * re-read and checked against the request before it runs. The SQL injection managed rule group looks at the
 * body for the shape of an injection and cannot tell a quoted literal from an attack, so an operator who
 * adds `AWSManagedRulesSQLiRuleSet` in block mode would block valid queries.
 * The two body rules, `SQLi_BODY` and `SQLiExtendedPatterns_BODY`, are therefore relaxed under `/jobs` (the job
 * create route, which every job kind shares; each kind validates its params with its own model, and no other kind
 * builds SQL) and under the catalog's database routes (`/addon/data-catalog/database`, whose bodies carry file
 * paths), and re-blocked on every other path, including the query routes under `/addon/data-catalog/queries`
 * (results and file resolution), which take no caller literal. The group's other rules (query arguments, header, cookie, URI path) keep their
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
    return [
        {
            managedRuleGroupName: "AWSManagedRulesSQLiRuleSet",
            rules: [
                { name: "SQLi_BODY", label: labels.SQLi_BODY },
                { name: "SQLiExtendedPatterns_BODY", label: labels.SQLiExtendedPatterns_BODY },
            ],
            uriPathPrefixes: [
                `/${Config.API_GATEWAY_STAGE_NAME}/jobs`,
                `/${Config.API_GATEWAY_STAGE_NAME}/addon/data-catalog/database`,
            ],
            reapplyRuleName: "AssetDataCatalogSqliBodyReblock",
        },
    ];
}
