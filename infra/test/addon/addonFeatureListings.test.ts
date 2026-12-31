/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The listing Lambdas learn which add-ons the deployment builds.
 *
 * The constraint editor's lists (`GET /auth/constraints/permissionObjects`, `GET /auth/routes/api`),
 * the allowed-route check (`GET /auth/routes/api/allowed`) and the constraint and template validation
 * leave out the object types and routes of an add-on that is not deployed. They read the add-on
 * switches AddonBuilderNestedStack enabled from `ADDON_FEATURES_ENABLED`, which the core stack sets on
 * exactly those three Lambdas: empty with every add-on off, and the switches of each add-on that is on.
 * The backend reads the same name (`backend/backend/common/addonFeatures.py`), and its switch names
 * are the ADDON_APP_FEATURES values.
 */

import * as fs from "fs";
import * as path from "path";
import { ADDON_APP_FEATURES, ADDON_FEATURES_ENABLED_ENV } from "../../common/addonAppFeatures";
import {
    ALL_TEMPLATES,
    SynthResult,
    TemplateName,
    handlerOf,
    synthTemplate,
} from "../support/templateSynth";
import { VAMS_APP_FEATURES as CORE_FEATURES } from "../../common/vamsAppFeatures";
import { enableEdh } from "./edh/support/edhSynth";
import { addonObjectTypeFeatures } from "./support/addonBackendConstants";
import { enableRouteContributingAddons } from "./support/addonTestHooks";

const LISTING_HANDLERS = [
    "handlers.auth.routes.lambda_handler",
    "handlers.auth.authConstraintsService.lambda_handler",
    "handlers.auth.authConstraintsTemplateService.lambda_handler",
];

const ADDON_FEATURES_PY = path.resolve(
    __dirname,
    "../../../backend/backend/common/addonFeatures.py"
);

// Full-app synths: the three shipped templates and commercial hybrids.
jest.setTimeout(600_000);

/** handler -> the value each listing Lambda carries, and every other Lambda that carries one. */
function listingEnvironment(s: SynthResult): {
    listing: Record<string, string | undefined>;
    others: string[];
} {
    const listing: Record<string, string | undefined> = {};
    const others: string[] = [];
    for (const fn of s.ofType("AWS::Lambda::Function")) {
        const value = fn.properties.Environment?.Variables?.[ADDON_FEATURES_ENABLED_ENV];
        const handler = handlerOf(fn);
        if (LISTING_HANDLERS.includes(handler)) {
            expect(listing[handler]).toBeUndefined();
            listing[handler] = value;
        } else if (value !== undefined) {
            others.push(`${fn.stack}/${fn.logicalId}`);
        }
    }
    return { listing, others };
}

const auditSearchOff = (c: any) => {
    c.app.auditLogging.search.enabled = false;
};

const uploadSessionsOff = (c: any) => {
    c.app.uploadSessions.enabled = false;
};

const vectorSearchOff = (c: any) => {
    c.app.vectorSearch.enabled = false;
};

// The core switches the commercial template publishes in the list: audit log search, resumable upload
// sessions (app.uploadSessions.enabled) and natural-language search (app.vectorSearch.enabled), all on there.
const COMMERCIAL_CORE = [
    CORE_FEATURES.AUDITLOGSEARCH,
    CORE_FEATURES.UPLOADSESSIONS,
    CORE_FEATURES.VECTORSEARCH,
];

// What each shipped template publishes with no add-on: GovCloud has audit log search but ships
// vector search off, and EU Sovereign ships audit log search and vector search off. All three ship upload
// sessions on.
const SHIPPED: Record<TemplateName, string> = {
    commercial: COMMERCIAL_CORE.join(","),
    govcloud: [CORE_FEATURES.AUDITLOGSEARCH, CORE_FEATURES.UPLOADSESSIONS].join(","),
    eusovereign: CORE_FEATURES.UPLOADSESSIONS,
};

const expectEveryListingLambda = (s: SynthResult, value: string) => {
    const { listing, others } = listingEnvironment(s);
    expect(listing).toEqual(Object.fromEntries(LISTING_HANDLERS.map((h) => [h, value])));
    expect(others).toEqual([]);
};

