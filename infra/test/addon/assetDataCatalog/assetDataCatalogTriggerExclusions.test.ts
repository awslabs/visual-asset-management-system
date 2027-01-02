/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Asset Data Catalog's entry in the add-on trigger exclusion lane (core #2844): while the add-on is on, the
 * system-record imports of the GenAI metadata, 3D preview thumbnail and media preview thumbnail workflows carry
 * `dataCatalogued` as an excluded capability, so their upload triggers skip a catalogued asset; with the add-on off
 * they carry an empty list (which removes the exclusion); no other registration carries the property.
 */

import { ADDON_TRIGGER_EXCLUSIONS } from "../../../common/addonTriggerExclusions";
import { SYSTEM_GENAI_METADATA_WORKFLOW_ID } from "../../../common/systemPipelines";
import { Resource, SynthResult, synthTemplate } from "../../support/templateSynth";
import { assetDataCatalogSynth, disableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const EXCLUDED = [
    SYSTEM_GENAI_METADATA_WORKFLOW_ID,
    "preview-3d-thumbnail",
    "preview-media-thumbnail",
];

/** Every shipped pipeline that registers one of the three workflows on. */
const withPreviews = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    c.app.pipelines.usePreview3dThumbnail.enabled = true;
    c.app.pipelines.usePreview3dThumbnail.autoRegisterWithVAMS = true;
    c.app.pipelines.useMediaPreviews = {
        ...(c.app.pipelines.useMediaPreviews ?? {}),
        enabled: true,
        autoRegisterAutoTriggerOnFileUpload: true,
    };
    c.app.pipelines.useSystemGenAiMetadata.enabled = true;
    c.app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS = true;
};

const registrations = (s: SynthResult): Resource[] =>
    s.resources.filter((r) => r.properties && typeof r.properties.idOverrides === "string");

/** workflow id -> the triggerExclusionOverrides property of its registration (undefined: none). */
function overridesByWorkflow(s: SynthResult): Record<string, string[] | undefined> {
    const out: Record<string, string[] | undefined> = {};
    for (const r of registrations(s)) {
        const ids = JSON.parse(r.properties.idOverrides);
        const workflowId = ids.workflowId ?? ids.pipelineId;
        if (!workflowId) continue;
        const raw = r.properties.triggerExclusionOverrides;
        out[workflowId] = raw === undefined ? undefined : JSON.parse(raw)[workflowId];
    }
    return out;
}

describe("the Asset Data Catalog trigger exclusion entry", () => {
    test("names the catalog's switch, the three workflows and dataCatalogued", () => {
        expect(ADDON_TRIGGER_EXCLUSIONS).toEqual([
            {
                featureSwitch: "app.addons.useAssetDataCatalog.enabled",
                workflowIds: EXCLUDED,
                capabilityIds: ["dataCatalogued"],
            },
        ]);
    });

    test("with the add-on on, exactly the three imports carry the exclusion", () => {
        const s = assetDataCatalogSynth("commercial", {
            mutate: withPreviews,
            mutateKey: "triggerExclusionsOn",
        });
        const byWorkflow = overridesByWorkflow(s);
        for (const id of EXCLUDED) expect(byWorkflow[id]).toEqual(["dataCatalogued"]);
        const others = Object.entries(byWorkflow).filter(
            ([id, value]) => !EXCLUDED.includes(id) && value !== undefined
        );
        expect(others).toEqual([]);
    });

    test("with the add-on off, the three imports send an empty list", () => {
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                disableAssetDataCatalog(c);
                withPreviews(c);
            },
            mutateKey: "triggerExclusionsOff",
        });
        const byWorkflow = overridesByWorkflow(s);
        for (const id of EXCLUDED) expect(byWorkflow[id]).toEqual([]);
    });
});
