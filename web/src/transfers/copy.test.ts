/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import Synonyms from "../synonyms";
import { assetDisplayName, refusalMessage } from "./copy";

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

describe("refusalMessage", () => {
    it("says a system-prefix refusal without naming a folder", () => {
        expect(refusalMessage("reservedPath")).toBe("This file path is reserved for system data.");
    });

    it("names the reserved folder and says what to do", () => {
        expect(refusalMessage("reservedPath", "pipeline")).toBe(
            "The folder name 'pipeline' is reserved for system data. Rename the folder or upload without it."
        );
    });

    it("explains other reasons in words and keeps an unknown code visible", () => {
        expect(refusalMessage("keyTooLong")).toBe("This file path is too long.");
        expect(refusalMessage("somethingNew")).toContain("somethingNew");
        expect(refusalMessage()).toBe("The server refused this file.");
    });
});
