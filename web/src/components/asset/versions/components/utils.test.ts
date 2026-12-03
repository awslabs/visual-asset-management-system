/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { normalizePath } from "./utils";

describe("normalizePath", () => {
    it.each([
        ["/x.glb", "x.glb"],
        ["x.glb", "x.glb"],
        ["/sub/b.glb", "sub/b.glb"],
        ["sub/b.glb", "sub/b.glb"],
        ["/sub//c.glb", "sub//c.glb"],
    ])("drops the one leading slash of %s", (path, expected) => {
        expect(normalizePath(path)).toBe(expected);
    });

    it("keeps //x.glb, the path of the key with an empty segment after the location (#2285)", () => {
        expect(normalizePath("//x.glb")).toBe("//x.glb");
        expect(normalizePath("/x.glb")).not.toBe(normalizePath("//x.glb"));
    });

    it("gives its own result back unchanged", () => {
        for (const path of ["/x.glb", "//x.glb", "/sub/b.glb", "x.glb"]) {
            expect(normalizePath(normalizePath(path))).toBe(normalizePath(path));
        }
    });
});
