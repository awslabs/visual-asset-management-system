/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The add-on lane of the run-time bucket access (#3315): common/addonRuntimeBucketAccess.ts and
 * `tagRuntimeBucketAddonAccess` (helper/security.ts).
 * - the registry ships empty, so no generated policy or role tag changes on development;
 * - only contributions whose add-on is enabled reach the context, without their `enabled` function;
 * - an add-on role tag lands on the role and in the tags the IAM role bundle lists (`runtimeBucketAccessTagsOf`),
 *   only while app.assetBuckets.runtimeRegistration is on;
 * - a tag key or value core's tags or a policy may not hold is refused when synthesizing.
 */

import { Stack } from "aws-cdk-lib";
import { newTestApp } from "../support/testApp";
import * as iam from "aws-cdk-lib/aws-iam";
import {
    RUNTIME_BUCKET_ADDON_CONTRIBUTIONS,
    RuntimeBucketAddonContribution,
    enabledRuntimeBucketContributions,
} from "../../common/addonRuntimeBucketAccess";
import {
    recordRuntimeBucketSwitch,
    runtimeBucketAccessTagsOf,
    tagRuntimeBucketAccess,
    tagRuntimeBucketAddonAccess,
} from "../../lib/helper/security";

const EXAMPLE: RuntimeBucketAddonContribution = {
    id: "Example",
    tagKey: "vams:assetBucketsExample",
    enabled: (config) => (config as unknown as { on?: boolean }).on === true,
    objectStatements: [
        {
            name: "Write",
            tagValues: ["write"],
            actions: ["s3:PutObject"],
            resourceSuffixes: ["*/example/*"],
            requireBucketOwnerFullControl: true,
        },
    ],
};

function roleIn(runtimeBuckets: boolean) {
    const app = newTestApp();
    const stack = new Stack(app, "Probe");
    const role = new iam.Role(stack, "Role", {
        assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
    });
    // The switch as the core stack records it, set through the exported recorder.
    recordRuntimeBucketSwitch(app, {
        app: { assetBuckets: { runtimeRegistration: { enabled: runtimeBuckets } } },
    } as never);
    return { app, role };
}

describe("run-time bucket add-on lane", () => {
    test("lists the catalog's contribution only, and only with its add-on on", () => {
        expect(RUNTIME_BUCKET_ADDON_CONTRIBUTIONS.map((c) => c.id)).toEqual(["Catalog"]);
        expect(enabledRuntimeBucketContributions({ app: { addons: {} } } as never)).toEqual([]);
        expect(
            enabledRuntimeBucketContributions({
                app: { addons: { useAssetDataCatalog: { enabled: false } } },
            } as never)
        ).toEqual([]);
        expect(
            enabledRuntimeBucketContributions({
                app: { addons: { useAssetDataCatalog: { enabled: true } } },
            } as never).map((c) => c.id)
        ).toEqual(["Catalog"]);
    });

    test("only enabled contributions reach the context, as plain data", () => {
        expect(enabledRuntimeBucketContributions({ on: false } as never, [EXAMPLE])).toEqual([]);
        const [entry] = enabledRuntimeBucketContributions({ on: true } as never, [EXAMPLE]);
        expect(entry).not.toHaveProperty("enabled");
        expect(JSON.parse(JSON.stringify(entry))).toEqual(entry);
        expect(entry).toMatchObject({ id: "Example", tagKey: "vams:assetBucketsExample" });
    });

    test("an add-on tag is listed with the core tags while the switch is on", () => {
        const { app, role } = roleIn(true);
        tagRuntimeBucketAccess(role, "read");
        tagRuntimeBucketAddonAccess(role, "vams:assetBucketsExample", "write");
        expect(runtimeBucketAccessTagsOf(app).get(role.node.path)).toEqual({
            "vams:assetBucketsRead": "true",
            "vams:assetBucketsExample": "write",
        });
    });

    test("an add-on tag alone is still listed for a pre-created role", () => {
        const { app, role } = roleIn(true);
        tagRuntimeBucketAddonAccess(role, "vams:assetBucketsExample", "stage");
        expect(runtimeBucketAccessTagsOf(app).get(role.node.path)).toEqual({
            "vams:assetBucketsExample": "stage",
        });
    });

    test("nothing is tagged or listed with the switch off", () => {
        const { app, role } = roleIn(false);
        tagRuntimeBucketAddonAccess(role, "vams:assetBucketsExample", "write");
        expect(runtimeBucketAccessTagsOf(app).size).toBe(0);
    });

    test.each([
        ["vams:assetBucketsWrite", "true"],
        ["vams:assetBucketsRead", "true"],
        ["vams:stackname", "x"],
        ["aws:Example", "write"],
        ["vams:assetBucketsExample", "Write*"],
        ["vams:assetBucketsExample", ""],
    ])("%s=%s is refused", (key, value) => {
        const { role } = roleIn(true);
        expect(() => tagRuntimeBucketAddonAccess(role, key, value)).toThrow();
    });
});
