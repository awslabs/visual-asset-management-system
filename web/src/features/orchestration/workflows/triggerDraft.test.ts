/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    draftFrom,
    draftKey,
    draftToTrigger,
    emptyDraft,
    excludeCapabilitiesProblem,
    validateDraft,
    withCurrentPipelineTemplates,
} from "./triggerDraft";

describe("draftKey", () => {
    it("is the bare type for the first trigger of a type and type#id for another", () => {
        expect(draftKey(emptyDraft("fileUpload"))).toBe("fileUpload");
        expect(draftKey({ ...emptyDraft("fileUpload"), triggerId: " nightly " })).toBe(
            "fileUpload#nightly"
        );
    });
});

describe("draftFrom", () => {
    it("derives the id from the key for a row that does not report it", () => {
        const draft = draftFrom({ triggerType: "fileUpload#nightly", enabled: false });
        expect(draft).toEqual({
            baseType: "fileUpload",
            triggerId: "nightly",
            editingKey: "fileUpload#nightly",
            enabled: false,
            allow: [],
            exclude: [],
            defaultTemplateIds: {},
            excludeAssetCapabilities: [],
        });
    });

    it("carries the stored excluded capabilities into the form and back out", () => {
        const draft = draftFrom({
            triggerType: "fileUpload",
            excludeAssetCapabilities: ["testCapA", "testCapB"],
        });
        expect(draft.excludeAssetCapabilities).toEqual(["testCapA", "testCapB"]);
        expect(draftToTrigger(draft).excludeAssetCapabilities).toEqual(["testCapA", "testCapB"]);
    });

    it("sends an emptied list so a save clears the stored one", () => {
        expect(draftToTrigger(emptyDraft("fileUpload")).excludeAssetCapabilities).toEqual([]);
    });
});

describe("excludeCapabilitiesProblem", () => {
    const withIds = (ids: string[]) => ({
        ...emptyDraft("fileUpload"),
        excludeAssetCapabilities: ids,
    });

    it("accepts valid ids and an empty list", () => {
        expect(excludeCapabilitiesProblem(withIds([]))).toBe("");
        expect(excludeCapabilitiesProblem(withIds(["testCapA", "testCapB"]))).toBe("");
    });

    it("names a malformed id, a repeat and an over-long list", () => {
        expect(excludeCapabilitiesProblem(withIds(["Bad-id"]))).toMatch(/lower-case letter/);
        expect(excludeCapabilitiesProblem(withIds(["testCapA", "testCapA"]))).toMatch(/twice/);
        const many = Array.from({ length: 17 }, (_, i) => `testCap${String.fromCharCode(97 + i)}`);
        expect(excludeCapabilitiesProblem(withIds(many))).toMatch(/At most 16/);
    });
});

describe("validateDraft", () => {
    it("rejects a malformed name", () => {
        expect(validateDraft({ ...emptyDraft("fileUpload"), triggerId: "a b" }, [])).toEqual({
            triggerIdInvalid: true,
            keyCollides: false,
        });
    });

    // A taken key would REPLACE that trigger rather than add one.
    it("refuses to add under a key that is already in use", () => {
        const draft = { ...emptyDraft("fileUpload"), triggerId: "nightly" };
        expect(validateDraft(draft, ["fileUpload#nightly"]).keyCollides).toBe(true);
    });

    it("does not count an edit of the same key as a collision", () => {
        const draft = draftFrom({ triggerType: "fileUpload#nightly" });
        expect(validateDraft(draft, ["fileUpload#nightly"]).keyCollides).toBe(false);
    });
});

describe("draftToTrigger", () => {
    it("writes the flat request shape under the draft's key", () => {
        const draft = {
            ...emptyDraft("fileUpload"),
            triggerId: "nightly",
            allow: ["*.glb"],
            defaultTemplateIds: { "db1:p1": "t1" },
        };
        expect(draftToTrigger(draft)).toEqual({
            triggerType: "fileUpload#nightly",
            enabled: true,
            inputFileFilters: { allow: ["*.glb"], exclude: [] },
            defaultTemplateIds: { "db1:p1": "t1" },
            excludeAssetCapabilities: [],
        });
    });
});

describe("withCurrentPipelineTemplates", () => {
    it("drops default templates for pipelines no longer in the workflow", () => {
        const trigger = {
            triggerType: "fileUpload",
            defaultTemplateIds: { "db1:p1": "t1", "db1:removed": "t9" },
        };
        expect(
            withCurrentPipelineTemplates(trigger, [{ pipelineId: "p1", pipelineDatabaseId: "db1" }])
                .defaultTemplateIds
        ).toEqual({ "db1:p1": "t1" });
    });

    it("tolerates a trigger with no default templates", () => {
        expect(
            withCurrentPipelineTemplates({ triggerType: "fileUpload" }, []).defaultTemplateIds
        ).toEqual({});
    });
});
