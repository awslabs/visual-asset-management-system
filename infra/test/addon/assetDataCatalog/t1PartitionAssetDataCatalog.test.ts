/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Partition pins for the Asset Data Catalog add-on (design section 17.13, pins 1 to 4).
 *
 * The commercial template ships the add-on on and the GovCloud and EU Sovereign templates ship it off, so
 * these pins are the add-on's only restricted-partition coverage. Each pin selects the add-on's resources
 * by difference against the add-on-off synth of the same template, which names no construct id: a renamed
 * function cannot empty the selection unnoticed, and `expectAbsent` refuses a zero-count control.
 *
 *  1. No add-on event source mapping carries `Tags` in a restricted partition (Lambda there rejects it).
 *  2. No Glue database carries `DatabaseName` (the property is not portable across partitions).
 *  3. With `allowUnsafeEvalFeatures` on, the add-on adds nothing to the restricted-partition ALB CSP.
 *  4. The EU Sovereign template synthesizes with the add-on and the stack is present.
 */

import {
    ALL_TEMPLATES,
    RESTRICTED_TEMPLATES,
    Resource,
    SynthResult,
    TemplateName,
    expectAbsent,
    synthTemplate,
} from "../../support/templateSynth";
import { assetDataCatalogSynth, disableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(600_000);

const CSP_LISTENER_ATTRIBUTE = "routing.http.response.content_security_policy.header_value";
const allowUnsafeEval = (c: any) => {
    c.app.webUi.allowUnsafeEvalFeatures = true;
};

/** The same template with the add-on off (the commercial template ships it on). */
const addOnOff = (name: TemplateName): SynthResult =>
    name === "commercial"
        ? synthTemplate(name, { mutate: disableAssetDataCatalog, mutateKey: "assetDataCatalogOff" })
        : synthTemplate(name);

const key = (r: Resource) => `${r.stack}/${r.logicalId}`;

/** Resources of `type` in `on` whose stack and logical id are absent from `off`. */
function addedBy(on: SynthResult, off: SynthResult, type: string): Resource[] {
    const before = new Set(off.ofType(type).map(key));
    return on.ofType(type).filter((r) => !before.has(key(r)));
}

/** The ALB's CSP listener attribute, flattened; throws when no port-443 listener carries it. */
function albCspOf(s: SynthResult): string {
    for (const l of s.where(
        "AWS::ElasticLoadBalancingV2::Listener",
        (r) => r.properties.Port === 443
    )) {
        const hit = ((l.properties.ListenerAttributes ?? []) as any[]).find(
            (a) => a.Key === CSP_LISTENER_ATTRIBUTE
        );
        if (hit) return SynthResult.flatten(hit.Value);
    }
    throw new Error("no port-443 listener carries the content security policy attribute");
}

const MAPPING = "AWS::Lambda::EventSourceMapping";

describe("pin 1: event source mappings carry no Tags in a restricted partition", () => {
    test.each(RESTRICTED_TEMPLATES)("%s + data catalog", (name) => {
        const mappings = addedBy(assetDataCatalogSynth(name), addOnOff(name), MAPPING);
        expectAbsent(
            `data catalog EventSourceMapping with Tags in ${name}`,
            mappings.filter((r) => "Tags" in r.properties).map(key),
            { description: `${name} + data catalog emits add-on mappings`, count: mappings.length }
        );
    });

    test("control: commercial + data catalog, the same mappings carry Tags", () => {
        const mappings = addedBy(
            assetDataCatalogSynth("commercial"),
            addOnOff("commercial"),
            MAPPING
        );
        const restricted = RESTRICTED_TEMPLATES.map(
            (name) => addedBy(assetDataCatalogSynth(name), addOnOff(name), MAPPING).length
        );
        expect(mappings.length).toBeGreaterThan(0);
        expect(mappings.every((r) => "Tags" in r.properties)).toBe(true);
        expect(restricted).toEqual(RESTRICTED_TEMPLATES.map(() => mappings.length));
    });
});

describe("pin 2: no Glue database carries DatabaseName", () => {
    test.each(ALL_TEMPLATES)("%s + data catalog", (name) => {
        const databases = addedBy(
            assetDataCatalogSynth(name),
            addOnOff(name),
            "AWS::Glue::Database"
        );
        expectAbsent(
            `data catalog Glue database with DatabaseName in ${name}`,
            databases.filter((r) => "DatabaseName" in r.properties).map(key),
            { description: `${name} + data catalog emits a Glue database`, count: databases.length }
        );
        for (const database of databases) {
            expect(String(database.properties.DatabaseInput?.Name ?? "")).not.toEqual("");
        }
    });
});

describe("pin 3: the add-on adds nothing to the restricted-partition ALB CSP", () => {
    test.each(RESTRICTED_TEMPLATES)(
        "%s + data catalog with allowUnsafeEvalFeatures on: the ALB CSP is the add-on-off policy",
        (name) => {
            const on = assetDataCatalogSynth(name, {
                mutate: allowUnsafeEval,
                mutateKey: "assetDataCatalogUnsafeEval",
            });
            const off = synthTemplate(name, {
                mutate: allowUnsafeEval,
                mutateKey: "allowUnsafeEval",
            });
            // Control: the add-on-off policy carries 'unsafe-eval' and the add-on is in the other synth.
            expect(albCspOf(off)).toContain("'unsafe-eval'");
            expect(addedBy(on, off, "AWS::Glue::Database").length).toBeGreaterThan(0);
            expect(albCspOf(on)).toEqual(albCspOf(off));
        }
    );
});

describe("pin 4: EU Sovereign", () => {
    test("eusovereign + data catalog synthesizes and holds the add-on stack", () => {
        const on = assetDataCatalogSynth("eusovereign");
        expect(on.partition).toBe("aws-eusc");
        expect(
            addedBy(on, addOnOff("eusovereign"), "AWS::Lambda::Function").length
        ).toBeGreaterThan(0);
    });
});