describe("the add-on switches reach the listing Lambdas", () => {
    // Audit log search (a core feature gated by the same list) is on in the commercial and GovCloud
    // templates and off in the EU Sovereign one, where Logs Insights is not available. Natural-language
    // search, the other one, is on in the commercial template only.
    test.each(ALL_TEMPLATES)(
        "%s as shipped: each of the three carries the variable, with no add-on",
        (name: TemplateName) => {
            expectEveryListingLambda(synthTemplate(name), SHIPPED[name]);
        }
    );

    test("audit log search switched off: the variable leaves out its switch only", () => {
        expectEveryListingLambda(
            synthTemplate("commercial", { mutate: auditSearchOff, mutateKey: "auditSearchOff" }),
            [CORE_FEATURES.UPLOADSESSIONS, CORE_FEATURES.VECTORSEARCH].join(",")
        );
    });

    test("upload sessions switched off: the variable leaves out UPLOADSESSIONS only", () => {
        expectEveryListingLambda(
            synthTemplate("commercial", {
                mutate: uploadSessionsOff,
                mutateKey: "uploadSessionsOff",
            }),
            [CORE_FEATURES.AUDITLOGSEARCH, CORE_FEATURES.VECTORSEARCH].join(",")
        );
    });

    test("natural-language search switched off: the variable leaves out VECTORSEARCH only", () => {
        expectEveryListingLambda(
            synthTemplate("commercial", { mutate: vectorSearchOff, mutateKey: "vectorSearchOff" }),
            [CORE_FEATURES.AUDITLOGSEARCH, CORE_FEATURES.UPLOADSESSIONS].join(",")
        );
    });

    test("run-time bucket registration switched on: the variable adds RUNTIMEBUCKETS", () => {
        expectEveryListingLambda(
            synthTemplate("commercial", {
                mutate: (c: any) => {
                    c.app.assetBuckets.runtimeRegistration = {
                        enabled: true,
                        regions: [],
                        maxBuckets: 25,
                    };
                },
                mutateKey: "runtimeBucketsOn",
            }),
            // In build order: audit log search, run-time bucket registration, upload sessions, natural-language search.
            [
                CORE_FEATURES.AUDITLOGSEARCH,
                CORE_FEATURES.RUNTIMEBUCKETS,
                CORE_FEATURES.UPLOADSESSIONS,
                CORE_FEATURES.VECTORSEARCH,
            ].join(",")
        );
    });

    test("with EDH Workstations on: its switch", () => {
        expectEveryListingLambda(
            synthTemplate("commercial", { mutate: enableEdh, mutateKey: "edhWorkstationsEnabled" }),
            [ADDON_APP_FEATURES.EDH_WORKSTATIONS, ...COMMERCIAL_CORE].join(",")
        );
    });

    test("with every route-contributing add-on and feature on: every switch, in build order", () => {
        expectEveryListingLambda(
            synthTemplate("commercial", {
                mutate: enableRouteContributingAddons,
                mutateKey: "routeContributingAddons",
            }),
            [
                ADDON_APP_FEATURES.PHYSNA_ADDON,
                ADDON_APP_FEATURES.EDH_WORKSTATIONS,
                ADDON_APP_FEATURES.EDH_CONTAINERS,
                ADDON_APP_FEATURES.EDH_AMI_RECIPES,
                ADDON_APP_FEATURES.MIRIS_ADDON,
                ...COMMERCIAL_CORE,
            ].join(",")
        );
    });
});

/** The object types of the admin role's seeded add-on constraints in a synth, in seeding order. */
function seededAdminAddonTypes(s: SynthResult): string[] {
    const addonTypes = addonObjectTypeFeatures();
    const seeded: { index: number; type: string }[] = [];
    for (const resource of s.ofType("Custom::AWS")) {
        const text = SynthResult.flatten(resource.properties.Create ?? resource.properties.Update);
        if (!text.includes('"constraintId"')) continue;
        const payload = JSON.parse(text);
        const item = payload.parameters?.Item;
        const index = /_initializationadmin_(\d+)$/.exec(String(payload.physicalResourceId?.id));
        if (!item?.constraintId || !index) continue;
        if (item.objectType.S in addonTypes) {
            seeded.push({ index: Number(index[1]), type: item.objectType.S });
        }
    }
    return seeded.sort((a, b) => a.index - b.index).map((s) => s.type);
}

