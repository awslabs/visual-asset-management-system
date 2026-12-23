/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The asset capability lanes are declared in TypeScript (with an availability predicate) and in Python
 * (without one). This guard parses the Python lane files as text and compares each entry with its
 * TypeScript twin, field by field, ignoring `isAvailable`. With both lanes empty it holds the parser and the
 * diff to controls, so it cannot pass vacuously once the first entry arrives.
 */

import * as fs from "fs";
import * as path from "path";
import { ADDON_ASSET_CAPABILITIES } from "../../common/addonAssetCapabilities";
import { CUSTOM_ASSET_CAPABILITIES } from "../../common/customAssetCapabilities";
import {
    ASSET_CAPABILITY_ELIGIBILITY_RULES,
    CORE_ASSET_CAPABILITIES,
} from "../../common/assetCapabilities";

const REPO_ROOT = path.join(__dirname, "..", "..", "..");
const read = (relative: string): string => fs.readFileSync(path.join(REPO_ROOT, relative), "utf8");

const ADDON_PY = "backend/backend/common/addonAssetCapabilities.py";
const CUSTOM_PY = "backend/backend/custom/customAssetCapabilities.py";
const CORE_PY = "backend/backend/common/assetCapabilities.py";

/** `None`/`True`/`False` to JSON, outside strings. */
function pythonLiteralToJson(text: string): string {
    let out = "";
    let inString = false;
    for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        if (inString) {
            out += ch;
            if (ch === "\\") {
                out += text[++i];
            } else if (ch === '"') {
                inString = false;
            }
            continue;
        }
        if (ch === '"') {
            inString = true;
            out += ch;
            continue;
        }
        const rest = text.slice(i);
        const word = /^(None|True|False)\b/.exec(rest);
        if (word) {
            out += word[1] === "None" ? "null" : word[1] === "True" ? "true" : "false";
            i += word[1].length - 1;
            continue;
        }
        out += ch;
    }
    return out;
}

/** The entries of `listName = [` ... `]`, one per `{` ... `},`, each field line JSON-parsed. */
export function parsePythonCapabilityLane(
    source: string,
    listName: string
): Record<string, unknown>[] {
    const start = new RegExp(`^${listName}(?::[^=]+)? = \\[\\s*$`, "m").exec(source);
    if (!start) {
        throw new Error(`${listName} list not found`);
    }
    const body = source.slice(start.index + start[0].length);
    const end = body.search(/^\]/m);
    const lines = body.slice(0, end).split("\n");
    const entries: Record<string, unknown>[] = [];
    let current: Record<string, unknown> | null = null;
    for (const line of lines) {
        const trimmed = line.trim();
        if (trimmed === "" || trimmed.startsWith("#")) continue;
        if (trimmed === "{") {
            current = {};
        } else if (trimmed === "},") {
            entries.push(current as Record<string, unknown>);
            current = null;
        } else if (current) {
            const field = /^"([A-Za-z]+)": (.*?),?$/.exec(trimmed);
            if (!field) throw new Error(`unparsable line: ${trimmed}`);
            current[field[1]] = JSON.parse(pythonLiteralToJson(field[2]));
        }
    }
    return entries;
}

/** Differences by id between TypeScript entries (isAvailable dropped) and parsed Python entries. */
export function diffCapabilityLanes(
    tsEntries: readonly Record<string, any>[],
    pyEntries: readonly Record<string, unknown>[]
): string[] {
    const diffs: string[] = [];
    const strip = (entry: Record<string, any>) => {
        const { isAvailable: _ignored, ...rest } = entry;
        return rest;
    };
    const ts = new Map(tsEntries.map((e) => [e.id as string, strip(e)]));
    const py = new Map(pyEntries.map((e) => [e.id as string, e]));
    for (const id of ts.keys()) {
        if (!py.has(id)) diffs.push(`${id}: missing in Python`);
    }
    for (const id of py.keys()) {
        if (!ts.has(id)) diffs.push(`${id}: missing in TypeScript`);
    }
    for (const [id, tsEntry] of ts) {
        const pyEntry = py.get(id);
        if (!pyEntry) continue;
        for (const key of new Set([...Object.keys(tsEntry), ...Object.keys(pyEntry)])) {
            if (JSON.stringify(tsEntry[key]) !== JSON.stringify((pyEntry as any)[key])) {
                diffs.push(`${id}.${key}`);
            }
        }
    }
    return diffs;
}

