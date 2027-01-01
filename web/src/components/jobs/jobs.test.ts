/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    databaseJobsPath,
    describeStateChanges,
    filterJobsByScope,
    jobOutputsOf,
    jobScopeOf,
    outputLabel,
    expiresLabel,
    filterJobs,
    humanizeKindId,
    isTerminalState,
    Job,
    JobKind,
    jobKindLabel,
    jobRefetchInterval,
    JOB_POLL_INTERVAL_MS,
    mergeJobs,
    paramLabel,
    humanizeKey,
    formatJobValue,
    progressPercent,
} from "./jobs";

const job = (jobId: string, state = "RUNNING", over: Partial<Job> = {}): Job => ({
    jobId,
    kind: "core.ZipArchive",
    state,
    createdAt: "2026-12-31T00:00:00Z",
    ...over,
});

describe("jobs helpers", () => {
    it("names a kind from its id", () => {
        expect(humanizeKindId("core.ZipArchive")).toBe("Zip Archive");
        expect(humanizeKindId("addon.DataCatalog.pointCloud")).toBe("Point Cloud");
        expect(jobKindLabel("unknown")).toBe("Unknown kind");
        expect(jobKindLabel("")).toBe("");
    });

    it("labels a param with the schema title, else the field name", () => {
        const kind = {
            kind: "core.X",
            paramsSchema: { properties: { depth: { title: "Search depth" } } },
        };
        expect(paramLabel(kind, "depth")).toBe("Search depth");
        expect(paramLabel(kind, "other")).toBe("Other");
        expect(paramLabel(kind, "Depth")).toBe("Search depth");
        expect(paramLabel(undefined, "depth")).toBe("Depth");
    });

    it("ignores a title Pydantic generated from the field name", () => {
        // The shape the zip kind's /jobs/kinds schema has: generated titles on every property.
        const kind: JobKind = {
            kind: "core.ZipArchive",
            paramsSchema: {
                properties: {
                    archiveFormat: { title: "Archiveformat", type: "string" },
                    assetId: { title: "Assetid", type: "string" },
                    databaseId: { title: "Databaseid", type: "string" },
                    file_names: { title: "File Names", type: "array" },
                    depth: { title: "Search depth", type: "integer" },
                },
            },
        };
        expect(paramLabel(kind, "archiveFormat")).toBe("Archive format");
        expect(paramLabel(kind, "assetId")).toBe("Asset ID");
        expect(paramLabel(kind, "databaseId")).toBe("Database ID");
        expect(paramLabel(kind, "file_names")).toBe("File names");
        expect(paramLabel(kind, "depth")).toBe("Search depth");
    });

    it("humanizes keys of mixed casing", () => {
        expect(humanizeKey("Archiveformat")).toBe("Archive format");
        expect(humanizeKey("Databaseid")).toBe("Database ID");
        expect(humanizeKey("bytesDone")).toBe("Bytes done");
        expect(humanizeKey("bytes_done")).toBe("Bytes done");
        expect(humanizeKey("selectionPreview")).toBe("Selection preview");
    });

    it("formats structured values readably and keeps raw JSON for them only", () => {
        expect(formatJobValue(true)).toEqual({ text: "Yes" });
        expect(formatJobValue(3)).toEqual({ text: "3" });
        const v = formatJobValue([{ relativePath: "/", type: "asset" }]);
        expect(v.text).toBe("relative path: /, type: asset");
        expect(v.raw).toContain('"relativePath": "/"');
    });

    it("knows the terminal states", () => {
        for (const s of ["SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"]) {
            expect(isTerminalState(s)).toBe(true);
        }
        expect(isTerminalState("QUEUED")).toBe(false);
        expect(isTerminalState("RUNNING")).toBe(false);
        expect(isTerminalState(undefined)).toBe(false);
    });

    it("polls only while a job is open, the surface is active and the tab is visible", () => {
        expect(jobRefetchInterval([job("1")], true, true)).toBe(JOB_POLL_INTERVAL_MS);
        expect(jobRefetchInterval([job("1", "SUCCEEDED")], true, true)).toBeNull();
        expect(jobRefetchInterval([job("1")], false, true)).toBeNull();
        expect(jobRefetchInterval([job("1")], true, false)).toBeNull();
    });

    it("merges a page newest first and drops a row a first page no longer lists", () => {
        const current = [job("C"), job("B"), job("A")];
        expect(mergeJobs(current, [job("D"), job("C", "SUCCEEDED")]).map((j) => j.jobId)).toEqual([
            "D",
            "C",
            "B",
            "A",
        ]);
        // whole list read again: B is gone
        expect(
            mergeJobs(current, [job("C"), job("A")], { hasMore: false }).map((j) => j.jobId)
        ).toEqual(["C", "A"]);
        // more pages follow: rows older than the oldest fresh row are kept
        expect(
            mergeJobs(current, [job("C"), job("B2")], { hasMore: true }).map((j) => j.jobId)
        ).toEqual(["C", "B2", "B", "A"]);
    });

    it("searches the loaded rows", () => {
        const jobs = [job("01ABC", "FAILED", { assetId: "boom" }), job("01XYZ")];
        expect(filterJobs(jobs, "  ")).toHaveLength(2);
        expect(filterJobs(jobs, "boom").map((j) => j.jobId)).toEqual(["01ABC"]);
        expect(filterJobs(jobs, "failed").map((j) => j.jobId)).toEqual(["01ABC"]);
        expect(filterJobs(jobs, "zip archive")).toHaveLength(2);
    });

    it("reads the common progress shapes and nothing else", () => {
        expect(progressPercent({ percent: 40.4 })).toBe(40);
        expect(progressPercent({ percent: 400 })).toBe(100);
        expect(progressPercent({ done: 1, total: 4 })).toBe(25);
        expect(progressPercent({ filesDone: 1, filesTotal: 2 })).toBe(50);
        expect(progressPercent({ done: 1, total: 0 })).toBeNull();
        expect(progressPercent({ step: "x" })).toBeNull();
        expect(progressPercent(undefined)).toBeNull();
    });

    it("announces a change of state and stays silent for a new row", () => {
        const before = [job("01AAAAAA", "RUNNING")];
        const after = [job("01AAAAAA", "SUCCEEDED"), job("01BBBBBB", "QUEUED")];
        expect(describeStateChanges(before, after)).toEqual([
            "Zip Archive job AAAAAA is now Succeeded.",
        ]);
        expect(describeStateChanges(before, before)).toEqual([]);
    });

    it("describes when a job is kept until", () => {
        const now = Date.parse("2026-12-31T00:00:00Z");
        expect(expiresLabel("2026-12-30T00:00:00Z", now)).toBe("Expired");
        expect(expiresLabel("2027-01-03T00:00:00Z", now)).toBe("In 3 days");
        expect(expiresLabel("2026-12-31T05:00:00Z", now)).toBe("In 5 hours");
        expect(expiresLabel(undefined, now)).toBe("");
    });

    it("tells the three scope levels apart and filters by them", () => {
        const asset = job("1", "RUNNING", { databaseId: "db", assetId: "a" });
        const database = job("2", "RUNNING", { databaseId: "db", assetId: null });
        const deployment = job("3", "RUNNING", { databaseId: null, assetId: null });
        expect(jobScopeOf(asset)).toBe("asset");
        expect(jobScopeOf(database)).toBe("database");
        expect(jobScopeOf(deployment)).toBe("none");
        const all = [asset, database, deployment];
        expect(filterJobsByScope(all, "all")).toHaveLength(3);
        expect(filterJobsByScope(all, "database")).toEqual([database]);
        expect(filterJobsByScope(all, "none")).toEqual([deployment]);
        expect(databaseJobsPath("my db")).toBe("/databases/my%20db/jobs");
    });

    it("reads the listed outputs and names them", () => {
        const listed = jobOutputsOf({
            outputs: [{ id: "a", name: "Archive.zip" }, { id: "b" }, { nope: 1 }, null, "x"] as any,
        });
        expect(listed.map((o) => o.id)).toEqual(["a", "b"]);
        expect(outputLabel(listed[0])).toBe("Archive.zip");
        expect(outputLabel(listed[1])).toBe("b");
        expect(jobOutputsOf({ outputs: undefined })).toEqual([]);
    });
});
