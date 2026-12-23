/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import {
    buildKeywordFilters,
    buildKeywordSearchRequest,
    buildNlpSearchRequest,
} from "./searchRequestBuilders";
import type { SearchQuery } from "../types";

const query = (filters: Record<string, any> = {}): SearchQuery =>
    ({
        query: "",
        filters,
        metadataFilters: [],
        sort: [],
        pagination: { from: 0, size: 25 },
    } as unknown as SearchQuery);

describe("the capability filter in the keyword search request (#3001)", () => {
    it("sends the selected ids as assetCapabilities and never as a query_string clause", () => {
        const q = query({ assetCapabilities: { values: ["alphaCap", "betaCap"] } });
        const request = buildKeywordSearchRequest(q);
        expect(request.assetCapabilities).toEqual(["alphaCap", "betaCap"]);
        expect(JSON.stringify(buildKeywordFilters(q))).not.toContain("assetCapabilities");
    });

    it("sends nothing when no capability is selected", () => {
        expect(buildKeywordSearchRequest(query()).assetCapabilities).toBeUndefined();
        expect(
            buildKeywordSearchRequest(query({ assetCapabilities: null })).assetCapabilities
        ).toBeUndefined();
        expect(
            buildKeywordSearchRequest(query({ assetCapabilities: { values: [] } }))
                .assetCapabilities
        ).toBeUndefined();
    });

    it("sends nothing for a files-only search, where no record carries a capability", () => {
        const request = buildKeywordSearchRequest(
            query({
                _rectype: { label: "file", value: "file" },
                assetCapabilities: { values: ["alphaCap"] },
            })
        );
        expect(request.assetCapabilities).toBeUndefined();
    });

    it("is not part of a natural-language request", () => {
        const body = buildNlpSearchRequest(
            { ...query({ assetCapabilities: { values: ["alphaCap"] } }), query: "pump" },
            { includeOpenSearchConstraints: true }
        );
        expect(JSON.stringify(body)).not.toContain("alphaCap");
    });
});
