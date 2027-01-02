/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as Config from "../../config/config";
import { synthTemplate, SynthResult, TemplateName } from "../support/templateSynth";

/**
 * `app.assetBuckets.runtimeRegistration.enabled` (default false in every template) decides whether
 * buckets can be registered at run time (#1735).
 *
 * Off: no bucket registration Lambda, no /buckets/register or /buckets/{bucketId} route in the REST API,
 * no RUNTIMEBUCKETS switch in the feature list or the listing Lambdas. GET /buckets stays (database
 * pickers and the read-only bucket list).
 * On: the Lambda in ApiBuilder3 (built even when audit log search is off) with its routes, the switch
 * in both lists, and table grants on the S3 asset buckets table and a read of the database table only.
 */
jest.setTimeout(900_000);

const PARTITIONS: TemplateName[] = ["commercial", "govcloud", "eusovereign"];
const HANDLER = "handlers.buckets.bucketService.lambda_handler";
const CONFIG_HANDLER = "handlers.config.configService.lambda_handler";
const DATABASE_HANDLER = "handlers.databases.databaseService.lambda_handler";
const MANAGED_PATHS = [
    "/buckets/register",
    "/buckets/{bucketId}",
    "/buckets/{bucketId}/validate",
    "/buckets/{bucketId}/accessPolicy",
];

const setRegistration = (enabled: boolean) => (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled, regions: [], maxBuckets: 30 };
};
const synth = (template: TemplateName, enabled: boolean): SynthResult =>
    synthTemplate(template, {
        mutate: setRegistration(enabled),
        mutateKey: `runtime-buckets-${enabled}`,
    });

const allText = (s: SynthResult): string => JSON.stringify(s.templates);
const bucketFunctions = (s: SynthResult) =>
    s.where("AWS::Lambda::Function", (r) => r.properties.Handler === HANDLER);
const apiPaths = (s: SynthResult): string[] =>
    Object.keys(s.ofType("AWS::ApiGateway::RestApi")[0].properties.Body?.paths ?? {});
const apiBuilder3Keys = (s: SynthResult): string[] =>
    Object.keys(s.templates).filter((key) => /ApiBuilder3/.test(key));

describe.each(PARTITIONS)(
    "run-time bucket registration switched off (%s, as shipped)",
    (template) => {
        const s = synthTemplate(template);

        test("nothing of the registration routes exists", () => {
            expect(bucketFunctions(s)).toHaveLength(0);
            for (const path of MANAGED_PATHS) expect(apiPaths(s)).not.toContain(path);
            expect(allText(s)).not.toContain("RUNTIMEBUCKETS");
            expect(allText(s)).not.toContain("RUNTIME_BUCKET_MAX_COUNT");
        });

        test("control: GET /buckets is still deployed", () => {
            expect(apiPaths(s)).toContain("/buckets");
        });

        test("the secure config and database services answer no run-time Region and no action", () => {
            for (const handler of [CONFIG_HANDLER, DATABASE_HANDLER]) {
                const [fn] = s.where(
                    "AWS::Lambda::Function",
                    (r) => r.properties.Handler === handler
                );
                const environment = fn.properties.Environment?.Variables ?? {};
                expect(environment.RUNTIME_BUCKET_REGISTRATION_ENABLED).toBeUndefined();
                expect(environment.RUNTIME_BUCKET_REGIONS).toBeUndefined();
            }
        });
    }
);

