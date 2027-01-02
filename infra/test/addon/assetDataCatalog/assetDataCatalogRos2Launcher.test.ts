/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The ROS 2 job launcher (`dataCatalogRos2Jobs`): with every compute sub-switch off there is no launcher function,
 * no route and no `ASSET_DATA_CATALOG_ROS2_JOBS` switch; with one on there is one function and role, two add-on
 * route-methods (outputs, promote; the rest is the core /jobs service, which may invoke this function only), the job environment the launcher reads, and grants that name their resources: SubmitJob on the
 * ROS 2 job definition and queue only, TerminateJob and TagResource only for this deployment's catalog jobs, the
 * auxiliary bucket under the ROS 2 job prefix only, asset-bucket writes without a delete.
 */

import { ADDON_APP_FEATURES } from "../../../common/addonAppFeatures";
import { assetDataCatalogRos2FeatureSwitches } from "../../../config/addon/assetDataCatalogRos2Config";
import { SynthResult } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const withSubswitches =
    (...names: string[]) =>
    (c: any) => {
        c.app.useGlobalVpc.enabled = true;
        const block = c.app.addons.useAssetDataCatalog;
        for (const name of names) block.ros2[name].enabled = true;
        if (names.length > 0) block.catalog.useFargateExtractor = true;
    };

const launcherFunctions = (s: SynthResult) =>
    s
        .ofType("AWS::Lambda::Function")
        .filter(
            (f) =>
                f.properties.Handler ===
                "handlers.addon.assetDataCatalog.dataCatalogRos2Jobs.lambda_handler"
        );

/** Every statement on the launcher role: its inline policy and, once that is full, CDK's overflow managed policy. */
const launcherStatements = (s: SynthResult): any[] => {
    const fn = launcherFunctions(s)[0];
    const roleRef = fn.properties.Role["Fn::GetAtt"][0];
    return ["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"]
        .flatMap((type) => s.ofType(type))
        .filter((p) => (p.properties.Roles || []).some((r: any) => r.Ref === roleRef))
        .flatMap((p) => p.properties.PolicyDocument.Statement);
};

const asArray = (value: any): any[] => (Array.isArray(value) ? value : [value]);
const text = (value: any) => JSON.stringify(value);

describe("every compute sub-switch off", () => {
    const s = assetDataCatalogSynth("commercial", {
        mutate: withSubswitches(),
        mutateKey: "ros2Launcher-off",
    });
    test("no launcher function, no add-on job route", () => {
        expect(launcherFunctions(s)).toEqual([]);
        const apis = s.ofType("AWS::ApiGateway::RestApi");
        expect(
            Object.keys(apis[0].properties.Body.paths).filter(
                (p) =>
                    p.includes("ros2-jobs") ||
                    p.startsWith("/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs")
            )
        ).toEqual([]);
    });

    test("the jobs service has no job kind function and the add-on switches list no ROS 2 kind", () => {
        const jobs = s
            .ofType("AWS::Lambda::Function")
            .filter((f) => f.properties.Handler === "handlers.jobs.jobsService.lambda_handler");
        expect(jobs).toHaveLength(1);
        const env = jobs[0].properties.Environment.Variables;
        expect(env.ADDON_JOB_KIND_FUNCTION_NAME).toBeUndefined();
        expect(text(env.ADDON_FEATURES_ENABLED)).not.toContain("ROS2_CONVERSION");
    });
});

