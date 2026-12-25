/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Asset notification topics and the subscriber email lookup (#1557, #1354), on the synthesized templates.
 *
 * - An asset's SNS topic is created on its first subscription, by the subscription service only: no other
 *   function holds `sns:CreateTopic` (asset create and bucket sync make no topic), so creating assets no
 *   longer counts against the account's SNS topic quota. The functions that remove a topic keep
 *   `sns:DeleteTopic`.
 * - Each function that works on asset topics holds exactly the SNS actions its code calls (#2694): the
 *   subscription service and the unsubscribe function no `sns:GetSubscriptionAttributes`, the unsubscribe
 *   function no `sns:Subscribe`, and bucket sync, which only publishes to the file indexer topic, no
 *   `sns:DeleteTopic`.
 * - The subscription service reads a subscriber's email from the Amazon Cognito user pool (AdminGetUser on
 *   that pool only) when Cognito is the identity provider and its Lambda function runs outside the VPC. With
 *   the global VPC on for all Lambda functions it gets neither the environment variable nor the grant (VAMS
 *   creates no Cognito interface endpoint), and a deployment on an external identity provider has no pool.
 */

import {
    actionsOf,
    handlerOf,
    lambdaByHandler,
    resourcesOf,
    statementsOf,
    synthTemplate,
    SynthResult,
    TemplateName,
} from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

const CREATE_HANDLER = "handlers.assets.createAsset.lambda_handler";
const ASSET_SERVICE_HANDLER = "handlers.assets.assetService.lambda_handler";
const SYNC_HANDLER_PREFIX = "handlers.indexing.sqsBucketSync.lambda_handler_";
const SUBSCRIPTION_HANDLER = "handlers.subscription.subscriptionService.lambda_handler";
const UNSUBSCRIBE_HANDLER = "handlers.subscription.unsubscribeService.lambda_handler";

const snsActions = (s: SynthResult, handler: string): string[] =>
    statementsOf(s, lambdaByHandler(s, handler))
        .flatMap(actionsOf)
        .filter((a) => a.startsWith("sns:"));

describe.each(TEMPLATES)("%s: who may create an asset's SNS topic", (name) => {
    const s = synthTemplate(name);

    test("asset create makes no topic and holds no SNS grant", () => {
        expect(snsActions(s, CREATE_HANDLER)).toEqual([]);
    });

    test("the asset service only removes a topic, and bucket sync creates none", () => {
        const assetService = snsActions(s, ASSET_SERVICE_HANDLER);
        expect(assetService).toContain("sns:DeleteTopic");
        expect(assetService).not.toContain("sns:CreateTopic");
        // One created-events and one deleted-events function per registered bucket
        const sync = s.where("AWS::Lambda::Function", (r) =>
            handlerOf(r).startsWith(SYNC_HANDLER_PREFIX)
        );
        expect(sync.length).toBeGreaterThan(0);
        for (const fn of sync) {
            const actions = statementsOf(s, fn).flatMap(actionsOf);
            expect(actions).not.toContain("sns:CreateTopic");
        }
    });

    test("the subscription service creates the topic, on this deployment's asset topics only", () => {
        const statements = statementsOf(s, lambdaByHandler(s, SUBSCRIPTION_HANDLER)).filter((st) =>
            actionsOf(st).includes("sns:CreateTopic")
        );
        expect(statements).toHaveLength(1);
        for (const resource of resourcesOf(statements[0])) {
            expect(resource).toContain(":AssetTopic*");
            expect(resource).not.toContain("sns:*:*");
        }
    });
});

// #2694: the SNS actions each function's code calls, and no more.
describe.each(TEMPLATES)("%s: the SNS actions of the asset topic functions", (name) => {
    const s = synthTemplate(name);
    const sorted = (actions: string[]) => [...new Set(actions)].sort();

    test("the subscription service: create, tag, subscribe, list, unsubscribe and delete", () => {
        expect(sorted(snsActions(s, SUBSCRIPTION_HANDLER))).toEqual([
            "sns:CreateTopic",
            "sns:DeleteTopic",
            "sns:ListSubscriptionsByTopic",
            "sns:Subscribe",
            "sns:TagResource",
            "sns:Unsubscribe",
        ]);
    });

    test("the subscription service tags only this deployment's asset topics and names its stack", () => {
        const fn = lambdaByHandler(s, SUBSCRIPTION_HANDLER);
        const tagging = statementsOf(s, fn).filter((st) =>
            actionsOf(st).includes("sns:TagResource")
        );
        expect(tagging).toHaveLength(1);
        for (const resource of resourcesOf(tagging[0])) {
            expect(resource).toContain(":AssetTopic*");
        }
        expect(fn.properties.Environment?.Variables?.VAMS_STACK_NAME).toBeTruthy();
    });

    test("the unsubscribe function: list, unsubscribe and delete", () => {
        expect(sorted(snsActions(s, UNSUBSCRIBE_HANDLER))).toEqual([
            "sns:DeleteTopic",
            "sns:ListSubscriptionsByTopic",
            "sns:Unsubscribe",
        ]);
    });

    test("bucket sync only publishes", () => {
        const sync = s.where("AWS::Lambda::Function", (r) =>
            handlerOf(r).startsWith(SYNC_HANDLER_PREFIX)
        );
        expect(sync.length).toBeGreaterThan(0);
        for (const fn of sync) {
            const actions = statementsOf(s, fn)
                .flatMap(actionsOf)
                .filter((a) => a.startsWith("sns:"));
            expect(sorted(actions)).toEqual(["sns:Publish"]);
        }
    });
});

describe("subscriber email lookup in Amazon Cognito", () => {
    const adminGetUser = (s: SynthResult) =>
        statementsOf(s, lambdaByHandler(s, SUBSCRIPTION_HANDLER)).filter((st) =>
            actionsOf(st).includes("cognito-idp:AdminGetUser")
        );
    const env = (s: SynthResult) =>
        lambdaByHandler(s, SUBSCRIPTION_HANDLER).properties.Environment?.Variables ?? {};

    test("commercial default (Cognito, no VPC): the pool id and AdminGetUser on that pool alone", () => {
        const s = synthTemplate("commercial");
        expect(env(s).USER_POOL_ID).toBeDefined();
        const statements = adminGetUser(s);
        expect(statements).toHaveLength(1);
        expect(actionsOf(statements[0])).toEqual(["cognito-idp:AdminGetUser"]);
        const resources = resourcesOf(statements[0]);
        expect(resources).toHaveLength(1);
        expect(resources[0]).not.toBe("*");
    });

    test("every Lambda function in the VPC: no pool id and no Cognito grant", () => {
        const s = synthTemplate("commercial", {
            mutateKey: "subscriptionInVpc",
            mutate: (c) => {
                c.app.useGlobalVpc.enabled = true;
                c.app.useGlobalVpc.useForAllLambdas = true;
            },
        });
        expect(env(s).USER_POOL_ID).toBeUndefined();
        expect(adminGetUser(s)).toEqual([]);
    });
});

// #2595: AWS defines no `sns:BatchUnsubscribe` action; IAM Access Analyzer flags it in the policy report.
describe.each(TEMPLATES)("%s: SNS actions are ones AWS defines", (name) => {
    const s = synthTemplate(name);

    test("no synthesized IAM policy lists sns:BatchUnsubscribe", () => {
        const offenders = [...s.ofType("AWS::IAM::Policy"), ...s.ofType("AWS::IAM::Role")].filter(
            (r) => JSON.stringify(r.properties).includes("sns:BatchUnsubscribe")
        );
        expect(offenders.map((r) => r.logicalId)).toEqual([]);
    });

    test("the subscription service keeps the topic actions it calls", () => {
        expect(snsActions(s, SUBSCRIPTION_HANDLER)).toEqual(
            expect.arrayContaining(["sns:Subscribe", "sns:Unsubscribe", "sns:CreateTopic"])
        );
    });
});
