/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { JobKindDeployment } from "./jobKinds";

/**
 * The deploy side of the job kinds of the optional add-ons (see `jobKinds.ts`). One entry per kind the
 * backend lists in `common/addonJobKinds.py`, with ids `addon.<Name>`. The entry's `grant` tests the
 * add-on's own switch first, because `jobsService` is built in every deployment. Shipped empty.
 */
export const ADDON_JOB_KIND_DEPLOYMENTS: ReadonlyArray<JobKindDeployment> = [];