describe.each(PARTITIONS)("run-time bucket registration switched on (%s)", (template) => {
    const s = synth(template, true);

    test("the Lambda and its routes exist", () => {
        const functions = bucketFunctions(s);
        expect(functions).toHaveLength(1);
        expect(functions[0].stack).toMatch(/ApiBuilder3/);
        const environment = functions[0].properties.Environment.Variables;
        expect(environment.RUNTIME_BUCKET_MAX_COUNT).toBe("30");
        expect(environment.RUNTIME_BUCKET_REGIONS).toBe("");
        expect(environment.DEPLOYMENT_ACCOUNT_ID).toBeDefined();
        expect(environment.DEPLOYMENT_PARTITION).toBeDefined();
        for (const path of MANAGED_PATHS) expect(apiPaths(s)).toContain(path);
        expect(apiPaths(s)).toContain("/buckets");
    });

    test("the secure config service answers the Regions and GET /buckets the per-row actions", () => {
        const [config] = s.where(
            "AWS::Lambda::Function",
            (r) => r.properties.Handler === CONFIG_HANDLER
        );
        expect(config.properties.Environment.Variables.RUNTIME_BUCKET_REGISTRATION_ENABLED).toBe(
            "true"
        );
        expect(config.properties.Environment.Variables.RUNTIME_BUCKET_REGIONS).toBe("");
        const [database] = s.where(
            "AWS::Lambda::Function",
            (r) => r.properties.Handler === DATABASE_HANDLER
        );
        expect(database.properties.Environment.Variables.RUNTIME_BUCKET_REGISTRATION_ENABLED).toBe(
            "true"
        );
    });

    test("the switch is in the feature list and the listing Lambdas", () => {
        const listing = s.where(
            "AWS::Lambda::Function",
            (r) =>
                typeof r.properties.Environment?.Variables?.ADDON_FEATURES_ENABLED === "string" &&
                r.properties.Environment.Variables.ADDON_FEATURES_ENABLED.includes("RUNTIMEBUCKETS")
        );
        expect(listing.length).toBeGreaterThan(0);
        expect(allText(s)).toContain("RUNTIMEBUCKETS");
    });

    test("the role reaches the registration and database tables and no S3 data", () => {
        const fn = bucketFunctions(s)[0];
        const roleRef = JSON.stringify(fn.properties.Role);
        const roleLogicalId = (fn.properties.Role?.["Fn::GetAtt"] ?? [])[0];
        const policies = s.where(
            "AWS::IAM::Policy",
            (r) =>
                r.stack === fn.stack &&
                JSON.stringify(r.properties.Roles ?? []).includes(roleLogicalId ?? roleRef)
        );
        const statements = policies.flatMap((p) => p.properties.PolicyDocument.Statement);
        const actions = statements.flatMap((st: any) => [].concat(st.Action));
        expect(actions).toEqual(expect.arrayContaining(["dynamodb:PutItem", "dynamodb:Query"]));
        expect(actions.filter((a: string) => a.startsWith("s3:"))).toEqual([]);
        expect(actions.filter((a: string) => a === "*" || a === "dynamodb:*")).toEqual([]);
    });
});

describe("ApiBuilder3 follows either switch", () => {
    test("audit log search off and registration on still builds ApiBuilder3, with the bucket service only", () => {
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                setRegistration(true)(c);
                c.app.auditLogging.search.enabled = false;
            },
            mutateKey: "runtime-buckets-on-audit-off",
        });
        expect(apiBuilder3Keys(s).length).toBeGreaterThan(0);
        expect(bucketFunctions(s)).toHaveLength(1);
        expect(
            s.where(
                "AWS::Lambda::Function",
                (r) => r.properties.Handler === "handlers.audit.auditLogService.lambda_handler"
            )
        ).toHaveLength(0);
        expect(apiPaths(s).filter((p) => p.startsWith("/audit"))).toEqual([]);
    });

    test("both off still builds ApiBuilder3 for the usage metrics read service, with neither switch's service", () => {
        // ApiBuilder3 is always built: it holds the usage metrics read routes (#3103), which deploy
        // whatever app.usageMetrics.enabled says. The audit and bucket services stay behind their switches.
        const s = synthTemplate("commercial", {
            mutate: (c: any) => {
                setRegistration(false)(c);
                c.app.auditLogging.search.enabled = false;
            },
            mutateKey: "runtime-buckets-off-audit-off",
        });
        expect(apiBuilder3Keys(s).length).toBeGreaterThan(0);
        expect(bucketFunctions(s)).toHaveLength(0);
        expect(
            s.where(
                "AWS::Lambda::Function",
                (r) => r.properties.Handler === "handlers.audit.auditLogService.lambda_handler"
            )
        ).toHaveLength(0);
        expect(
            s.where(
                "AWS::Lambda::Function",
                (r) =>
                    r.properties.Handler ===
                    "handlers.usageMetrics.usageMetricsService.lambda_handler"
            )
        ).toHaveLength(1);
        expect(
            apiPaths(s).filter((p) => p.startsWith("/audit") || p.startsWith("/buckets/"))
        ).toEqual([]);
    });
});

