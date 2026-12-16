/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #1932: the GovCloud and EU Sovereign templates ship a placeholder ALB certificate ARN
 * (`arn:aws-us-gov:acm:<REGION>:<ACCOUNTID>:certificate/<CERTIFICATEID>`). It used to pass configuration
 * validation and fail only at deploy. getConfig() and the ConfigBuilder now refuse an ARN that is not an
 * ACM certificate in the deployment's partition and Region, and warn about an example domain.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import { newTestApp } from "../support/testApp";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const ARN_ERROR =
    /^Configuration Error: app\.useAlb\.certificateArn must be the ARN of an ACM certificate/;
const CERT_ID = "0123abcd-0123-abcd-0123-0123456789ab";

type Cell = [string, any, string, string];
const CELLS: Cell[] = [
    ["govcloud", govcloudTemplate, "aws-us-gov", "us-gov-west-1"],
    ["eusovereign", eusovereignTemplate, "aws-eusc", "eusc-de-east-1"],
];

function albConfig(
    template: any,
    partition: string,
    region: string,
    arn: string,
    host: string
): any {
    const config = JSON.parse(JSON.stringify(template));
    config.env.account = "123456789012";
    config.env.region = region;
    config.env.partition = partition;
    config.app.baseStackName = "vamstest";
    config.app.useAlb.enabled = true;
    config.app.useAlb.domainHost = host;
    config.app.useAlb.certificateArn = arn;
    return config;
}

function resolve(config: any): () => Config.Config {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

const builderFlags = (config: any) =>
    evaluateRules(config).some((r) => r.id === "alb-certificate-arn");

describe.each(CELLS)("ALB certificate ARN validation, %s", (_name, template, partition, region) => {
    const valid = `arn:${partition}:acm:${region}:123456789012:certificate/${CERT_ID}`;

    test("the template's own placeholder ARN is refused", () => {
        const placeholder = template.app.useAlb.certificateArn;
        expect(placeholder).toContain("<");
        const config = albConfig(template, partition, region, placeholder, "vams.corp.test");
        expect(resolve(config)).toThrow(ARN_ERROR);
        expect(builderFlags(config)).toBe(true);
    });

    test("an ARN from another Region is refused", () => {
        const other = `arn:${partition}:acm:us-west-1:123456789012:certificate/${CERT_ID}`;
        const config = albConfig(template, partition, region, other, "vams.corp.test");
        expect(resolve(config)).toThrow(ARN_ERROR);
        expect(builderFlags(config)).toBe(true);
    });

    test("an ARN from another partition is refused", () => {
        const other = `arn:aws:acm:${region}:123456789012:certificate/${CERT_ID}`;
        const config = albConfig(template, partition, region, other, "vams.corp.test");
        expect(resolve(config)).toThrow(ARN_ERROR);
        expect(builderFlags(config)).toBe(true);
    });

    test("a valid ARN in the deployment's partition and Region is accepted (control)", () => {
        const config = albConfig(template, partition, region, valid, "vams.corp.test");
        expect(resolve(config)).not.toThrow(ARN_ERROR);
        expect(builderFlags(config)).toBe(false);
    });

    test("an example domain host warns and is not an error", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        try {
            const config = albConfig(template, partition, region, valid, "vams1.example.com");
            expect(resolve(config)).not.toThrow(ARN_ERROR);
            expect(
                warn.mock.calls.some((call) => String(call[0]).includes("app.useAlb.domainHost"))
            ).toBe(true);
        } finally {
            warn.mockRestore();
        }
    });
});