describe("asset capability lanes: TypeScript and Python entries are equal", () => {
    test.each([
        ["add-on", ADDON_PY, "ADDON_ASSET_CAPABILITIES", ADDON_ASSET_CAPABILITIES],
        ["custom", CUSTOM_PY, "CUSTOM_ASSET_CAPABILITIES", CUSTOM_ASSET_CAPABILITIES],
    ])("%s lane", (_name, file, listName, tsEntries) => {
        const source = read(file);
        const parsed = parsePythonCapabilityLane(source, listName);
        expect(diffCapabilityLanes(tsEntries, parsed)).toEqual([]);
        // Anti-vacuous: every `"id":` line of the file was parsed into an entry.
        expect(parsed.length).toBe((source.match(/^\s*"id":/gm) ?? []).length);
    });

    test("core lane: both are empty, and the Python core list is the one the merge reads", () => {
        expect(CORE_ASSET_CAPABILITIES).toEqual([]);
        expect(read(CORE_PY)).toMatch(/^CORE_ASSET_CAPABILITIES: List\[dict\] = \[\]$/m);
    });

    test("the eligibility rule names are the same in both languages", () => {
        const source = read(CORE_PY);
        const table = /^ASSET_CAPABILITY_ELIGIBILITY_RULES[^=]*= \{([\s\S]*?)\n\}/m.exec(source);
        expect(table).not.toBeNull();
        const names = [...(table as RegExpExecArray)[1].matchAll(/^\s+"([A-Za-z]+)":/gm)].map(
            (m) => m[1]
        );
        expect(names.sort()).toEqual([...ASSET_CAPABILITY_ELIGIBILITY_RULES].sort());
    });

    describe("controls", () => {
        const sample = `
LANE = [
    {
        "id": "probeOne",
        "kind": "optIn",
        "requiredFeature": None,
        "coreAvailability": True,
        "governingRoute": {"method": "POST", "pathTemplate": "/x/{assetId}"},
        "eligibility": {"sameRegionBucketOnly": True, "versionedBucketOnly": False, "derivedRootOnly": False},
        "label": "A \\"quoted\\" None label",
        "description": "d",
        "filesConsidered": ["a", "b"],
        "produces": [],
        "systemWorkflowIds": ["w"],
        "removalEffect": "r",
        "retired": False,
        "allowedOnNewDatabases": True,
    },
]
`;
        const twin = {
            id: "probeOne",
            kind: "optIn",
            requiredFeature: null,
            coreAvailability: true,
            governingRoute: { method: "POST", pathTemplate: "/x/{assetId}" },
            eligibility: {
                sameRegionBucketOnly: true,
                versionedBucketOnly: false,
                derivedRootOnly: false,
            },
            label: 'A "quoted" None label',
            description: "d",
            filesConsidered: ["a", "b"],
            produces: [],
            systemWorkflowIds: ["w"],
            removalEffect: "r",
            retired: false,
            allowedOnNewDatabases: true,
        };

        test("a probe literal covering every value type parses equal to its TypeScript twin", () => {
            const parsed = parsePythonCapabilityLane(sample, "LANE");
            expect(parsed).toHaveLength(1);
            expect(diffCapabilityLanes([twin], parsed)).toEqual([]);
        });

        test("one changed label yields a non-empty diff, and a missing entry is reported", () => {
            const parsed = parsePythonCapabilityLane(sample, "LANE");
            expect(diffCapabilityLanes([{ ...twin, label: "other" }], parsed)).toEqual([
                "probeOne.label",
            ]);
            expect(diffCapabilityLanes([], parsed)).toEqual(["probeOne: missing in TypeScript"]);
            expect(diffCapabilityLanes([twin], [])).toEqual(["probeOne: missing in Python"]);
        });
    });
});
