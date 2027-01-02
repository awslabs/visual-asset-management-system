/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { addonAssetTabs } from "../addonAssetTabs";
import { addonFeaturesEnabled } from "../addonFeatures";
import { addonRouteTable } from "../addonRoutes";
import { isDataCatalogTabVisible } from "./dataCatalogStatusCache";

jest.mock("../../services/APIService", () => ({ fetchAllowedApiRoutes: jest.fn() }));

test("the asset tab lane holds exactly the Data Catalog tab", () => {
    expect(addonAssetTabs).toHaveLength(1);
    expect(addonAssetTabs[0]).toMatchObject({ id: "assetDataCatalog", label: "Data Catalog" });
    expect(addonAssetTabs[0].isVisible).toBe(isDataCatalogTabVisible);
});

test("the route table holds the database page behind the switch", () => {
    const route = addonRouteTable.find((r) => r.path === "/databases/:databaseId/data-catalog");
    expect(route).toBeDefined();
    expect(route?.active).toBe("#/databases/");
    expect(route?.featuresEnabledRestriction).toEqual([
        addonFeaturesEnabled.ASSET_DATA_CATALOG_ADDON,
    ]);
});
