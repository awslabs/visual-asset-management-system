/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as fs from "fs";
import * as path from "path";
import { synthTemplate, SynthResult, TemplateName } from "../support/templateSynth";
import fixture from "./fixtures/storageStatefulIds.v2.7.1.json";

/**
 * The storage stack split (#3122): StorageResourcesBuilder2 is the home of every new storage resource.
 *
 * Storage is stateful. A table or bucket that moves between stacks is deleted from the old one (RETAIN
 * leaves it orphaned with its data) and created empty in the new one, so nothing that a release shipped
 * may leave StorageResourcesBuilder. These tests pin that, the direction of the dependency, and the
 * per-template CloudFormation quotas (200 Outputs, 200 Parameters; we hold 170).
 */

const STORAGE = "StorageResourcesBuilder";
const STORAGE2 = "StorageResourcesBuilder2";
const QUOTA_THRESHOLD = 170;

/** Nested template key of the stack built by construct id `construct` (see apiStackCeilings.test.ts). */
function nestedKey(s: SynthResult, construct: string): string {
    const keys = Object.keys(s.templates).filter((key) => {
        const id = key.replace(/\.nested$/, "");
        return /[0-9A-F]{8}$/.test(id) && id.slice(0, -8).endsWith(construct);
    });
    if (keys.length !== 1) {
        throw new Error(`expected one nested template for ${construct}, found ${keys.length}`);
    }
    return keys[0];
}

const cmk = (c: any) => {
    c.app.useKmsCmkEncryption.enabled = true;
};

const PARTITIONS: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

/**
 * What StorageResourcesBuilder2 may hold: its placeholder and the kinds of resource a new storage feature adds.
 * A Lambda, role or custom resource here would be a sign that storage logic moved, which needs its own review.
 */
const STORAGE2_RESOURCE_TYPES = new Set([
    "AWS::CloudFormation::WaitConditionHandle",
    "AWS::CDK::Metadata",
    "AWS::DynamoDB::Table",
    // The usage metrics queue, its dead-letter queue and their TLS-only queue policies and alarms (#3103).
    "AWS::SQS::Queue",
    "AWS::SQS::QueuePolicy",
    "AWS::CloudWatch::Alarm",
]);

describe("StorageResourcesBuilder2 is built in every partition and holds no existing resource", () => {
    test.each(PARTITIONS)("%s", (name) => {
        const s = synthTemplate(name);
        const t2 = s.templates[nestedKey(s, STORAGE2)];
        // The placeholder keeps the nested template valid whatever else the stack holds.
        expect(t2.Resources.StorageBuilder2Placeholder.Type).toBe(
            "AWS::CloudFormation::WaitConditionHandle"
        );
        const unexpected = Object.entries(t2.Resources as Record<string, any>)
            .filter(([, r]) => !STORAGE2_RESOURCE_TYPES.has(r.Type))
            .map(([id, r]) => `${id} (${r.Type})`);
        expect(unexpected).toEqual([]);
        expect(s.templates[nestedKey(s, STORAGE)]).toBeDefined();
    });
});

describe("the stateful logical ids of the latest release stay in StorageResourcesBuilder", () => {
    const check = (s: SynthResult, expected: Record<string, string>) => {
        const resources = s.templates[nestedKey(s, STORAGE)].Resources;
        const missing = Object.entries(expected)
            .filter(([id, type]) => resources[id]?.Type !== type)
            .map(([id]) => id);
        expect(missing).toEqual([]);
        // The control: a fixture that listed nothing would pass every assertion above.
        expect(Object.keys(expected).length).toBeGreaterThan(60);
    };

    test("default configuration", () => {
        check(synthTemplate("commercial"), fixture.default);
    });

    test("customer managed key", () => {
        check(synthTemplate("commercial", { mutate: cmk, mutateKey: "split-cmk" }), {
            ...fixture.default,
            ...fixture.withCmk,
        });
    });

    test("none of the fixture's resources is also built in StorageResourcesBuilder2", () => {
        const s = synthTemplate("commercial", { mutate: cmk, mutateKey: "split-cmk" });
        const second = Object.keys(s.templates[nestedKey(s, STORAGE2)].Resources);
        const all = Object.keys({ ...fixture.default, ...fixture.withCmk });
        expect(second.filter((id) => all.includes(id))).toEqual([]);
    });
});

