/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #915: the deploy-time seeds of the default roles, constraints and system users carried the synth time,
 * so the template changed on every synth and every deploy ran every seed again, writing the defaults over
 * what an administrator had changed.
 *
 * Two guards:
 * - two synths of the same source at different times emit identical seed resources;
 * - a SHA-256 of the seeded content is pinned together with `AUTH_DEFAULTS_SEED_TIMESTAMP`. A change to a
 *   shipped default changes the hash and fails here until the hash and the timestamp are both updated,
 *   and the new timestamp is what makes the deployment write the changed default (and only then).
 */

import * as crypto from "crypto";
import { AUTH_DEFAULTS_SEED_TIMESTAMP } from "../../lib/helper/seedCustomResource";
import { SynthResult, TemplateName, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

/** Only the clock is faked: the synth needs every timer. */
const ONLY_DATE = [
    "hrtime",
    "nextTick",
    "performance",
    "queueMicrotask",
    "requestAnimationFrame",
    "cancelAnimationFrame",
    "requestIdleCallback",
    "cancelIdleCallback",
    "setImmediate",
    "clearImmediate",
    "setInterval",
    "clearInterval",
    "setTimeout",
    "clearTimeout",
] as const;

/** The seed resources of the auth stack: the roles, constraints, user rows and role assignments. */
function seedContent(synth: SynthResult): string[] {
    return synth
        .ofType("Custom::AWS")
        .filter((r) => /AuthBuilder/.test(r.stack))
        .map(
            (r) =>
                `${r.logicalId}=${SynthResult.flatten(
                    r.properties.Create ?? ""
                )}|${SynthResult.flatten(r.properties.Update ?? "")}`
        )
        .sort();
}

function withClock(now: string, work: () => SynthResult): SynthResult {
    jest.useFakeTimers({ now: new Date(now), doNotFake: [...ONLY_DATE] });
    try {
        return work();
    } finally {
        jest.useRealTimers();
    }
}

const CELLS: Array<[string, TemplateName]> = [
    ["commercial", "commercial"],
    ["govcloud", "govcloud"],
];

describe.each(CELLS)("auth default seeds, %s", (name, template) => {
    test("two synths at different times emit identical seeds", () => {
        const first = withClock("2026-01-01T00:00:00Z", () =>
            synthTemplate(template, { mutate: () => undefined, mutateKey: `seed-a-${name}` })
        );
        const second = withClock("2027-06-15T12:34:56Z", () =>
            synthTemplate(template, { mutate: () => undefined, mutateKey: `seed-b-${name}` })
        );
        const a = seedContent(first);
        expect(a.length).toBeGreaterThan(20);
        expect(seedContent(second)).toEqual(a);
        // no seed carries a time other than the pinned one
        expect(a.join("\n")).not.toMatch(/2026-01-01T|2027-06-15T/);
    });
});

/**
 * Update both values when a shipped default changes: set AUTH_DEFAULTS_SEED_TIMESTAMP to the date of the
 * change (`lib/helper/seedCustomResource.ts`) and the hashes to the values this test prints.
 */
// A NEW seed item appended as its own custom resource (for example the `job` constraint of the core
// Jobs framework) needs no timestamp change: the resource is created, so its create call writes the item
// once. Only a change to an item that already exists must move the timestamp. The digest still changes.
const PINNED: Record<string, { timestamp: string; sha256: string }> = {
    commercial: {
        timestamp: "2026-12-03T00:00:00.000Z",
        sha256: "e0d21d84da641fbbe4950bb08432150926316481d1e4051965dce197830d8f8b", // pragma: allowlist secret - SHA-256 pin of the seeded defaults, not a secret
    },
    govcloud: {
        timestamp: "2026-12-03T00:00:00.000Z",
        sha256: "adfc68a516eff3bc5b042e1d35ea41e7c0fc3124f6e695b685f01e7f4f32842c", // pragma: allowlist secret - SHA-256 pin of the seeded defaults, not a secret
    },
};

describe.each(CELLS)("pinned default content, %s", (name, template) => {
    test("the seeded content and the seed timestamp change together", () => {
        const digest = crypto
            .createHash("sha256")
            .update(seedContent(synthTemplate(template)).join("\n"))
            .digest("hex");

        console.log(`auth seed sha256 ${name}: ${digest}`);
        expect(AUTH_DEFAULTS_SEED_TIMESTAMP).toBe(PINNED[name].timestamp);
        expect(digest).toBe(PINNED[name].sha256);
    });
});
