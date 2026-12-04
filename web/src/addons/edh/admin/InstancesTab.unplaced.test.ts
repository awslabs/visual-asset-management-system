/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { isUnplacedLaunch } from "./InstancesTab";

const instance = (over: Record<string, unknown>) =>
    ({ edhState: "running", state: "ACTIVE", lastError: null, ...over } as any);

describe("isUnplacedLaunch (#1709)", () => {
    it("is true for a new launch EDH lists as pending or placing", () => {
        expect(isUnplacedLaunch(instance({ edhState: "pending", state: "CREATING" }))).toBe(true);
        expect(isUnplacedLaunch(instance({ edhState: "placing", state: "CREATING" }))).toBe(true);
    });

    it("is false for a running desktop, a stopped one, and a stalled resume", () => {
        expect(isUnplacedLaunch(instance({}))).toBe(false);
        expect(isUnplacedLaunch(instance({ edhState: "stopped", state: "STOPPED" }))).toBe(false);
        expect(
            isUnplacedLaunch(
                instance({ edhState: "pending", state: "CREATING", lastError: "START_STALLED" })
            )
        ).toBe(false);
    });
});
