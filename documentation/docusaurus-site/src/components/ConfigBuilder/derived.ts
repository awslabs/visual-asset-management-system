/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Derived-state engine.
 *
 * `getConfig()` rejects an invalid feature combination and names the offending fields rather than
 * rewriting the operator's configuration, so a change in deployment topology is never made on the
 * operator's behalf without their seeing it. Those rejections surface here as validation errors (see
 * `validation.ts`), and the VPC requirement is the worked example.
 *
 * `applyDerived()` carries the assignments `getConfig()` does make. Each one corresponds to a
 * normalization `getConfig()` performs, quoted by its warning text; an add-on's normalizations live
 * in its module under `addon/`, which `applyAddonDerived()` runs. Anything added must correspond to an
 * assignment `getConfig()` actually performs on the operator's config, and a normalization
 * `getConfig()` stops performing has to be deleted here — see the sync steps in the component README.
 * `ConfigBuilder.commitConfig()` funnels every field edit through it and shows the forced fields to
 * the user.
 *
 * The GovCloud CloudFront/Location constraints are not applied here: they are hard errors in
 * `getConfig()`, and flipping the operator's front-end choice would be fighting them. They surface as
 * validation errors, alongside the user-initiated "Apply GovCloud-safe defaults" action in the UI,
 * which is `applyGovCloudSafeDefaults()` below.
 *
 * The asset layout default (`{databaseId}/{assetId}` for a new registration, #1979) is not an assignment:
 * `getConfig()` leaves `assetLayout` unset and resolves it per registration (`assetLayoutOf`), because a
 * layout written into the configuration counts as the operator's choice. So nothing is applied here.
 *
 * The GPU instance types a commercial Region does not offer are not applied here either. `getConfig()`
 * (`checkGpuInstanceTypeOfferings`) leaves them out of a configured `instanceTypes` list that still names an
 * offered type, at synthesis only: the list in the configuration keeps them, so a change of Region gets them
 * back. `validation.ts` warns about them (`gpu-instance-types-partly-offered-*`) and checks the reduced lists
 * where a rule depends on them (the converter's memory, the Cosmos 3 Super intersection).
 *
 * `getConfig()` deletes a GR00T N1.5 block (the `modelsFinetune` key `RETIRED_GR00T_MODEL_KEY` names in
 * `config.ts`) that it does not refuse. The deletion is not mirrored here, because the builder never holds
 * that key: it has no import of an existing `config.json`, starts from a preset in `defaults.ts`, and
 * changes only the fields in `schema.ts`, none of which carries it. `validation.ts` keeps the refusal
 * (`gr00t-n1-5-removed`) as the rule-by-rule mirror of `GR00T_N1_5_REMOVED_ERROR`.
 */

import type { ConfigShape, DerivedChange } from "./types";
import { getByPath, setByPath } from "./pathUtils";
import { applyAddonDerived } from "./addon";
import {
    SYSTEM_GENAI_DEFAULT_TEMPERATURE,
    bedrockModelRejectsTemperature,
} from "./fields/bedrockModelFormats";

export interface DerivedResult {
    config: ConfigShape;
    changes: DerivedChange[];
}

/**
 * Apply implied state. Returns the config plus the list of fields that were forced, for visible
 * "auto-adjusted" feedback in the UI. Idempotent; the input is not mutated.
 */
export function applyDerived(input: ConfigShape): DerivedResult {
    const changes: DerivedChange[] = [];
    let config = applySystemGenAiTemperatureDefault(input, changes);
    config = applyAddonDerived(config, changes);
    return { config, changes };
}

/**
 * getConfig() resolves an absent `bedrockModels.inference.temperature` to null (none sent) when the
 * analysis or text model refuses a temperature (`BEDROCK_MODELS_WITHOUT_TEMPERATURE`), and 0.2
 * otherwise. The builder has no absent state for the field: each preset carries the 0.2 default, and a
 * cleared field is "". So when such a model is chosen and the field still holds one of those two, the
 * builder writes the null getConfig() would resolve. Any other number is the operator's own and is kept;
 * getConfig() refuses it, and validation.ts flags it (`system-genai-temperature-refused-by-model`).
 */
function applySystemGenAiTemperatureDefault(
    config: ConfigShape,
    changes: DerivedChange[]
): ConfigShape {
    const models = "app.pipelines.useSystemGenAiMetadata.bedrockModels";
    const temperature = getByPath(config, `${models}.inference.temperature`);
    if (temperature !== SYSTEM_GENAI_DEFAULT_TEMPERATURE && temperature !== "") return config;
    const refusing = ["analysisModelId", "textModelId"].find((field) =>
        bedrockModelRejectsTemperature(getByPath(config, `${models}.${field}`))
    );
    if (!refusing) return config;
    changes.push({
        path: `${models}.inference.temperature`,
        to: null,
        reason: `bedrockModels.${refusing} names a model that refuses a temperature, so none is sent (getConfig() resolves an absent temperature the same way).`,
    });
    return setByPath(
        config,
        "app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature",
        null
    );
}

/**
 * User-initiated helper for the GovCloud error case: flip the config to a
 * GovCloud-safe front-end posture (CloudFront off, ALB on, Location off, VPC on).
 * Returned as a new config; the caller decides when to invoke it.
 */
export function applyGovCloudSafeDefaults(input: ConfigShape): ConfigShape {
    let next = input;
    next = setByPath(next, "app.useGlobalVpc.enabled", true);
    next = setByPath(next, "app.useCloudFront.enabled", false);
    next = setByPath(next, "app.useAlb.enabled", true);
    next = setByPath(next, "app.useLocationService.enabled", false);
    return next;
}