describe("dependency direction", () => {
    const stackResources = (s: SynthResult) => {
        const root =
            s.templates[
                Object.keys(s.templates).find(
                    (k) => !k.endsWith(".nested") && !k.includes("origin-verify")
                )!
            ];
        const stacks = Object.entries(root.Resources as Record<string, any>).filter(
            ([, v]) => v.Type === "AWS::CloudFormation::Stack"
        );
        const find = (prefix: string) =>
            stacks.find(([id]) => id.startsWith(`${prefix}NestedStack${prefix}NestedStack`))!;
        return { stacks, find };
    };

    test.each(PARTITIONS)(
        "%s: Storage never references Storage2; Storage2 depends on Storage",
        (name) => {
            const s = synthTemplate(name);
            const { find } = stackResources(s);
            const [storageId, storage] = find(STORAGE);
            const [storage2Id, storage2] = find(STORAGE2);
            expect(JSON.stringify(storage)).not.toContain(storage2Id);
            expect(JSON.stringify(storage.Properties)).not.toContain(STORAGE2);
            expect(storage2.DependsOn).toContain(storageId);
            // The nested template of Storage takes no parameter that comes from Storage2's outputs.
            const storageTemplate = s.templates[nestedKey(s, STORAGE)];
            expect(JSON.stringify(storageTemplate.Parameters ?? {})).not.toContain(STORAGE2);
        }
    );

    test("every stack that depends on Storage also depends on Storage2 (and ResourceNames after both)", () => {
        const s = synthTemplate("commercial");
        const { stacks, find } = stackResources(s);
        const [storageId] = find(STORAGE);
        const [storage2Id] = find(STORAGE2);
        const dependents = stacks.filter(
            ([id, v]) =>
                id !== storage2Id &&
                // CustomFeatureEnabledConfig reads one Storage table through a reference, not an explicit
                // dependency, and takes nothing from Storage2.
                !id.startsWith("CustomFeatureEnabledConfig") &&
                (v.DependsOn ?? []).includes(storageId)
        );
        // ResourceNames, Auth, the three API stacks, Search, Pipeline, Addon, Custom, RestApi, StaticWeb.
        expect(dependents.length).toBeGreaterThanOrEqual(11);
        expect(
            dependents
                .filter(([, v]) => !(v.DependsOn ?? []).includes(storage2Id))
                .map(([id]) => id)
        ).toEqual([]);
    });
});

describe("per-template CloudFormation quotas", () => {
    const cells: { name: string; template: TemplateName; mutate: (c: any) => void }[] = [
        { name: "commercial", template: "commercial", mutate: () => {} },
        {
            name: "commercial-worst",
            template: "commercial",
            mutate: (c) => {
                c.app.useKmsCmkEncryption.enabled = true;
                c.app.useGlobalVpc.enabled = true;
                c.app.useGlobalVpc.useForAllLambdas = true;
                c.app.pipelines.useZipDownloads.enabled = true;
                c.app.assetBuckets.runtimeRegistration = {
                    enabled: true,
                    regions: [],
                    maxBuckets: 25,
                };
            },
        },
        { name: "govcloud", template: "govcloud", mutate: () => {} },
        { name: "eusovereign", template: "eusovereign", mutate: () => {} },
    ];

    test.each(cells)("$name: no nested template holds more than 170 Parameters", (cell) => {
        const s = synthTemplate(cell.template, {
            mutate: cell.mutate,
            mutateKey: `split-quota-${cell.name}`,
        });
        const counts = Object.entries(s.templates).map(([name, t]) => ({
            name,
            parameters: Object.keys((t as any).Parameters ?? {}).length,
        }));
        // Control: ResourceNames reads dozens of storage values as Parameters.
        expect(Math.max(...counts.map((c) => c.parameters))).toBeGreaterThan(40);
        expect(
            counts
                .filter((c) => c.parameters > QUOTA_THRESHOLD)
                .map((c) => `${c.name}: ${c.parameters}`)
        ).toEqual([]);
    });

    test.each(cells)("$name: no storage template holds more than 170 Outputs", (cell) => {
        const s = synthTemplate(cell.template, {
            mutate: cell.mutate,
            mutateKey: `split-quota-${cell.name}`,
        });
        for (const construct of [STORAGE, STORAGE2]) {
            const t = s.templates[nestedKey(s, construct)];
            expect(Object.keys(t.Outputs ?? {}).length).toBeLessThanOrEqual(QUOTA_THRESHOLD);
        }
    });
});

describe("the documented Storage Outputs figure matches the synth", () => {
    const sources = [
        path.join(__dirname, "..", "..", "CLAUDE.md"),
        path.join(
            __dirname,
            "..",
            "..",
            "..",
            ".kiro",
            "steering",
            "BACKEND_CDK_DEVELOPMENT_WORKFLOW.md"
        ),
    ];

    test.each(sources)("%s", (source) => {
        const text = fs.readFileSync(source, "utf8");
        const m = /`StorageResourcesBuilder` emits (\d+) of them \(commercial template\)/.exec(
            text
        );
        if (!m) {
            throw new Error(
                `could not find the Storage Outputs figure in ${source}; if it was reworded, update this pattern too`
            );
        }
        const s = synthTemplate("commercial");
        const outputs = Object.keys(s.templates[nestedKey(s, STORAGE)].Outputs ?? {}).length;
        expect(Number(m[1])).toBe(outputs);
    });
});