describe("conversion on", () => {
    const s = assetDataCatalogSynth("commercial", {
        mutate: withSubswitches("conversion"),
        mutateKey: "ros2Launcher-conversion",
    });
    const statements = () => launcherStatements(s);

    test("one launcher function with the job environment it reads", () => {
        const fns = launcherFunctions(s);
        expect(fns).toHaveLength(1);
        const env = fns[0].properties.Environment.Variables;
        expect(env.CATALOG_ROS2_ENABLED_KINDS).toBe("conversion");
        expect(env.CATALOG_ROS2_CONVERSION_MAX_BYTES).toBeDefined();
        expect(env.CATALOG_ROS2_CAMERA_MAX_FRAMES).toBeUndefined();
        expect(env.ASSET_DATA_CATALOG_ROS2_JOB_DEFINITION_ARN).toBeDefined();
        expect(env.ASSET_DATA_CATALOG_ROS2_JOB_QUEUE_ARN).toBeDefined();
        expect(JSON.parse(text(env.ASSET_DATA_CATALOG_ROS2_JOB_TAGS))).toBeDefined();
        expect(env.ASSET_DATA_CATALOG_STATE_STORAGE_TABLE_NAME).toBeDefined();
        // Output links follow the core download's quarantine block, off here.
        expect(env.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBe("false");
        expect(env.COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME).toBeUndefined();
        expect(text(statements())).not.toContain("ComplianceAssetState");
    });

    test("two add-on route-methods (outputs, promote), no ros2-jobs path", () => {
        const apis = s.ofType("AWS::ApiGateway::RestApi");
        expect(apis).toHaveLength(1);
        const paths = apis[0].properties.Body.paths;
        expect(Object.keys(paths).filter((p) => p.includes("ros2-jobs"))).toEqual([]);
        const asset = "/addon/data-catalog/database/{databaseId}/assets/{assetId}/jobs";
        const pairs = Object.entries(paths)
            .filter(([p]) => p.startsWith(asset))
            .flatMap(([p, ops]: [string, any]) =>
                Object.keys(ops)
                    .filter((m) => m !== "options")
                    .map((m) => `${m.toUpperCase()} ${p}`)
            )
            .sort();
        expect(pairs).toEqual(
            [`GET ${asset}/{jobId}/outputs`, `POST ${asset}/{jobId}/promote`].sort()
        );
    });

    test("the jobs service may invoke the job function only, and knows its name and the switches", () => {
        const jobs = s
            .ofType("AWS::Lambda::Function")
            .filter((f) => f.properties.Handler === "handlers.jobs.jobsService.lambda_handler");
        expect(jobs).toHaveLength(1);
        const env = jobs[0].properties.Environment.Variables;
        expect(env.ADDON_JOB_KIND_FUNCTION_NAME).toBeDefined();
        expect(text(env.ADDON_FEATURES_ENABLED)).toContain("ASSET_DATA_CATALOG_ROS2_CONVERSION");
        const roleRef = jobs[0].properties.Role["Fn::GetAtt"][0];
        const statements = s
            .ofType("AWS::IAM::Policy")
            .filter((p) => (p.properties.Roles || []).some((r: any) => r.Ref === roleRef))
            .flatMap((p) => p.properties.PolicyDocument.Statement);
        const invoke = statements.filter((st) =>
            asArray(st.Action).includes("lambda:InvokeFunction")
        );
        expect(invoke).toHaveLength(1);
        expect(asArray(invoke[0].Action)).toEqual(["lambda:InvokeFunction"]);
        expect(text(invoke[0].Resource)).not.toContain('"*"');
        // No add-on permission besides the invoke reaches the jobs service.
        const actions = statements.flatMap((st) => asArray(st.Action));
        for (const forbidden of ["batch:SubmitJob", "batch:TerminateJob", "s3:PutObject"]) {
            expect(actions).not.toContain(forbidden);
        }
    });

    test("SubmitJob names the ROS 2 job definition and queue only", () => {
        const submit = statements().filter((st) => asArray(st.Action).includes("batch:SubmitJob"));
        expect(submit).toHaveLength(1);
        const resources = text(submit[0].Resource);
        expect(resources).toContain("AssetDataCatalogRos2");
        expect(resources).not.toContain("AssetDataCatalogExtract");
        expect(submit[0].Effect).toBe("Allow");
    });

    test("TerminateJob and TagResource are limited by this deployment's catalog job tags", () => {
        for (const action of ["batch:TerminateJob", "batch:TagResource"]) {
            const found = statements().filter((st) => asArray(st.Action).includes(action));
            expect(found).toHaveLength(1);
            const conditions = text(found[0].Condition);
            expect(conditions).toContain("vams:pipeline");
            expect(conditions).toContain("assetDataCatalog");
            expect(conditions).toContain("vams:stackname");
        }
    });

    test("no delete on any bucket, and the auxiliary grant is the ROS 2 job prefix only", () => {
        const all = statements();
        expect(
            all.filter((st) => asArray(st.Action).some((a: string) => /^s3:Delete/.test(a)))
        ).toEqual([]);
        const aux = all.filter(
            (st) =>
                asArray(st.Action).includes("s3:GetObject") &&
                text(st.Resource).includes("pipelines/system-asset-data-catalog/ros2/")
        );
        expect(aux).toHaveLength(1);
        const puts = all.filter((st) => asArray(st.Action).includes("s3:PutObject"));
        for (const put of puts) {
            if (!text(put.Resource).includes("pipelines/")) {
                expect(text(put.Condition)).toContain("bucket-owner-full-control");
            }
        }
    });

    // Round 4 (deploy smoke). Synth cannot prove a live policy: the handoff lists each of these as a live check.
    test("D1: TagResource names the job, this job definition (any revision) and this queue", () => {
        const tag = statements().filter((st) => asArray(st.Action).includes("batch:TagResource"));
        expect(tag).toHaveLength(1);
        const resources = asArray(tag[0].Resource).map(text);
        expect(resources).toHaveLength(4);
        expect(resources.some((r) => /:job\/\*/.test(r))).toBe(true);
        expect(resources.filter((r) => r.includes("AssetDataCatalogRos2"))).toHaveLength(2);
        expect(resources.some((r) => /:\*"/.test(r) && r.includes("AssetDataCatalogRos2"))).toBe(
            true
        );
        expect(resources.some((r) => r.includes("JobQueue"))).toBe(true);
        expect(text(tag[0].Resource)).not.toContain("AssetDataCatalogExtract");
        // The same resources SubmitJob is allowed on, plus the job itself.
        const submit = statements().find((st) => asArray(st.Action).includes("batch:SubmitJob"));
        for (const resource of asArray(submit.Resource).map(text)) {
            expect(resources).toContain(resource);
        }
    });

    test("D3: no object-tagging permission anywhere (the promote copy replaces tags with none)", () => {
        const tagging = statements().filter((st) =>
            asArray(st.Action).some((a: string) =>
                /^s3:(Get|Put)Object(Version)?Tagging$|^s3:\*$/.test(a)
            )
        );
        expect(tagging).toEqual([]);
    });

    test("D4: ListBucket on the auxiliary bucket, limited to the ROS 2 job prefix", () => {
        const list = statements().filter((st) => asArray(st.Action).includes("s3:ListBucket"));
        const aux = list.filter((st) =>
            String(text(st.Condition)).includes("pipelines/system-asset-data-catalog/ros2/")
        );
        expect(aux).toHaveLength(1);
        expect(asArray(aux[0].Action)).toEqual(["s3:ListBucket"]);
        expect(asArray(aux[0].Resource)).toHaveLength(1);
        expect(text(aux[0].Resource)).not.toContain("/*");
        expect(aux[0].Condition).toEqual({
            StringLike: { "s3:prefix": ["pipelines/system-asset-data-catalog/ros2/*"] },
        });
    });

    test("no wildcard trust: the launcher role trusts the Lambda service only", () => {
        const fn = launcherFunctions(s)[0];
        const role = s
            .ofType("AWS::IAM::Role")
            .find((r) => r.logicalId === fn.properties.Role["Fn::GetAtt"][0]);
        expect(text(role!.properties.AssumeRolePolicyDocument)).toContain("lambda.amazonaws.com");
        expect(text(role!.properties.AssumeRolePolicyDocument)).not.toContain('"*"');
    });
});

describe("conversion on with the quarantine block on", () => {
    const s = assetDataCatalogSynth("commercial", {
        mutate: (c: any) => {
            withSubswitches("conversion")(c);
            c.app.compliance.quarantineBlocksDownload = true;
        },
        mutateKey: "ros2Launcher-conversion-quarantine",
    });

    test("output links read the compliance state row with one GetItem", () => {
        const env = launcherFunctions(s)[0].properties.Environment.Variables;
        expect(env.COMPLIANCE_QUARANTINE_BLOCKS_DOWNLOAD).toBe("true");
        expect(env.COMPLIANCE_ASSET_STATE_STORAGE_TABLE_NAME).toBeDefined();
        const compliance = launcherStatements(s).filter((st) =>
            text(st.Resource).includes("ComplianceAssetState")
        );
        expect(compliance).toHaveLength(1);
        expect(asArray(compliance[0].Action)).toEqual(["dynamodb:GetItem"]);
    });
});

describe("the job routes' feature switch", () => {
    const config = (on: string[], enabled = true): any => ({
        app: {
            addons: {
                useAssetDataCatalog: {
                    enabled,
                    ros2: Object.fromEntries(
                        [
                            "healthStats",
                            "cameraExtraction",
                            "pointCloudExtraction",
                            "conversion",
                            "rangeReads",
                        ].map((name) => [name, { enabled: on.includes(name) }])
                    ),
                },
            },
        },
    });
    test("is published while any compute sub-switch is on, never for health statistics alone", () => {
        expect(assetDataCatalogRos2FeatureSwitches(config(["healthStats"]))).not.toContain(
            ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_JOBS
        );
        expect(assetDataCatalogRos2FeatureSwitches(config(["conversion"]))).toContain(
            ADDON_APP_FEATURES.ASSET_DATA_CATALOG_ROS2_JOBS
        );
        expect(assetDataCatalogRos2FeatureSwitches(config(["conversion"], false))).toEqual([]);
    });
});