describe("the admin role's seeded add-on constraints follow the same switches", () => {
    // A seeded constraint on a type the listings do not offer opens in the editor as not offered,
    // so the admin role is seeded a type exactly when the deployment publishes its switch
    // (ADDON_CONSTRAINT_OBJECT_TYPE_FEATURES in backend common/addonConstants.py).
    const published = (s: SynthResult): Set<string> =>
        new Set(
            (listingEnvironment(s).listing[LISTING_HANDLERS[0]] ?? "")
                .split(",")
                .filter((feature) => feature !== "")
        );
    const offeredTypes = (s: SynthResult): string[] => {
        const features = addonObjectTypeFeatures();
        const on = published(s);
        return Object.keys(features).filter((type) => on.has(features[type]));
    };

    test.each([
        ["as shipped", () => synthTemplate("commercial"), []],
        [
            "with EDH Workstations on and container jobs off",
            () =>
                synthTemplate("commercial", {
                    mutate: enableEdh,
                    mutateKey: "edhWorkstationsEnabled",
                }),
            ["edhWorkstation", "edhImage", "edhCapacityReservation"],
        ],
        [
            "with every route-contributing add-on and feature on",
            () =>
                synthTemplate("commercial", {
                    mutate: enableRouteContributingAddons,
                    mutateKey: "routeContributingAddons",
                }),
            ["edhWorkstation", "edhImage", "edhCapacityReservation", "edhContainer"],
        ],
    ])("%s: each offered type is seeded once, and no other", (_label, synth, expected) => {
        const s = synth();
        // Control: the offered set the switches give is the one the case names.
        expect(offeredTypes(s)).toEqual(expect.arrayContaining(expected as string[]));
        expect(offeredTypes(s)).toHaveLength((expected as string[]).length);
        expect(seededAdminAddonTypes(s)).toEqual(expected);
    });
});

describe("the backend reads the same variable and switch names", () => {
    // Read inside each test, so a missing file fails the test that needs it, not the whole file.
    const backendSource = () => fs.readFileSync(ADDON_FEATURES_PY, "utf-8");

    test("the variable name", () => {
        expect(backendSource()).toMatch(
            new RegExp(`^ADDON_FEATURES_ENABLED_ENV = "${ADDON_FEATURES_ENABLED_ENV}"$`, "m")
        );
    });

    test("the audit log search switch name mirrors VAMS_APP_FEATURES.AUDITLOGSEARCH", () => {
        expect(backendSource()).toMatch(
            new RegExp(`^CORE_FEATURE_AUDIT_LOG_SEARCH = "${CORE_FEATURES.AUDITLOGSEARCH}"$`, "m")
        );
    });

    test("the natural-language search switch name mirrors VAMS_APP_FEATURES.VECTORSEARCH", () => {
        expect(backendSource()).toMatch(
            new RegExp(`^CORE_FEATURE_VECTOR_SEARCH = "${CORE_FEATURES.VECTORSEARCH}"$`, "m")
        );
    });

    test("the run-time bucket switch name mirrors VAMS_APP_FEATURES.RUNTIMEBUCKETS", () => {
        expect(backendSource()).toMatch(
            new RegExp(`^CORE_FEATURE_RUNTIME_BUCKETS = "${CORE_FEATURES.RUNTIMEBUCKETS}"$`, "m")
        );
    });

    test("the upload sessions switch name mirrors VAMS_APP_FEATURES.UPLOADSESSIONS", () => {
        expect(backendSource()).toMatch(
            new RegExp(`^CORE_FEATURE_UPLOAD_SESSIONS = "${CORE_FEATURES.UPLOADSESSIONS}"$`, "m")
        );
    });

    test("one ADDON_FEATURE_* constant per ADDON_APP_FEATURES member, and no other", () => {
        const declared = [
            ...backendSource().matchAll(/^ADDON_FEATURE_[A-Z0-9_]+ = "([A-Z0-9_]+)"$/gm),
        ].map((m) => m[1]);
        expect(declared.length).toBeGreaterThan(0);
        expect([...declared].sort()).toEqual(Object.values(ADDON_APP_FEATURES).sort());
    });
});
