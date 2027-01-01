/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import type { JobKindDeployment } from "./jobKinds";

/**
 * Fork extension point. Upstream VAMS ships this file empty and does not modify it, so edits here do
 * not conflict on upgrade.
 *
 * The deploy side of the job kinds a fork registers in `backend/backend/custom/customJobKinds.py`
 * (ids `custom.<Name>`): one entry per kind, with the IAM grants and environment its `jobsService`
 * function needs. See `jobKinds.ts`.
 */
export const CUSTOM_JOB_KIND_DEPLOYMENTS: ReadonlyArray<JobKindDeployment> = [];
