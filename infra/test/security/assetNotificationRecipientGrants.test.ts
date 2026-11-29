/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as path from "path";
import * as fs from "fs";
import * as cdk from "aws-cdk-lib";
import * as dynamodb from "aws-cdk-lib/aws-dynamodb";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as kms from "aws-cdk-lib/aws-kms";
import * as logs from "aws-cdk-lib/aws-logs";
import * as s3 from "aws-cdk-lib/aws-s3";
import * as sns from "aws-cdk-lib/aws-sns";
import { LayerVersion, Code, Runtime } from "aws-cdk-lib/aws-lambda";
import { Template } from "aws-cdk-lib/assertions";
import { storageResources } from "../../lib/nestedStacks/storage/storageBuilder-nestedStack";
import { buildSendEmailFunction } from "../../lib/lambdaBuilder/sendEmailFunctions";
import * as Config from "../../config/config";
import * as Service from "../../lib/helper/service-helper";
import { newTestApp } from "../support/testApp";
import {
    synthTemplate,
    TemplateName,
    lambdaByHandler,
    statementsOf,
    resourcesOf,
} from "../support/templateSynth";

/**
 * Before they publish to an asset's topic, the sendEmail function and the compliance functions that
 * send notifications read the asset's subscription row and each subscriber's user record, and remove
 * the topic subscriptions of a subscriber who may no longer view the asset
 * (common/notificationRecipients.py). The grants for that are asserted on the synthesized roles: the
 * two SNS actions on this deployment's per-asset topics only, and read-only access to the two tables.
 * The compliance functions' table grants are derived from their code in
 * complianceLambdaTableGrants.test.ts.
 *
 * Statements are collected from both AWS::IAM::Policy and AWS::IAM::ManagedPolicy (CDK spills into a
 * managed policy near the inline size limit).
 */
const commercialTemplate = JSON.parse(
    fs.readFileSync(path.join(__dirname, "..", "../config/config.template.commercial.json"), "utf8")
);

const buildFixture = () => {
    const config = JSON.parse(JSON.stringify(commercialTemplate)) as Config.Config;
    config.env.account = "123456789012";
    config.env.region = "us-east-1";
    config.env.partition = "aws";
    config.env.coreStackName = "vams-test-us-east-1";
    config.app.baseStackName = "vams-test";
    config.app.useGlobalVpc.enabled = false;
    config.enableCdkNag = false;
    config.resourceNamesSSMParamPrefix = "/vams-test-us-east-1/resourceNames";
    Service.SetConfig(config);

    const app = newTestApp();
    const stack = new cdk.Stack(app, "SendEmailGrantStack", {
        env: { account: config.env.account, region: config.env.region },
    });
    const table = (id: string) =>
        new dynamodb.Table(stack, id, {
            partitionKey: { name: "pk", type: dynamodb.AttributeType.STRING },
        });
    // Each member is made on first access and reused, so a builder that adds a grant never breaks the
    // fixture and an assertion can resolve the ARN of the table the builder granted.
    const lazy = <T>(make: (id: string) => T) => {
        const cache = new Map<string, T>();
        return new Proxy({} as Record<string, T>, {
            get: (_target, prop: string) => {
                if (!cache.has(prop)) {
                    cache.set(prop, make(prop));
                }
                return cache.get(prop);
            },
        });
    };
    const resources = {
        dynamo: lazy(table),
        s3: lazy((id: string) => new s3.Bucket(stack, id)),
        cloudWatchAuditLogGroups: lazy((id: string) => new logs.LogGroup(stack, id)),
        sns: lazy((id: string) => new sns.Topic(stack, id)),
        encryption: { kmsKey: new kms.Key(stack, "Key") },
    } as unknown as storageResources;
    // A tracked directory (see tagDatabaseScopeGrants.test.ts).
    const layer = new LayerVersion(stack, "Layer", {
        code: Code.fromAsset(path.join(__dirname, "..", "../common")),
        compatibleRuntimes: [Runtime.PYTHON_3_12],
    });
    const vpc = new ec2.Vpc(stack, "Vpc");
    buildSendEmailFunction(stack, layer, resources, config, vpc, vpc.privateSubnets);
    return { stack, resources, template: Template.fromStack(stack) };
};

const statements = (template: Template): any[] => {
    const found: any[] = [];
    for (const type of ["AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"]) {
        for (const policy of Object.values(template.findResources(type)) as any[]) {
            found.push(...(policy.Properties?.PolicyDocument?.Statement ?? []));
        }
    }
    return found;
};

const actionsOf = (statement: any): string[] => ([] as string[]).concat(statement.Action ?? []);

