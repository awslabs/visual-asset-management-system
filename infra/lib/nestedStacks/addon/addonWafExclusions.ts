/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as Config from "../../../config/config";
import { WafScopedRuleExclusion } from "../../constructs/wafv2-basic-construct";
import { buildAssetDataCatalogWafRuleExclusions } from "./assetDataCatalog/assetDataCatalogWafExclusions";
import { buildEdhWafRuleExclusions } from "./edhWorkstations/edhWafExclusions";

/**
 * Web ACL rule exclusions the enabled add-ons apply to both web ACLs, the regional one and, with
 * CloudFront, the CloudFront one (`buildWafStacks()` in `lib/cf-waf-stack.ts`): managed rules
 * relaxed under an add-on's own API route prefixes and re-blocked on every other path. Empty while
 * no enabled add-on needs one.
 */
export function addonWafRuleExclusions(config: Config.Config): WafScopedRuleExclusion[] {
    return [
        ...buildEdhWafRuleExclusions(config),
        ...buildAssetDataCatalogWafRuleExclusions(config),
    ];
}
