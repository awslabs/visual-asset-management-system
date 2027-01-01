/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    CORE_JOB_KIND_DEPLOYMENTS,
    JobKindDeployment,
    mergeJobKindDeployments,
} from "../../common/jobKinds";
import { ADDON_JOB_KIND_DEPLOYMENTS } from "../../common/addonJobKinds";
import { CUSTOM_JOB_KIND_DEPLOYMENTS } from "../../common/customJobKinds";

/**
 * The deploy-side lanes of the job kinds (core, add-on, custom), merged like the other lanes:
 * in that order, fail closed on a malformed id, an id outside its lane or a repeated id.
 */
const entry = (kindId: string): JobKindDeployment => ({ kindId, grant: () => undefined });

describe("job kind deployment lanes", () => {
    test("the shipped lanes merge (their content is not pinned, so the first kind does not break this)", () => {
        const merged = mergeJobKindDeployments(
            CORE_JOB_KIND_DEPLOYMENTS,
            ADDON_JOB_KIND_DEPLOYMENTS,
            CUSTOM_JOB_KIND_DEPLOYMENTS
        );
        expect(merged.length).toBe(
            CORE_JOB_KIND_DEPLOYMENTS.length +
                ADDON_JOB_KIND_DEPLOYMENTS.length +
                CUSTOM_JOB_KIND_DEPLOYMENTS.length
        );
    });

    test("merges in the order core, add-on, custom", () => {
        const merged = mergeJobKindDeployments(
            [entry("core.A")],
            [entry("addon.B")],
            [entry("custom.C")]
        );
        expect(merged.map((e) => e.kindId)).toEqual(["core.A", "addon.B", "custom.C"]);
    });

    test("fails closed on a repeated id", () => {
        expect(() => mergeJobKindDeployments([entry("core.A"), entry("core.A")], [], [])).toThrow(
            /twice/
        );
    });

    test("fails closed on a kind outside its lane", () => {
        expect(() => mergeJobKindDeployments([], [], [entry("core.A")])).toThrow(/custom lane/);
        expect(() => mergeJobKindDeployments([entry("addon.A")], [], [])).toThrow(/core lane/);
    });

    test.each(["Test", "core", "core..A", "other.A", "core.a b", "x".repeat(70)])(
        "fails closed on the malformed id %s",
        (id) => {
            expect(() => mergeJobKindDeployments([entry(id)], [], [])).toThrow();
        }
    );

    test("the grant of each entry is the entry's own callback", () => {
        const calls: string[] = [];
        const merged = mergeJobKindDeployments(
            [{ kindId: "core.A", grant: () => calls.push("core.A") }],
            [{ kindId: "addon.B", grant: () => calls.push("addon.B") }],
            []
        );
        merged.forEach((e) => e.grant({} as any, {} as any));
        expect(calls).toEqual(["core.A", "addon.B"]);
    });
});
