/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Where the core documentation may name the Asset Data Catalog add-on's internals. The add-on's pages are
 * those in `docs/developer/addon/asset-data-catalog/`; a core page names the identifiers below only in a
 * registry that lists every add-on or on a page a documentation rule requires them on.
 * infra/test/docs/coreDocsAddonPlacement.test.ts applies this descriptor to every core page.
 */

import type { AddonDocsAllowance } from "../../../docs/support/addonDocsPlacement";

export const addon = "Asset Data Catalog";

export const pageDir = "developer/addon/asset-data-catalog";

export const identifiers: RegExp[] = [
    // API routes: /addon/data-catalog/...
    /\baddons?\/data-catalog\b/,
    // Source paths: handlers/addon/assetDataCatalog/, nestedStacks/addon/assetDataCatalog/, web/src/addons/assetDataCatalog/.
    /\baddons?\/assetDataCatalog\b/,
    // Configuration key and feature switch.
    /\buseAssetDataCatalog\b/,
    /\bASSET_DATA_CATALOG_ADDON\b/,
    // Functions and audit actions: assetDataCatalogFileSync, assetDataCatalogLaunch, ...
    /\bassetDataCatalog[A-Z]\w*/,
    // Tables and Glue databases.
    /\bAssetDataCatalog(State|Query)StorageTable\b/,
    /\bvams_data_catalog_/,
    // The catalog system pipeline and its trigger value.
    /\bsystem-asset-data-catalog\b/,
    /\bSystem-AssetDataCatalog\b/,
    // CLI command group.
    /\bvamscli data-catalog\b/,
    // Permission templates: asset-data-catalog-readonly.json, asset-data-catalog-user.json.
    /\basset-data-catalog-[a-z-]+\.json\b/,
    // Links into the add-on's pages (/\basset-data-catalog\//) join with the registry row, which holds the
    // first such link.
];

// Two core pages carry rule-mandated allowances for the add-on tables (below). The registry row in developer/addons-overview.md (section
// "## Current add-ons") is added with the PR that ships the add-on, together with its allowance:
// { page: "developer/addons-overview.md", sections: ["## Current add-ons"], reason: "Registry: the add-on's row in the table of add-ons." }.
export const allowed: AddonDocsAllowance[] = [
    {
        page: "architecture/aws-resources.md",
        sections: ["### Asset Data Catalog Tables (core storage)"],
        reason: "Rule-mandated: the two add-on state tables the core storage stack creates (documented exception), listed with every DynamoDB table.",
    },
    {
        page: "deployment/uninstall.md",
        sections: ["## Step 3: Delete DynamoDB tables"],
        reason: "Rule-mandated: the retained add-on tables a teardown deletes, named where the page deletes DynamoDB tables.",
    },
    {
        page: "deployment/configuration-reference.md",
        sections: [
            "### Asset Data Catalog (`app.addons.useAssetDataCatalog`)",
            "#### Subnet Requirements",
            "### AWS GovCloud deployment",
        ],
        reason: "Rule-mandated: the add-on's configuration section, and the subnet and VPC rows its validation drives.",
    },
    {
        page: "api/addon.md",
        sections: ["## Asset Data Catalog add-on"],
        reason: "Rule-mandated: every add-on route is documented on the add-on API reference page.",
    },
    {
        page: "concepts/permissions-model.md",
        sections: ["#### Asset Data Catalog routes"],
        reason: "Registry: the permission model's route tables give every registered route's Tier 2 check, add-on routes included.",
    },
    {
        page: "pipelines/system-pipelines.md",
        sections: ["## Shipped system pipelines"],
        reason: "Registry: the catalog pipeline's row in the table of shipped system pipelines.",
    },
    {
        page: "concepts/viewers.md",
        sections: ["## Add-on viewers"],
        reason: "Registry: the add-on's rows in the table of add-on viewers.",
    },
    {
        page: "developer/viewer-plugins.md",
        sections: ["### Available Feature Flags"],
        reason: "Registry: the add-on's row in the table of viewer feature flags.",
    },
];
