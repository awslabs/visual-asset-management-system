/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** The audit page names databases and assets with the deployment's synonyms (#1710). */

jest.mock("../../synonyms", () => ({
    __esModule: true,
    default: { Database: "Project", Asset: "Model" },
}));

import { AUDIT_LIST_FILTERS } from "./auditSearchTypes";

describe("audit filter labels", () => {
    it("use the deployment's synonyms", () => {
        const labels = Object.fromEntries(
            (AUDIT_LIST_FILTERS as any[]).map((filter) => [filter.key, filter.label])
        );
        expect(labels.databaseIds).toBe("Project ID");
        expect(labels.assetIds).toBe("Model ID");
    });
});
