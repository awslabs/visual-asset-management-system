/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The add-on lane of pipeline job tag values.
 *
 * The core list (`VAMS_PIPELINE_TAG_VALUES`, `lib/nestedStacks/pipelines/constructs/pipelineJobTags.ts`)
 * names no add-on. A pipeline that an add-on's stack builds takes its `vams:pipeline` value from this
 * list instead; `pipelineJobTags(config, value)` accepts either lane. Each value is stable (a later
 * release matches IAM conditions on it) and is also a valid Kubernetes label value: letters and digits
 * only, at most 63 characters, so it holds no hyphen. `pipelineJobTags.test.ts` pins that the two lanes
 * are disjoint.
 */
export const ADDON_PIPELINE_TAG_VALUES = {
    assetDataCatalog: "assetDataCatalog",
} as const;
