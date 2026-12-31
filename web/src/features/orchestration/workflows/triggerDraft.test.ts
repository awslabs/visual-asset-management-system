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
    overlapWarning,
    sessionFieldProblems,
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
            fileMatchMode: "any",
            outcome: "any",
            assetNamePattern: "",
            minFiles: "",
            maxFiles: "",
            minTotalBytes: "",
            maxTotalBytes: "",
            minTotalUnit: "GB",
            maxTotalUnit: "GB",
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

describe("uploadSession drafts", () => {
    const sessionDraft = (over: Record<string, unknown> = {}) => ({
        ...emptyDraft("uploadSession"),
        ...over,
    });

    it("starts with the API defaults and no limit", () => {
        expect(emptyDraft("uploadSession")).toMatchObject({
            fileMatchMode: "any",
            outcome: "any",
            assetNamePattern: "",
            minFiles: "",
            maxTotalBytes: "",
        });
    });

    it("writes the mode and outcome and leaves every empty field out", () => {
        const body = draftToTrigger(sessionDraft());
        expect(body).toMatchObject({
            triggerType: "uploadSession",
            fileMatchMode: "any",
            outcome: "any",
        });
        for (const key of [
            "assetNamePattern",
            "minFiles",
            "maxFiles",
            "minTotalBytes",
            "maxTotalBytes",
        ]) {
            expect(body).not.toHaveProperty(key);
        }
    });

    it("writes each field given, with limits as numbers, and keeps 0", () => {
        const body = draftToTrigger(
            sessionDraft({
                fileMatchMode: "all",
                outcome: "completedWithSkips",
                assetNamePattern: " Chair* ",
                minFiles: "0",
                maxFiles: "50",
                minTotalBytes: "1024",
                minTotalUnit: "B",
                maxTotalBytes: "50",
                maxTotalUnit: "GB",
            })
        );
        expect(body).toMatchObject({
            fileMatchMode: "all",
            outcome: "completedWithSkips",
            assetNamePattern: "Chair*",
            minFiles: 0,
            maxFiles: 50,
            minTotalBytes: 1024,
            maxTotalBytes: 53687091200,
        });
    });

    it("sends no session field for a fileUpload draft", () => {
        const body = draftToTrigger({ ...emptyDraft("fileUpload"), minFiles: "3" });
        expect(body).not.toHaveProperty("minFiles");
        expect(body).not.toHaveProperty("fileMatchMode");
    });

    it("reads a stored trigger back into the form", () => {
        const draft = draftFrom({
            triggerType: "uploadSession#big",
            fileMatchMode: "all",
            outcome: "completed",
            assetNamePattern: "A?",
            minFiles: 0,
            maxTotalBytes: 99,
        });
        expect(draft).toMatchObject({
            baseType: "uploadSession",
            triggerId: "big",
            fileMatchMode: "all",
            outcome: "completed",
            assetNamePattern: "A?",
            minFiles: "0",
            maxFiles: "",
            maxTotalBytes: "99",
            maxTotalUnit: "B",
        });
    });

    it("reads a stored byte limit as a number in the largest unit that divides it", () => {
        const draft = draftFrom({
            triggerType: "uploadSession",
            minTotalBytes: 1536,
            maxTotalBytes: 53687091200,
        });
        expect(draft).toMatchObject({
            minTotalBytes: "1536",
            minTotalUnit: "B",
            maxTotalBytes: "50",
            maxTotalUnit: "GB",
        });
        const again = draftToTrigger(draft);
        expect(again.minTotalBytes).toBe(1536);
        expect(again.maxTotalBytes).toBe(53687091200);
    });

    it("multiplies a size by its binary unit, allows a decimal that makes whole bytes, refuses the rest", () => {
        const bytes = (text: string, unit: string) =>
            draftToTrigger(sessionDraft({ maxTotalBytes: text, maxTotalUnit: unit })).maxTotalBytes;
        expect(bytes("1", "KB")).toBe(1024);
        expect(bytes("2", "MB")).toBe(2 * 1024 ** 2);
        expect(bytes("1.5", "GB")).toBe(1.5 * 1024 ** 3);
        expect(bytes("1", "TB")).toBe(1024 ** 4);
        expect(bytes("0", "GB")).toBe(0);
        expect(bytes("0.5", "B")).toBeUndefined();
        expect(
            sessionFieldProblems(sessionDraft({ maxTotalBytes: "0.5", maxTotalUnit: "B" }))
        ).toHaveProperty("maxTotalBytes");
        expect(
            sessionFieldProblems(sessionDraft({ maxTotalBytes: "9000", maxTotalUnit: "TB" }))
        ).toHaveProperty("maxTotalBytes");
        expect(
            sessionFieldProblems(
                sessionDraft({
                    minTotalBytes: "2",
                    minTotalUnit: "GB",
                    maxTotalBytes: "1",
                    maxTotalUnit: "GB",
                })
            )
        ).toHaveProperty("maxTotalBytes");
        // 1 GB is more than 500 MB although 1 is less than 500: the units are compared as bytes.
        expect(
            sessionFieldProblems(
                sessionDraft({
                    minTotalBytes: "1",
                    minTotalUnit: "GB",
                    maxTotalBytes: "500",
                    maxTotalUnit: "MB",
                })
            )
        ).toHaveProperty("maxTotalBytes");
    });

    it("marks both the minimum and the maximum when the minimum is above the maximum", () => {
        const problems = sessionFieldProblems(sessionDraft({ minFiles: "5", maxFiles: "2" }));
        expect(problems.minFiles).toMatch(/must not be above the maximum/);
        expect(problems.maxFiles).toMatch(/must not be below the minimum/);
    });

    it("names each invalid field and none for a valid or fileUpload draft", () => {
        expect(sessionFieldProblems(sessionDraft())).toEqual({});
        expect(sessionFieldProblems(sessionDraft({ assetNamePattern: "a/b" }))).toHaveProperty(
            "assetNamePattern"
        );
        expect(sessionFieldProblems(sessionDraft({ minFiles: "-1" }))).toHaveProperty("minFiles");
        expect(sessionFieldProblems(sessionDraft({ maxFiles: "1.5" }))).toHaveProperty("maxFiles");
        expect(
            sessionFieldProblems(sessionDraft({ maxTotalBytes: "9007199254740992" }))
        ).toHaveProperty("maxTotalBytes");
        expect(sessionFieldProblems(sessionDraft({ minFiles: "5", maxFiles: "2" }))).toHaveProperty(
            "maxFiles"
        );
        expect(
            sessionFieldProblems(sessionDraft({ minTotalBytes: "9", maxTotalBytes: "1" }))
        ).toHaveProperty("maxTotalBytes");
        expect(sessionFieldProblems({ ...emptyDraft("fileUpload"), minFiles: "x" })).toEqual({});
    });

    it("warns only when the other kind of trigger is enabled and is not the one being edited", () => {
        const enabledFile = { triggerType: "fileUpload", enabled: true };
        expect(overlapWarning(sessionDraft(), [enabledFile])).toMatch(/file upload trigger/);
        expect(
            overlapWarning(emptyDraft("fileUpload"), [
                { triggerType: "uploadSession", enabled: true },
            ])
        ).toMatch(/upload session trigger/);
        expect(overlapWarning(sessionDraft(), [{ ...enabledFile, enabled: false }])).toBe("");
        expect(overlapWarning(sessionDraft({ enabled: false }), [enabledFile])).toBe("");
        expect(
            overlapWarning(sessionDraft(), [{ triggerType: "uploadSession#a", enabled: true }])
        ).toBe("");
        expect(overlapWarning(emptyDraft("fileUpload"), [enabledFile])).toBe("");
    });
});
