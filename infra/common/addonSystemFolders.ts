/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The system-owned folder names the add-ons write under inside an asset, as the CDK grants name them.
 *
 * The backend registers the same names in its add-on lane (`backend/backend/common/addonConstants.py`,
 * `ADDON_SYSTEM_OWNED_FOLDERS`), and core refuses every user write to a key with one of them as a path segment at
 * any depth (`common/systemFolders.py`), so an IAM pattern limited to such a folder reaches no user folder.
 * `backend/tests/handlers/addon/assetDataCatalog/test_catalog_folder_registration.py` compares the copies.
 */

/** Asset Data Catalog: each asset's catalog (schema, tables, ROS 2 job outputs). */
export const CATALOG_FOLDER_NAME = ".vams-catalog";
