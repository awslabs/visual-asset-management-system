/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The deploy-time seed writes the `admin` role of SYSTEM_USER and of `app.adminUserId` without reading the
 * user's other rows. Its listing key (`userListKey`, `<time>#<userId>`) therefore takes a time part that
 * never changes, `SEED_USER_LIST_KEY_TIME`: a seed run after a bump of `AUTH_DEFAULTS_SEED_TIMESTAMP` writes
 * the key the user's other rows already carry, and the user-role listing finds the seeded users by that
 * time part (backend `common/userRoleListing.py`) to move their rows onto one key.
 *
 * Pinned here:
 * - the value itself, so it cannot be moved with a bump;
 * - the backend carries the same value;
 * - a synth with a bumped `AUTH_DEFAULTS_SEED_TIMESTAMP` moves the seeded rows' `createdOn` and not their key.
 */

import * as fs from "fs";
import * as path from "path";
import { SynthResult, synthTemplate } from "../support/templateSynth";

const BUMPED = "2027-03-01T00:00:00.000Z";

jest.mock("../../lib/helper/seedCustomResource", () => ({
    ...jest.requireActual("../../lib/helper/seedCustomResource"),
    AUTH_DEFAULTS_SEED_TIMESTAMP: "2027-03-01T00:00:00.000Z",
}));

const { AUTH_DEFAULTS_SEED_TIMESTAMP, SEED_USER_LIST_KEY_TIME } = jest.requireActual(
    "../../lib/helper/seedCustomResource"
);

jest.setTimeout(900_000);

function userRoleSeeds(s: SynthResult): string[] {
    return s
        .ofType("Custom::AWS")
        .flatMap((r) => [
            SynthResult.flatten(r.properties.Create ?? ""),
            SynthResult.flatten(r.properties.Update ?? ""),
        ])
        .filter(
            (c) => c.includes('"action":"putItem"') && c.includes('"object__type":{"S":"userRole"}')
        );
}

describe("seeded user-role listing key", () => {
    test("its time part is fixed", () => {
        expect(SEED_USER_LIST_KEY_TIME).toBe("2026-12-03T00:00:00.000Z");
    });

    test("the backend listing uses the same time part", () => {
        const source = fs.readFileSync(
            path.join(__dirname, "../../../backend/backend/common/userRoleListing.py"),
            "utf8"
        );
        const match = /^SEED_USER_LIST_KEY_TIME = "([^"]+)"$/m.exec(source);
        expect(match?.[1]).toBe(SEED_USER_LIST_KEY_TIME);
    });

    test("a bumped seed timestamp moves createdOn and leaves the key", () => {
        // [control] the mock reaches the construct: the bumped value differs from the real one.
        expect(BUMPED).not.toBe(AUTH_DEFAULTS_SEED_TIMESTAMP);
        const seeds = userRoleSeeds(synthTemplate("commercial", { sharedCache: false }));
        // Create and Update of the SYSTEM_USER and app.adminUserId rows.
        expect(seeds).toHaveLength(4);
        for (const seed of seeds) {
            const userId = /"userId":\{"S":"([^"]+)"\}/.exec(seed)?.[1];
            expect(userId).toBeDefined();
            expect(seed).toContain(`"createdOn":{"S":"${BUMPED}"}`);
            expect(seed).toContain(`"userListKey":{"S":"${SEED_USER_LIST_KEY_TIME}#${userId}"}`);
            expect(seed).not.toContain(`"userListKey":{"S":"${BUMPED}#`);
        }
    });
});
