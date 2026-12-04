/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { isUnplacedLaunch } from "./InstancesTab";

const instance = (over: Record<string, unknown>) =>
    ({ edhState: "running", state: "ACTIVE", lastError: null, ...over } as any);

describe("isUnplacedLaunch (#1709)", () => {
    it("follows the flag the API returned", () => {
        expect(isUnplacedLaunch(instance({ unplacedLaunch: true }))).toBe(true);
        expect(isUnplacedLaunch(instance({ unplacedLaunch: false }))).toBe(false);
    });

    it("keeps Stop for a pending desktop the API says can be stopped, and for a missing flag", () => {
        expect(
            isUnplacedLaunch(
                instance({ edhState: "pending", state: "CREATING", unplacedLaunch: false })
            )
        ).toBe(false);
        expect(isUnplacedLaunch(instance({ edhState: "pending", state: "CREATING" }))).toBe(false);
    });
});
