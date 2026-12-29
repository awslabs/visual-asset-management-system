/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Bucket Management module keeps its fixed values in `constants.ts` and follows the web
 * standards the rest of the site does: no file of the module repeats a check id, a status, a label
 * or a message as a literal, the module imports no Cloudscape component, makes no API call of its
 * own (APIService does), and never opens a native alert, confirm or prompt.
 */

import fs from "fs";
import path from "path";
import { featuresEnabled } from "../../common/constants/featuresEnabled";
import * as constants from "./constants";

const MODULE_DIR = __dirname;

/** Every source file of the module except the constants, the tests and the test data. */
const sourceFiles = (): { name: string; text: string }[] => {
    const walk = (dir: string): string[] =>
        fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
            const full = path.join(dir, entry.name);
            return entry.isDirectory() ? walk(full) : [full];
        });
    return walk(MODULE_DIR)
        .filter((file) => /\.(ts|tsx)$/.test(file))
        .filter((file) => !/\.test\.|\.testdata\.|[\\/]constants\.ts$/.test(file))
        .map((file) => ({
            name: path.relative(MODULE_DIR, file),
            // Comments name values in prose; only the code counts.
            text: fs
                .readFileSync(file, "utf8")
                .replace(/\/\*[\s\S]*?\*\//g, "")
                .replace(/^\s*\/\/.*$/gm, ""),
        }));
};

/** The plain string values of a constants group (functions are texts built at render time). */
const strings = (group: Record<string, unknown>): string[] =>
    Object.values(group).flatMap((value) =>
        typeof value === "string"
            ? [value]
            : value && typeof value === "object" && "label" in (value as object)
            ? [String((value as { label: string }).label)]
            : []
    );

describe("Bucket Management constants", () => {
    it("are the one place every label, check id, status and fixed text is written", () => {
        const fixed = [
            ...Object.keys(constants.CHECK_LABELS),
            ...strings(constants.CHECK_LABELS),
            ...strings(constants.STATUS_DISPLAY),
            ...strings(constants.CHECK_RESULT_DISPLAY),
            ...strings(constants.RUN_STATE_DISPLAY),
            ...strings(constants.SOURCE_LABELS),
            ...strings(constants.ACTION_LABELS),
            ...strings(constants.DENIED_REASONS),
            ...strings(constants.STATE_REASONS),
            ...strings(constants.FIELD_ERRORS),
            ...strings(constants.PAGE_TEXT),
            ...strings(constants.COLUMN_TEXT),
            ...strings(constants.CHIP_TEXT),
            ...strings(constants.DIALOG_TEXT),
            ...strings(constants.SETTINGS_TEXT),
            ...strings(constants.VALIDATION_TEXT),
            ...strings(constants.POLICY_TEXT),
            ...strings(constants.WIZARD_TEXT),
            ...strings(constants.TOAST_TEXT),
            constants.SOURCE_STATIC,
            constants.SOURCE_RUNTIME,
            constants.STATUS_ACTIVE,
            constants.STATUS_PENDING,
            constants.STATUS_DISABLED,
            constants.STATUS_DISCONNECTED,
            constants.LAYOUT_ASSET,
            constants.LAYOUT_DATABASE_ASSET,
            constants.BUCKET_MANAGEMENT_TITLE,
            constants.BUCKET_ITEM_ROUTE,
            constants.BUCKET_REGISTER_ROUTE,
            constants.BUCKET_VALIDATE_ROUTE,
            constants.BUCKET_ACCESS_POLICY_ROUTE,
            constants.EXTERNAL_BUCKET_SETUP_DOCS,
        ];
        expect(fixed.length).toBeGreaterThan(150);
        const repeats: string[] = [];
        for (const { name, text } of sourceFiles()) {
            for (const value of fixed) {
                for (const quote of ['"', "'", "`"]) {
                    if (text.includes(`${quote}${value}${quote}`))
                        repeats.push(`${name}: ${value}`);
                }
            }
        }
        expect(repeats).toEqual([]);
    });

    it("reuse the app's feature switch name rather than repeat it", () => {
        expect(constants.RUNTIME_BUCKETS_FEATURE).toBe(featuresEnabled.RUNTIMEBUCKETS);
        for (const { name, text } of sourceFiles()) {
            expect(`${name}: ${text.includes('"RUNTIMEBUCKETS"')}`).toBe(`${name}: false`);
        }
    });

    it("name the validation checks the API runs, each with a label", () => {
        expect(Object.keys(constants.CHECK_LABELS).sort()).toEqual(
            [
                "accessLogging",
                "bucketPolicy",
                "canaryDenied",
                "cors",
                "encryption",
                "events",
                "layout",
                "location",
                "notPublic",
                "ownerAndRegion",
                "prefixScope",
                "probeReadWrite",
                // A run that stopped on an unexpected error answers the one check `run`.
                "run",
                "start",
                "versioning",
            ].sort()
        );
        expect(constants.CHECK_LABELS.run).toBe("Validation run");
    });

    it("show a check that did not run as Not run, a neutral pill, never as Failed", () => {
        expect(constants.CHECK_RESULT_DISPLAY[constants.CHECK_RESULT_NOT_RUN]).toEqual({
            label: "Not run",
            tone: "info",
        });
    });
});

describe("Bucket Management web standards", () => {
    it("imports no Cloudscape component: the module is built on the Tailwind kit", () => {
        const offenders = sourceFiles()
            .filter(({ text }) => text.includes("@cloudscape-design"))
            .map(({ name }) => name);
        expect(offenders).toEqual([]);
    });

    it("calls the API only through the service layer", () => {
        const offenders = sourceFiles()
            .filter(({ text }) => /apiClient|\bfetch\(|axios|XMLHttpRequest/.test(text))
            .map(({ name }) => name);
        expect(offenders).toEqual([]);
        // The calls the module makes are the APIService ones.
        const services = sourceFiles()
            .filter(({ text }) => text.includes("services/APIService"))
            .map(({ name }) => name);
        expect(services.length).toBeGreaterThan(0);
    });

    it("opens no native alert, confirm or prompt", () => {
        const offenders = sourceFiles()
            .filter(({ text }) => /\b(window\.)?(alert|confirm|prompt)\(/.test(text))
            .map(({ name }) => name);
        expect(offenders).toEqual([]);
    });

    it("decides no permission from a role name in the browser", () => {
        const offenders = sourceFiles()
            .filter(({ text }) =>
                /\b(isAdmin|roleName|roles\.includes|groups\.includes)\b/.test(text)
            )
            .map(({ name }) => name);
        expect(offenders).toEqual([]);
    });
});
