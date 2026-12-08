/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Identifiers of the system pipelines and workflows the add-ons register. The add-on stacks override
 * the bundle ids with these, and every add-on Lambda builder that launches or filters on such a
 * workflow imports them; the core ids are in systemPipelines.ts.
 */

export { SYSTEM_WORKFLOW_DATABASE_ID } from "./systemPipelines";

/** The Asset Data Catalog pipeline and workflow. */
export const SYSTEM_ASSET_DATA_CATALOG_CATALOG_PIPELINE_ID = "system-asset-data-catalog";
export const SYSTEM_ASSET_DATA_CATALOG_CATALOG_WORKFLOW_ID = "system-asset-data-catalog";
export const SYSTEM_ASSET_DATA_CATALOG_CATALOG_TEMPLATE_ID = "system-asset-data-catalog-default";
