/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The interface endpoints the Asset Data Catalog add-on adds to the VAMS VPC.
 *
 * `addonInterfaceEndpoints()` lists them and the VPC builder creates each one under its id. The Athena and
 * Glue endpoints exist only with the add-on on and every Lambda in the VPC; the Batch and ECR endpoints
 * only with the Fargate extractor, under the core ids so an endpoint a pipeline or another add-on created
 * is reused. The default configuration creates no VPC, NAT gateway or endpoint.
 */

import * as cdk from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../../config/config";
import * as Service from "../../../lib/helper/service-helper";
import { addonInterfaceEndpoints } from "../../../lib/nestedStacks/addon/addonVpcEndpoints";
import { VPCBuilderNestedStack } from "../../../lib/nestedStacks/vpc/vpcBuilder-nestedStack";
import { ACCOUNT, SynthResult, buildTemplateConfig } from "../../support/templateSynth";
import { newTestApp } from "../../support/testApp";
import { enableAssetDataCatalog } from "./support/assetDataCatalogSynth";

jest.setTimeout(300_000);

const CATALOG_ENDPOINTS: Record<string, string> = {
    AthenaEndpoint: "athena",
    GlueEndpoint: "glue",
};
const EXTRACTOR_ENDPOINTS: Record<string, string> = {
    BatchEndpoint: "batch",
    ECRAPIEndpoint: "ecr.api",
    ECRDockerEndpoint: "ecr.dkr",
};
const ALL_IDS = { ...CATALOG_ENDPOINTS, ...EXTRACTOR_ENDPOINTS };

const catalogConfig = (
    enabled: boolean,
    useForAllLambdas: boolean,
    useFargateExtractor: boolean
): Config.Config =>
    ({
        app: {
            useGlobalVpc: { enabled: true, useForAllLambdas },
            addons: {
                useAssetDataCatalog: { enabled, catalog: { useFargateExtractor } },
            },
        },
    } as unknown as Config.Config);

const idsOf = (config: Config.Config): string[] => addonInterfaceEndpoints(config).map((e) => e.id);

/** Every interface endpoint of the VPC stack built from the commercial template. */
const vpcEndpoints = (mutate: (c: any) => void): Array<{ logicalId: string; service: string }> => {
    const config = buildTemplateConfig("commercial", (c: any) => {
        mutate(c);
        c.app.useGlobalVpc.enabled = true;
        c.app.useGlobalVpc.addVpcEndpoints = true;
    });
    Service.SetConfig(config);
    const app = newTestApp();
    const root = new cdk.Stack(app, "AssetDataCatalogVpcEndpointsTest", {
        env: { account: ACCOUNT, region: config.env.region },
    });
    const vpcStack = new VPCBuilderNestedStack(root, "VPCBuilder", { config });
    const template = Template.fromStack(vpcStack);
    // The extractor adds no NAT gateway on its own (the isolated subnets reach the endpoints).
    return Object.entries<any>(template.findResources("AWS::EC2::VPCEndpoint"))
        .filter(([, r]) => r.Properties.VpcEndpointType === "Interface")
        .map(([logicalId, r]) => ({
            logicalId,
            service: SynthResult.flatten(r.Properties.ServiceName),
        }));
};

const onlyCatalogVpc = (c: any) => {
    enableAssetDataCatalog(c);
    c.app.useGlobalVpc.useForAllLambdas = true;
};
const withExtractor = (c: any) => {
    enableAssetDataCatalog(c);
    c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
};

describe("addonInterfaceEndpoints", () => {
    test("adds the Athena and Glue endpoints with the add-on on and every Lambda in the VPC", () => {
        expect(idsOf(catalogConfig(true, true, false))).toEqual(Object.keys(CATALOG_ENDPOINTS));
    });

    test("adds neither with useForAllLambdas off or with the add-on off", () => {
        expect(idsOf(catalogConfig(true, false, false))).toEqual([]);
        expect(idsOf(catalogConfig(false, true, false))).toEqual([]);
        expect(idsOf(catalogConfig(false, true, true))).toEqual([]);
    });

    test("adds the Batch and ECR endpoints for the Fargate extractor, and none without it", () => {
        const endpoints = addonInterfaceEndpoints(catalogConfig(true, false, true));
        expect(endpoints.map((e) => e.id)).toEqual(Object.keys(EXTRACTOR_ENDPOINTS));
        expect(idsOf(catalogConfig(true, false, false))).toEqual([]);
    });

    test("with the extractor on and every Lambda in the VPC, all five ids are listed", () => {
        expect(idsOf(catalogConfig(true, true, true)).sort()).toEqual(Object.keys(ALL_IDS).sort());
    });

    test("with EDH containers and the extractor on, BatchEndpoint is listed twice", () => {
        const config = catalogConfig(true, false, true) as any;
        config.app.addons.useEdhWorkstations = {
            enabled: true,
            containers: { enabled: true },
            amiBuilds: { enabled: false },
        };
        expect(idsOf(config).filter((id) => id === "BatchEndpoint")).toHaveLength(2);
    });
});

