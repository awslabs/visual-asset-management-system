/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { TriggerExclusionEntry } from "./triggerExclusions";

/**
 * Fork extension point. Upstream VAMS ships this file empty and does not modify it, so edits here do not
 * conflict on upgrade.
 *
 * Custom lane of the deploy-time trigger exclusions (see triggerExclusions.ts): entries naming a feature
 * switch of the fork's configuration, the system workflow ids and the capability ids.
 */
export const CUSTOM_TRIGGER_EXCLUSIONS: TriggerExclusionEntry[] = [];
