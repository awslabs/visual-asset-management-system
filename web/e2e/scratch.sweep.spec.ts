/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Removes the scratch databases (`e2e-<token>`, see `support/scratchData.ts`) that a killed or
 * interrupted run left behind. Opt-in: it deletes data, so it runs only with `E2E_SWEEP_SCRATCH=1`, and
 * only removes databases whose name token says they were created more than an hour ago, so a run in
 * progress elsewhere is not touched. It fails when one could not be removed.
 */

import { apiOf, expect, sweepScratchDatabases, test } from "./support/scratchData";

test("removes scratch databases older than an hour", async ({ page }) => {
    test.skip(process.env.E2E_SWEEP_SCRATCH !== "1", "Set E2E_SWEEP_SCRATCH=1 to remove leftovers");
    const api = await apiOf(page);
    test.skip(!api, "No API context for the signed-in user");
    const left = await sweepScratchDatabases(api!, 60 * 60 * 1000);
    expect(left, left.join("; ")).toHaveLength(0);
});