describe("the VPC stack with the data catalog endpoints", () => {
    const all = (c: any) => {
        enableAssetDataCatalog(c);
        c.app.useGlobalVpc.useForAllLambdas = true;
        c.app.addons.useAssetDataCatalog.catalog.useFargateExtractor = true;
    };

    test.each(Object.entries(ALL_IDS))(
        "emits %s once, with a logical id built from that id, for the %s service",
        (id, suffix) => {
            const found = vpcEndpoints(all).filter((e) => e.service.endsWith(`.${suffix}`));
            expect(found).toHaveLength(1);
            expect(found[0].logicalId.startsWith(id)).toBe(true);
        }
    );

    test("with a pipeline that creates the Batch endpoint, the VPC still has one per service", () => {
        const pipeline = (c: any) => {
            withExtractor(c);
            c.app.pipelines.usePreview3dThumbnail.enabled = true;
        };
        // Control: the pipeline alone creates the three endpoints.
        const alone = vpcEndpoints((c: any) => {
            enableAssetDataCatalog(c);
            c.app.pipelines.usePreview3dThumbnail.enabled = true;
        });
        for (const suffix of ["batch", "ecr.api", "ecr.dkr"]) {
            expect(alone.filter((e) => e.service.endsWith(`.${suffix}`))).toHaveLength(1);
        }
        const both = vpcEndpoints(pipeline);
        for (const suffix of ["batch", "ecr.api", "ecr.dkr"]) {
            const found = both.filter((e) => e.service.endsWith(`.${suffix}`));
            expect(found).toHaveLength(1);
            expect(
                found[0].logicalId.startsWith("Batch") || found[0].logicalId.startsWith("ECR")
            ).toBe(true);
        }
    });

    test("the Fargate extractor adds no NAT gateway and no ECS endpoint", () => {
        const config = buildTemplateConfig("commercial", (c: any) => {
            withExtractor(c);
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.addVpcEndpoints = true;
        });
        Service.SetConfig(config);
        const app = newTestApp();
        const root = new cdk.Stack(app, "AssetDataCatalogVpcNoNat", {
            env: { account: ACCOUNT, region: config.env.region },
        });
        const template = Template.fromStack(
            new VPCBuilderNestedStack(root, "VPCBuilder", { config })
        );
        expect(Object.keys(template.findResources("AWS::EC2::NatGateway"))).toEqual([]);
        const services = Object.values<any>(template.findResources("AWS::EC2::VPCEndpoint")).map(
            (r) => SynthResult.flatten(r.Properties.ServiceName)
        );
        expect(services.filter((s) => /\.ecs(-|$)/.test(s))).toEqual([]);
        expect(services.filter((s) => s.endsWith(".batch"))).toHaveLength(1);
    });

    test("with the add-on off, the VPC has none of the data catalog endpoints", () => {
        const found = vpcEndpoints((c: any) => {
            c.app.addons.useAssetDataCatalog.enabled = false;
            c.app.useGlobalVpc.useForAllLambdas = true;
        });
        expect(found.filter((e) => /\.(athena|glue)$/.test(e.service))).toEqual([]);
    });

    test("the Athena and Glue endpoints exist with the add-on and useForAllLambdas on", () => {
        const found = vpcEndpoints(onlyCatalogVpc);
        expect(found.filter((e) => /\.(athena|glue)$/.test(e.service))).toHaveLength(2);
    });

    test("with useForAllLambdas off, the Athena and Glue endpoints do not exist", () => {
        const found = vpcEndpoints((c: any) => {
            enableAssetDataCatalog(c);
            c.app.useGlobalVpc.useForAllLambdas = false;
        });
        expect(found.filter((e) => /\.(athena|glue)$/.test(e.service))).toEqual([]);
    });
});
