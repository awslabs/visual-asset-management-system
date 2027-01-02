/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { TriggerExclusionEntry } from "./triggerExclusions";
import { SYSTEM_GENAI_METADATA_WORKFLOW_ID } from "./systemPipelines";

/**
 * Add-on lane of the deploy-time trigger exclusions (see triggerExclusions.ts). An optional add-on that
 * keeps system workflows from firing on assets it handles adds an entry here, naming its own feature
 * switch, the system workflow ids and the capability ids. Upstream-owned; core ships no entry.
 */

/** The 3D and media preview thumbnail workflows (idOverrides of preview3dThumbnail-construct.ts). */
export const PREVIEW_3D_THUMBNAIL_WORKFLOW_ID = "preview-3d-thumbnail";
export const PREVIEW_MEDIA_THUMBNAIL_WORKFLOW_ID = "preview-media-thumbnail";

export const ADDON_TRIGGER_EXCLUSIONS: TriggerExclusionEntry[] = [
    // Asset Data Catalog: an asset the catalog handles (capability dataCatalogued) is a dataset, often a stream of
    // many small tabular or log files. The GenAI metadata pipeline and the two preview thumbnail pipelines would run
    // once per uploaded file on it (a 2026-12-17 load test: a Bedrock call and about ten core invocations per file), so
    // their upload triggers skip such an asset while the add-on is on. A manual run of these workflows still works.
    {
        featureSwitch: "app.addons.useAssetDataCatalog.enabled",
        workflowIds: [
            SYSTEM_GENAI_METADATA_WORKFLOW_ID,
            PREVIEW_3D_THUMBNAIL_WORKFLOW_ID,
            PREVIEW_MEDIA_THUMBNAIL_WORKFLOW_ID,
        ],
        capabilityIds: ["dataCatalogued"],
    },
];
