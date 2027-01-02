/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * getConfig() warns about the Gaussian splat toolbox's GPU instance types the deployment Region does not
 * offer (#3089), while the pipeline is enabled: one warning for each type left out of its compute
 * environment, or one for a Region that offers none of them, where the deployment still goes ahead.
 *
 * getConfig() reads config/config.json from disk, so these tests mock fs.readFileSync to serve a chosen
 * template; every other read falls through to the real implementation (configPartitionValidation.test.ts
 * explains why jest.resetModules() must not be used here).
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const serveConfig = (configJson: unknown) => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (path: string, ...rest: unknown[]) => {
            if (typeof path === "string" && path.endsWith("config.json")) {
                return JSON.stringify(configJson);
            }
            return realReadFileSync(path, ...rest);
        }
    );
};

/** The splat-toolbox warnings getConfig() prints for the commercial template in `region`. */
const splatWarnings = (region: string, splatEnabled: boolean): string[] => {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = region;
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    config.app.useGlobalVpc.enabled = true;
    config.app.pipelines.useSplatToolbox.enabled = splatEnabled;
    serveConfig(config);
    const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
    Config.getConfig(newTestApp());
    return warn.mock.calls
        .map((call) => String(call[0]))
        .filter((message) => message.includes("useSplatToolbox"));
};

describe("getConfig() and the Gaussian splat toolbox's GPU types by Region", () => {
    afterEach(() => {
        jest.restoreAllMocks();
        (fs.readFileSync as unknown as jest.Mock).mockReset();
    });

    test("eu-west-1 warns about the two G6 types", () => {
        const warnings = splatWarnings("eu-west-1", true);
        expect(warnings).toHaveLength(2);
        expect(warnings[0]).toContain("leaves g6.4xlarge out of its GPU instance types");
        expect(warnings[1]).toContain("leaves g6.8xlarge out of its GPU instance types");
    });

    test("us-west-1 warns that the toolbox cannot run there and does not refuse the deployment", () => {
        const warnings = splatWarnings("us-west-1", true);
        expect(warnings).toHaveLength(1);
        expect(warnings[0]).toContain(
            "which offers none of the Gaussian splat toolbox's GPU instance types"
        );
    });

    test("us-east-1 offers every type: no warning", () => {
        expect(splatWarnings("us-east-1", true)).toEqual([]);
    });

    test("no warning while the pipeline is disabled", () => {
        expect(splatWarnings("eu-west-1", false)).toEqual([]);
    });
});
