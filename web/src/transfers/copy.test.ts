/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../synonyms";
import { assetDisplayName } from "./copy";

describe("assetDisplayName", () => {
    it("shows the asset's name when it is known", () => {
        expect(assetDisplayName({ assetLabel: "Boom Box", assetId: "x1f3" })).toBe("Boom Box");
    });

    it("falls back to the id with the Synonyms word, never the bare id", () => {
        expect(assetDisplayName({ assetId: "x1f3" })).toBe(`${Synonyms.asset} x1f3`);
        expect(assetDisplayName({ assetLabel: "", assetId: "x1f3" })).toBe(
            `${Synonyms.asset} x1f3`
        );
    });
});
