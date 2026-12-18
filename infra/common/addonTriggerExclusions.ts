/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { TriggerExclusionEntry } from "./triggerExclusions";

/**
 * Add-on lane of the deploy-time trigger exclusions (see triggerExclusions.ts). An optional add-on that
 * keeps system workflows from firing on assets it handles adds an entry here, naming its own feature
 * switch, the system workflow ids and the capability ids. Upstream-owned; core ships no entry.
 */
export const ADDON_TRIGGER_EXCLUSIONS: TriggerExclusionEntry[] = [];
