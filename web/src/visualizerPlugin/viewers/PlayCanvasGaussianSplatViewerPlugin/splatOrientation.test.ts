/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { PLY_SPACE_EULER_DEGREES, plySpaceToWorld } from "./splatOrientation";

describe("plySpaceToWorld", () => {
    it("turns PLY-space down (+Y) into world down (-Y), as the 180 degree Z rotation does", () => {
        expect(PLY_SPACE_EULER_DEGREES).toEqual([0, 0, 180]);
        expect(plySpaceToWorld([1, 2, 3])).toEqual([-1, -2, 3]);
    });
});
