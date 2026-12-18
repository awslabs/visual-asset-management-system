/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { storageResources } from "../../storage/storageBuilder-nestedStack";

/**
 * The two Asset Data Catalog state tables are created by the core storage stack (a documented exception,
 * infra/CLAUDE.md "Add-on state tables in core"): they exist in every deployment, are retained, and keep the
 * catalog state across an add-on off and on. The storage stack owns the index names; they are re-exported here
 * for the add-on code and tests.
 */
export {
    CATALOGED_ASSETS_BY_DATABASE_INDEX,
    CATALOGED_ASSETS_INDEX,
    DEREGISTERED_ASSETS_INDEX,
} from "../../storage/storageBuilder-nestedStack";

/** The storage resources the add-on's functions and pipeline receive. The two tables are part of them. */
export type CatalogStorageResources = storageResources;