describe("validateRuntimeBucketRegistration", () => {
    const base = (
        registration: unknown,
        partition = "aws",
        region = "us-east-1",
        customRoles = false
    ) => ({
        env: { region, partition },
        app: {
            assetBuckets: { runtimeRegistration: registration } as {
                runtimeRegistration?: unknown;
            },
            iamRoleConfig: { useCustomVamsStackRoles: customRoles },
        },
    });

    test("an absent block or key takes the defaults", () => {
        const absent = base(undefined);
        Config.validateRuntimeBucketRegistration(absent);
        expect(absent.app.assetBuckets.runtimeRegistration).toEqual({
            enabled: false,
            regions: [],
            maxBuckets: 25,
        });
        const partial = base({ enabled: true });
        Config.validateRuntimeBucketRegistration(partial);
        expect(partial.app.assetBuckets.runtimeRegistration).toEqual({
            enabled: true,
            regions: [],
            maxBuckets: 25,
        });
    });

    test.each([
        [{ enabled: "true" }, /enabled must be a boolean/],
        [{ regions: "us-west-2" }, /regions must be a list/],
        [{ regions: [1] }, /regions must be a list/],
        [{ maxBuckets: 0 }, /maxBuckets must be an integer from 1 to 250/],
        [{ maxBuckets: 251 }, /maxBuckets must be an integer from 1 to 250/],
        [{ maxBuckets: 2.5 }, /maxBuckets must be an integer from 1 to 250/],
        [{ regions: ["us-west"] }, /not a valid AWS Region name/],
        [{ regions: ["us-west-2", "us-west-2"] }, /more than once/],
        [{ regions: ["us-east-1"] }, /deployment Region/],
        [{ regions: ["us-gov-west-1"] }, /partition 'aws-us-gov'/],
        [[], /must be an object/],
    ])("refuses %p", (registration, message) => {
        expect(() => Config.validateRuntimeBucketRegistration(base(registration))).toThrow(message);
    });

    test.each(["aws-us-gov", "aws-eusc"])("refuses other Regions in %s", (partition) => {
        const region = partition === "aws-us-gov" ? "us-gov-west-1" : "eusc-de-east-1";
        expect(() =>
            Config.validateRuntimeBucketRegistration(
                base({ regions: ["us-gov-east-1"] }, partition, region)
            )
        ).toThrow(/must be empty/);
        expect(() =>
            Config.validateRuntimeBucketRegistration(base({ enabled: true }, partition, region))
        ).not.toThrow();
    });

    test("accepts other Regions of the commercial partition", () => {
        expect(() =>
            Config.validateRuntimeBucketRegistration(
                base({ enabled: true, regions: ["us-west-2", "eu-west-1"], maxBuckets: 250 })
            )
        ).not.toThrow();
    });

    test("warns with pre-created VAMS roles", () => {
        const warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
        Config.validateRuntimeBucketRegistration(base({ enabled: true }, "aws", "us-east-1", true));
        expect(warn.mock.calls.map((call) => String(call[0])).join("\n")).toMatch(
            /useCustomVamsStackRoles/
        );
        warn.mockRestore();
    });
});
