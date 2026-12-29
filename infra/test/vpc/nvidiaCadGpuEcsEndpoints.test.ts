/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The native CAD converter of 3D Basic Conversion runs by default on NVIDIA GPU instances of an Amazon EC2
 * compute environment in the isolated subnets (issue 2852). An instance's ECS agent registers with the
 * cluster through the Amazon ECS, ECS Agent and ECS Telemetry interface endpoints, so the VPC builder
 * creates all three for it, and creates none of them for the CPU-only (Fargate) mode or with the
 * converter off.
 */

import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import { VPCBuilderNestedStack } from "../../lib/nestedStacks/vpc/vpcBuilder-nestedStack";
import commercialTemplate from "../../config/config.template.commercial.json";
import { newTestApp } from "../support/testApp";

type Mode = "off" | "gpu" | "cpuOnly";

function endpointServices(mode: Mode): string[] {
    const c: any = JSON.parse(JSON.stringify(commercialTemplate));
    c.env.account = "123456789012";
    c.env.region = "us-east-1";
    c.env.partition = "aws";
    c.env.coreStackName = "vams-test-us-east-1";
    c.env.loadContextIgnoreVPCStacks = false;
    c.app.baseStackName = "vams-test";
    c.app.useWaf = false;
    c.app.addStackCloudTrailLogs = false;
    c.app.openSearch.useServerless.enabled = false;
    c.app.useLocationService.enabled = false;
    c.app.useGlobalVpc.enabled = true;
    c.app.pipelines.useConversion3dBasic.enabled = true;
    c.app.pipelines.useConversion3dBasic.batchTier = { enabled: true };
    c.app.pipelines.useConversion3dBasic.nvidiaCadConverter = {
        enabled: mode !== "off",
        cpuOnlyWithLicense: mode === "cpuOnly",
    };
    c.enableCdkNag = false;
    c.dockerDefaultPlatform = "";
    c.resourceNamesSSMParamPrefix = "/vams-test-us-east-1/resourceNames";
    const config = c as Config.Config;
    Service.SetConfig(config);
    const app = newTestApp();
    const parent = new cdk.Stack(app, "ParentStack", {
        env: { account: "123456789012", region: "us-east-1" },
    });
    const stack = new VPCBuilderNestedStack(parent, "VPCBuilder", { config });
    const endpoints = Template.fromStack(stack).findResources("AWS::EC2::VPCEndpoint");
    return Object.values<any>(endpoints).map((e) => JSON.stringify(e.Properties.ServiceName));
}

const has = (services: string[], suffix: string) => services.some((s) => s.includes(suffix));

describe("ECS endpoints for the native CAD GPU compute", () => {
    test("GPU mode creates the ECS, ECS Agent and ECS Telemetry endpoints", () => {
        const s = endpointServices("gpu");
        expect(s.some((x) => /\.ecs"?$/.test(x))).toBe(true);
        expect(has(s, "ecs-agent")).toBe(true);
        expect(has(s, "ecs-telemetry")).toBe(true);
    });

    test.each<Mode>(["cpuOnly", "off"])("%s creates none of the three", (mode) => {
        const s = endpointServices(mode);
        expect(has(s, "ecs-agent")).toBe(false);
        expect(has(s, "ecs-telemetry")).toBe(false);
    });
});
