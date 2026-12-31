/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * System-wide availability of asset capabilities: resolved at synth from configuration, handed to the
 * Lambdas that add or list capabilities as VAMS_AVAILABLE_ASSET_CAPABILITIES. Driven by synthetic probe
 * capabilities behind different feature switches, so the mechanism is proved without a real one.
 *
 * An entry is available only while the feature switch it names is enabled (the lane's feature resolver)
 * and its optional `isAvailable` hook allows it; an entry with no switch declares `coreAvailability`.
 *
 * The add-on lane is mocked for the whole file:
 *  - `probePhysna` needs the PHYSNA_ADDON switch, resolved from the Physna add-on setting;
 *  - `probeEdh` needs the EDH_WORKSTATIONS switch, resolved from the EDH add-on setting;
 *  - `probeHooked` needs PHYSNA_ADDON and also a hook that is on only when Physna's tenant id is set;
 *  - `probeAlways` declares coreAvailability; `probeRetired` is retired.
 */

import { ADDON_APP_FEATURES } from "../../common/addonAppFeatures";
import { ALL_TEMPLATES, SynthResult, handlerOf, synthTemplate } from "../support/templateSynth";
import { enableRouteContributingAddons } from "../addon/support/addonTestHooks";

jest.mock("../../common/addonAssetCapabilities", () => {
    const entry = (id: string, overrides: Record<string, unknown>) => ({
        id,
        kind: "optIn",
        requiredFeature: null,
        coreAvailability: true,
        governingRoute: null,
        eligibility: {
            sameRegionBucketOnly: false,
            versionedBucketOnly: false,
            derivedRootOnly: false,
        },
        label: "x",
        description: "x",
        filesConsidered: ["x"],
        produces: ["x"],
        systemWorkflowIds: ["x"],
        removalEffect: "x",
        retired: false,
        allowedOnNewDatabases: false,
        ...overrides,
    });
    const feature = (name: string) => ({ requiredFeature: name, coreAvailability: false });
    return {
        ADDON_ASSET_CAPABILITIES: [
            entry("probePhysna", feature("PHYSNA_ADDON")),
            entry("probeEdh", feature("EDH_WORKSTATIONS")),
            entry("probeHooked", {
                ...feature("PHYSNA_ADDON"),
                isAvailable: (c: any) => c.app.addons.usePhysnaSync.tenantId === "hooked-tenant",
            }),
            entry("probeAlways", {}),
            entry("probeRetired", { retired: true }),
        ],
        ADDON_ASSET_CAPABILITY_FEATURE_RESOLVERS: {
            PHYSNA_ADDON: (c: any) => c.app.addons.usePhysnaSync.enabled === true,
            EDH_WORKSTATIONS: (c: any) => c.app.addons.useEdhWorkstations.enabled === true,
        },
    };
});

import {
    assetCapabilityAvailable,
    availableAssetCapabilities,
    availableAssetCapabilitiesEnvValue,
    VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV,
} from "../../lib/helper/assetCapabilityAvailability";
import { ASSET_CAPABILITIES } from "../../common/assetCapabilities";
import { buildTemplateConfig } from "../support/templateSynth";

const ENV_HANDLERS = [
    "createAsset.lambda_handler",
    "assetService.lambda_handler",
    "configService.lambda_handler",
    "createDatabase.lambda_handler",
    "databaseService.lambda_handler",
];

// Bucket sync creates databases and assets in process, one function per registered bucket and direction.
const BUCKET_SYNC_HANDLERS = [
    "sqsBucketSync.lambda_handler_created",
    "sqsBucketSync.lambda_handler_deleted",
];

const envValuesOf = (s: SynthResult): Record<string, string> => {
    const out: Record<string, string> = {};
    for (const suffix of ENV_HANDLERS) {
        const found = s
            .ofType("AWS::Lambda::Function")
            .filter((r) => handlerOf(r).endsWith(suffix));
        expect(found).toHaveLength(1);
        out[suffix] = SynthResult.flatten(
            found[0].properties.Environment?.Variables?.[VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV]
        );
    }
    for (const suffix of BUCKET_SYNC_HANDLERS) {
        const found = s
            .ofType("AWS::Lambda::Function")
            .filter((r) => handlerOf(r).endsWith(suffix));
        expect(found.length).toBeGreaterThan(0);
        const values = new Set(
            found.map((r) =>
                SynthResult.flatten(
                    r.properties.Environment?.Variables?.[VAMS_AVAILABLE_ASSET_CAPABILITIES_ENV]
                )
            )
        );
        expect(values.size).toBe(1);
        out[suffix] = [...values][0];
    }
    return out;
};

const setPhysna = (c: any, enabled: boolean, tenantId = "other-tenant") => {
    c.app.addons.usePhysnaSync.enabled = enabled;
    c.app.addons.usePhysnaSync.tenantId = tenantId;
};
const setEdh = (c: any, enabled: boolean) => {
    c.app.addons.useEdhWorkstations.enabled = enabled;
};
const configWith = (physna: boolean, edh: boolean, tenantId?: string) =>
    buildTemplateConfig("commercial", (c: any) => {
        setPhysna(c, physna, tenantId);
        setEdh(c, edh);
    });

describe("availableAssetCapabilities", () => {
    test("feature on: the capability that names it is available, the other is not", () => {
        const config = configWith(true, false);
        expect(availableAssetCapabilities(config)).toEqual(["probePhysna", "probeAlways"]);
        expect(availableAssetCapabilitiesEnvValue(config)).toBe("probePhysna,probeAlways");
    });

    test("feature off: the capability that names it is not available", () => {
        expect(availableAssetCapabilities(configWith(false, false))).toEqual(["probeAlways"]);
    });

    test("each capability follows its own feature switch", () => {
        expect(availableAssetCapabilities(configWith(false, true))).toEqual([
            "probeEdh",
            "probeAlways",
        ]);
        expect(availableAssetCapabilities(configWith(true, true))).toEqual([
            "probePhysna",
            "probeEdh",
            "probeAlways",
        ]);
    });

    test("the hook adds a condition on top of the feature, never replaces it", () => {
        expect(availableAssetCapabilities(configWith(true, false, "hooked-tenant"))).toContain(
            "probeHooked"
        );
        // Hook true, feature off: not available.
        expect(availableAssetCapabilities(configWith(false, false, "hooked-tenant"))).not.toContain(
            "probeHooked"
        );
        // Feature on, hook false: not available.
        expect(availableAssetCapabilities(configWith(true, false))).not.toContain("probeHooked");
    });

    test("an entry that declares coreAvailability needs no feature", () => {
        expect(availableAssetCapabilities(configWith(false, false))).toContain("probeAlways");
    });

    test("a retired entry is never available", () => {
        expect(availableAssetCapabilities(configWith(true, true))).not.toContain("probeRetired");
    });

    test("a switch with no resolver is never enabled (fail closed)", () => {
        const orphan = {
            ...ASSET_CAPABILITIES[0],
            id: "probeOrphan",
            requiredFeature: "NO_SUCH_SWITCH",
            coreAvailability: false,
        };
        expect(assetCapabilityAvailable(orphan, configWith(true, true))).toBe(false);
    });
});

describe("the variable on the Lambdas that add or list capabilities", () => {
    /** Feature names written by the feature-switch custom resources, read out of their Create payloads. */
    const features = (s: SynthResult): string[] =>
        s
            .ofType("Custom::AWS")
            .map((r) => SynthResult.flatten(r.properties.Create))
            .flatMap((create) => {
                const match = /"featureName":\{"S":"([A-Z0-9_]+)"\}/.exec(create);
                return match ? [match[1]] : [];
            });

    test("commercial, Physna feature on: it is on every Lambda and the switch is published with it", () => {
        const on = synthTemplate("commercial", {
            mutate: (c: any) => {
                enableRouteContributingAddons(c);
                setEdh(c, false);
                setPhysna(c, true);
            },
            mutateKey: "capabilityAvailabilityPhysnaOn",
            sharedCache: false,
        });
        for (const value of Object.values(envValuesOf(on))) {
            expect(value).toBe("probePhysna,probeAlways");
        }
        expect(features(on)).toContain(ADDON_APP_FEATURES.PHYSNA_ADDON);
    });

    test("commercial, every probe switch off: only the always-on probe remains", () => {
        const off = synthTemplate("commercial", {
            mutate: (c: any) => {
                setPhysna(c, false);
                setEdh(c, false);
            },
            mutateKey: "capabilityAvailabilityPhysnaOff",
            sharedCache: false,
        });
        for (const value of Object.values(envValuesOf(off))) {
            expect(value).toBe("probeAlways");
        }
        // Anti-vacuous: the feature rows were found at all.
        expect(features(off).length).toBeGreaterThan(0);
        expect(features(off)).not.toContain(ADDON_APP_FEATURES.PHYSNA_ADDON);
    });

    test.each(ALL_TEMPLATES.filter((name) => name !== "commercial"))(
        "%s template synthesizes with the variable on all three Lambdas",
        (name) => {
            const s = synthTemplate(name, { sharedCache: false });
            for (const value of Object.values(envValuesOf(s))) {
                expect(value.split(",")).toContain("probeAlways");
                expect(value).not.toContain("probeRetired");
            }
        }
    );
});
