/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Removes the scratch databases that a killed or interrupted run left behind. A database is selected
 * only when it is one the `scratch` fixture (`support/scratchData.ts`) made: a name of the exact shape
 * `e2e-scr-<time><random>` AND the fixture's own description, with a creation time from the name that
 * is more than an hour old (so a run in progress elsewhere is not touched) and not before 2025 or in
 * the future. A database with any other name or description, `e2e-database` or `e2e-fixtures` among
 * them, is never selected.
 *
 * The selection case runs everywhere and calls nothing. The sweep deletes data, so it runs only with
 * `E2E_SWEEP_SCRATCH=1`; it lists what it would remove first (a dry run) and fails when one database
 * could not be removed.
 */

import {
    apiOf,
    expect,
    isSweepableScratchDatabase,
    scratchDatabaseId,
    SCRATCH_DB_DESCRIPTION,
    sweepScratchDatabases,
    test,
} from "./support/scratchData";

const HOUR = 60 * 60 * 1000;

test("selects only databases the scratch fixture made, and only old ones", () => {
    const now = Date.now();
    const old = scratchDatabaseId(now - 2 * HOUR);
    const fresh = scratchDatabaseId(now - 5 * 60 * 1000);
    const ours = (databaseId: string) => ({ databaseId, description: SCRATCH_DB_DESCRIPTION });
    expect(isSweepableScratchDatabase(ours(old), now, HOUR)).toBe(true);
    expect(isSweepableScratchDatabase(ours(fresh), now, HOUR), "a run in progress").toBe(false);

    const notOurs = [
        // Names an admin may well use, with the scratch description or without it.
        ours("e2e-database"),
        ours("e2e-fixtures"),
        ours("e2e-testdata1"),
        { databaseId: "e2e-database", description: "Team test data" },
        { databaseId: "e2e-fixtures", description: "Shared fixtures" },
        // The older `e2e-<token>` shape, and the scratch shape with another description.
        ours(`e2e-${old.slice("e2e-scr-".length)}`),
        { databaseId: old, description: "Somebody's own database" },
        { databaseId: old },
        // Scratch shape with a time before 2025 or in the future.
        ours(scratchDatabaseId(Date.UTC(2024, 11, 31))),
        ours(scratchDatabaseId(now + 2 * HOUR)),
        // Near misses on the name.
        ours(`${old}x`),
        ours(old.toUpperCase()),
        ours(`x${old}`),
    ];
    for (const db of notOurs) {
        expect(isSweepableScratchDatabase(db, now, HOUR), JSON.stringify(db)).toBe(false);
    }
});

test("removes scratch databases older than an hour", async ({ page }) => {
    test.skip(process.env.E2E_SWEEP_SCRATCH !== "1", "Set E2E_SWEEP_SCRATCH=1 to remove leftovers");
    const api = await apiOf(page);
    test.skip(!api, "No API context for the signed-in user");
    const planned = await sweepScratchDatabases(api!, HOUR, { dryRun: true });
    for (const id of planned) expect(id).toMatch(/^e2e-scr-[0-9a-z]{12}$/);
    test.info().annotations.push({ type: "sweep", description: planned.join(", ") || "none" });
    const left = await sweepScratchDatabases(api!, HOUR);
    expect(left, left.join("; ")).toHaveLength(0);
});
