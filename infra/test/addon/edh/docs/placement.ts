/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Where the core documentation may name the EDH Workstations add-on's internals. The add-on's pages
 * are the seven in `docs/developer/addon/edh-workstations/`; a core page names the identifiers below only in
 * a registry that lists every add-on or on a page a documentation rule requires them on.
 * infra/test/docs/coreDocsAddonPlacement.test.ts applies this descriptor to every core page.
 */

import type { AddonDocsAllowance } from "../../../docs/support/addonDocsPlacement";

export const addon = "EDH Workstations";

export const pageDir = "developer/addon/edh-workstations";

export const identifiers: RegExp[] = [
    // API routes and source paths: /addon/edh/..., handlers/addon/edh/, web/src/addons/edh/.
    /\baddons?\/edh\b/,
    /\bbackendAddons\/edh\b/,
    // Configuration keys, object types, constraint fields, tables, functions and stack outputs.
    /\buseEdhWorkstations\b/,
    /\bedh[A-Z]\w*/,
    /\bEdh[A-Z]\w*/,
    /\bEDH_[A-Z_]+/,
    /\bedh_\w+|\w_edh_\w*/,
    /\baddon_edhWorkstations\w*/,
    // Session keys and secrets.
    /temporary-session-edh/,
    /\bedh-session\b/,
    // Web pages and their navigation.
    /#\/edh\//,
    /Workstation Admin|Virtual Workstations|Admin - Workstations|My Workstations/,
    // Permission templates.
    /\bedh-(admin|user)\.json\b/,
    // CLI command groups.
    /\bvamscli edh\b/,
    /\bedh (workstation|catalog|admin|container)\b/,
    // Links into the add-on's pages.
    /\bedh-workstations\//,
    // The add-on's name in prose: how it works, network, security and troubleshooting belong on its
    // own pages, so a core page names it only where an allowance below says it may.
    /\bEDH Workstations\b/,
];

export const allowed: AddonDocsAllowance[] = [
    {
        page: "developer/addons-overview.md",
        sections: ["## Current add-ons"],
        reason: "Registry: the add-on's row in the table of add-ons.",
    },
    {
        page: "additional/partner-integrations.md",
        sections: ["### Cloud Workstations"],
        reason: "Registry: the add-on's partner integration entry.",
    },
    {
        page: "cli/command-reference.md",
        sections: ["## Command Groups"],
        reason: "Registry: the row of the add-on's CLI command groups.",
    },
    {
        page: "api/addon.md",
        sections: ["## EDH Workstations add-on"],
        reason: "Rule-mandated: every add-on route is documented on the add-on API reference page.",
    },
    {
        page: "concepts/permissions-model.md",
        sections: ["#### EDH Workstations routes"],
        reason: "Registry: the permission model's route tables give every registered route's Tier 2 check, add-on routes included.",
    },
    {
        page: "deployment/configuration-reference.md",
        sections: [
            "### EDH Workstations (`app.addons.useEdhWorkstations`)",
            "#### Restricted-partition constraints",
            "#### Subnet Requirements",
            "### AWS GovCloud deployment",
        ],
        reason: "Rule-mandated: the add-on's configuration section, and the partition, subnet and VPC rows its validation drives.",
    },
    {
        page: "additional/notices.md",
        sections: ["### EDH Workstations Add-on Notice"],
        reason: "Rule-mandated: the third-party notice for the software the add-on's recipes install.",
    },
    {
        page: "additional/revisions.md",
        sections: ["## Revision History", "### 2.7.0"],
        reason: "Rule-mandated: the release notes, and the revision index row, of the release that ships the add-on.",
    },
    {
        page: "additional/partner-integrations.md",
        sections: ["## Integration Architecture"],
        reason: "Registry: the integration diagram draws every partner integration.",
    },
    {
        page: "overview/features.md",
        reason: "Registry: the feature catalog enumerates every add-on.",
    },
    {
        page: "overview/solution-overview.md",
        reason: "Registry: the solution overview enumerates every add-on and integration.",
    },
    {
        page: "overview/benefits.md",
        reason: "Registry: the benefits page enumerates every add-on.",
    },
    {
        page: "overview/use-cases.md",
        reason: "Registry: the use-case page enumerates the features, add-ons included, each use case draws on.",
    },
    {
        page: "index.mdx",
        reason: "Registry: the landing page's capability table enumerates every add-on.",
    },
    {
        page: "architecture/overview.md",
        sections: ["## CDK Stack Organization"],
        reason: "Registry: the stack diagram mirrors the nested stacks the code builds.",
    },
    {
        page: "deployment/configuration-reference.md",
        sections: ["## VPC (`app.useGlobalVpc`)"],
        reason: "Registry: the list of features that require the global VPC, which getConfig() enforces.",
    },
    {
        page: "deployment/plan-your-deployment.md",
        sections: ["### VPC configuration"],
        reason: "Registry: the list of features that require the global VPC, which getConfig() enforces.",
    },
    {
        page: "mcp/mcp-server.md",
        sections: ["## Tools", "### Tool sets"],
        reason: "Registry: the tool count and the tool-set table cover every tool the server registers, the add-on's included.",
    },
    {
        page: "mcp/remote-mcp-server.md",
        sections: ["### Tool sets"],
        reason: "Registry: the tool-set table covers every set the server offers, the add-on's included.",
    },
    {
        page: "developer/setup.md",
        sections: ["#### Published packages: VamsCLI and VamsMCP"],
        reason: "Pointer: the VamsCLI lock export is installed by the add-on's AMI recipes, whose page the section links.",
    },
    {
        page: "developer/external-integrations/isaacsim-connector.md",
        sections: ["## Related Pages"],
        reason: "Pointer: the add-on's desktop image ships the connector; the connector page links the add-on page.",
    },
];
