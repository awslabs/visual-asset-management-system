/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/** usePipelineTemplateOverrides reads each pipeline's template list (the keys the wizard prefetch writes). */

import React from "react";
import { render, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { usePipelineTemplateOverrides, qk } from "./queries";

jest.mock("./pipelines", () => ({ listTemplates: jest.fn(), getTemplate: jest.fn() }));
jest.mock("./workflows", () => ({}));
jest.mock("./executions", () => ({}));
jest.mock("./databases", () => ({}));
jest.mock("./assets", () => ({}));

const svc = () => require("./pipelines");
let seen: Record<string, any[]> = {};

const Inner: React.FC<{ targets: any[] }> = ({ targets }) => {
    seen = usePipelineTemplateOverrides(targets);
    return null;
};

describe("usePipelineTemplateOverrides", () => {
    beforeEach(() => {
        jest.clearAllMocks();
        seen = {};
    });

    it("returns each template's overrides (an empty object for a template with none), keyed by pipeline", async () => {
        svc().listTemplates.mockImplementation(async (_db: string, pipelineId: string) =>
            pipelineId === "p1"
                ? [
                      true,
                      [
                          { templateId: "a" },
                          { templateId: "b", overrides: { inputFileFilters: { allow: ["*.x"] } } },
                      ],
                  ]
                : [false, "denied"]
        );
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const targets = [
            { databaseId: "db", pipelineId: "p1" },
            { databaseId: "db", pipelineId: "p2" },
        ];
        render(
            <QueryClientProvider client={client}>
                <Inner targets={targets} />
            </QueryClientProvider>
        );
        await waitFor(() => expect(seen["db:p1"]).toBeDefined());
        expect(seen["db:p1"]).toEqual([{}, { inputFileFilters: { allow: ["*.x"] } }]);
        // A list that failed is absent: the step resolves against the pipeline's own rules.
        expect(seen["db:p2"]).toBeUndefined();
    });

    it("reads the cache the prefetch wrote, without another request", async () => {
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        client.setQueryData(qk.templates("db", "p1"), [{ templateId: "a", overrides: { x: 1 } }]);
        render(
            <QueryClientProvider client={client}>
                <Inner targets={[{ databaseId: "db", pipelineId: "p1" }]} />
            </QueryClientProvider>
        );
        await waitFor(() => expect(seen["db:p1"]).toEqual([{ x: 1 }]));
    });
});