describe("sendEmail grants for the subscriber check", () => {
    const { stack, resources, template } = buildFixture();
    const all = statements(template);

    test("lists and removes subscriptions only on this deployment's asset topics", () => {
        const snsStatements = all.filter((s) => actionsOf(s).some((a) => a.startsWith("sns:")));
        const actions = snsStatements.flatMap(actionsOf);
        // Positive control: the publish grant is found, so a miss below is a real miss.
        expect(actions).toContain("sns:Publish");
        expect(actions).toContain("sns:ListSubscriptionsByTopic");
        expect(actions).toContain("sns:Unsubscribe");
        expect(actions.filter((a) => a.startsWith("sns:")).sort()).toEqual([
            "sns:ListSubscriptionsByTopic",
            "sns:Publish",
            "sns:Unsubscribe",
        ]);
        for (const statement of snsStatements) {
            const resource = JSON.stringify(statement.Resource);
            expect(resource).not.toEqual('"*"');
            expect(resource).toContain(":sns:us-east-1:123456789012:AssetTopic*");
        }
    });

    test("reads the subscription table and the user table, and writes neither", () => {
        const subscriptionArn = JSON.stringify(
            stack.resolve(resources.dynamo.subscriptionsStorageTable.tableArn)
        );
        const userArn = JSON.stringify(stack.resolve(resources.dynamo.userStorageTable.tableArn));
        const onTable = (arn: string) =>
            all.filter((s) => JSON.stringify(s.Resource).includes(arn));

        for (const arn of [subscriptionArn, userArn]) {
            const granted = onTable(arn).flatMap(actionsOf);
            expect(granted).toContain("dynamodb:GetItem");
            expect(granted).not.toContain("dynamodb:PutItem");
            expect(granted).not.toContain("dynamodb:UpdateItem");
            expect(granted).not.toContain("dynamodb:DeleteItem");
        }
    });
});

/**
 * The same SNS grants in the whole app, synthesized with CDK Nag as bin/infra.ts does, in the hardened
 * commercial cell (KMS key, global VPC for all Lambdas), GovCloud and the EU Sovereign Cloud, on every
 * function that publishes to the asset topics: each cell names its own partition and Region in the
 * topic ARN, and CDK Nag reports no error on those functions. CI's synth job covers the default cell.
 */
const PUBLISHERS: Array<[string, RegExp]> = [
    ["handlers.sendEmail.sendEmail.lambda_handler", /sendEmail/i],
    ["handlers.compliance.complianceEvaluateService.lambda_handler", /complianceEvaluateService/i],
    [
        "handlers.compliance.complianceQuarantineService.lambda_handler",
        /complianceQuarantineService/i,
    ],
    ["handlers.compliance.complianceCascadeExecutor.lambda_handler", /complianceCascadeExecutor/i],
    ["handlers.compliance.complianceTrigger.lambda_handler", /complianceTrigger/i],
    [
        "handlers.compliance.complianceWorkflowCallback.lambda_handler",
        /complianceWorkflowCallback/i,
    ],
];

const cells: Array<[string, TemplateName, string, string, string, ((c: any) => void) | undefined]> =
    [
        [
            "hardened commercial",
            "commercial",
            "aws",
            "us-east-1",
            "sendemail-check-hardened",
            (c: any) => {
                c.app.useKmsCmkEncryption.enabled = true;
                c.app.useGlobalVpc.enabled = true;
                c.app.useGlobalVpc.useForAllLambdas = true;
            },
        ],
        ["GovCloud", "govcloud", "aws-us-gov", "us-gov-west-1", "", undefined],
        ["EU Sovereign", "eusovereign", "aws-eusc", "eusc-de-east-1", "", undefined],
    ];

describe("asset-topic publisher grants across the configuration cells", () => {
    test.each(cells)("%s", (_label, template, partition, region, key, mutate) => {
        const synth = synthTemplate(
            template,
            mutate ? { mutate, mutateKey: key, nag: true } : { nag: true }
        );
        // The restricted templates carry CDK Nag errors of their own elsewhere; none may be on a publisher.
        const errors = synth.errors
            .filter((e) => PUBLISHERS.some(([, pattern]) => pattern.test(e.path)))
            .map((e) => `${e.path}: ${e.message}`.slice(0, 160));
        expect(errors).toEqual([]);

        const topicArn = new RegExp(
            `^arn:(\\$\\{AWS::Partition\\}|${partition}):sns:${region}:123456789012:AssetTopic\\*$`
        );
        for (const [handler] of PUBLISHERS) {
            const fn = lambdaByHandler(synth, handler);
            const snsStatements = statementsOf(synth, fn).filter((s) =>
                actionsOf(s).some((a) => a.startsWith("sns:"))
            );
            const actions = snsStatements.flatMap(actionsOf).filter((a) => a.startsWith("sns:"));
            expect([handler, [...new Set(actions)].sort()]).toEqual([
                handler,
                ["sns:ListSubscriptionsByTopic", "sns:Publish", "sns:Unsubscribe"],
            ]);
            for (const statement of snsStatements) {
                for (const resource of resourcesOf(statement)) {
                    expect([handler, resource]).toEqual([handler, expect.stringMatching(topicArn)]);
                }
            }
        }
    });
});
