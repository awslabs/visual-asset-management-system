/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #1735 (D22): the Bucket Management page is mounted and linked on every deployment, under
 * "Admin - Data", and the web-route check decides who sees it. Only its actions carry the
 * RUNTIMEBUCKETS switch, so neither the route nor the link carries a restriction.
 */

import { routeTableFor } from "../routes";
import { entriesFor } from "../layout/navigationRegistry";

jest.mock("../services/APIService", () => ({}));

describe("Bucket Management route and navigation", () => {
    it("mounts /buckets with the switch off and on", () => {
        const route = (features: string[]) =>
            routeTableFor(features).find((entry) => entry.path === "/buckets");
        expect(route([])).toBeDefined();
        expect(route(["RUNTIMEBUCKETS"])).toBeDefined();
        expect(route([])?.featuresEnabledRestriction).toBeUndefined();
        expect(route([])?.active).toBe("#/buckets/");
    });

    it("links the page in Admin - Data without a switch", () => {
        const section: any = entriesFor("side", []).find(
            (entry: any) => entry.text === "Admin - Data"
        );
        const link = section?.items?.find((item: any) => item.text === "Bucket Management");
        expect(link).toEqual({ type: "link", text: "Bucket Management", href: "#/buckets/" });
    });
});
