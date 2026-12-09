/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import * as cdk from "aws-cdk-lib";
import * as cloudwatch from "aws-cdk-lib/aws-cloudwatch";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as sqs from "aws-cdk-lib/aws-sqs";
import { Template } from "aws-cdk-lib/assertions";
import * as Config from "../../config/config";
import { functionMetricAlarm, queueBacklogAlarm } from "../../lib/helper/operationalAlarms";
import { newTestApp } from "../support/testApp";

/** The operational alarm helpers build the DLQ alarm form, named for the deployment, with no action. */

const config = {
    name: "vams",
    app: { baseStackName: "core-us-east-1" },
} as unknown as Config.Config;

const DLQ_FORM = {
    Statistic: "Maximum",
    Period: 300,
    Threshold: 0,
    ComparisonOperator: "GreaterThanThreshold",
    EvaluationPeriods: 1,
    TreatMissingData: "notBreaching",
};

const newStack = () => new cdk.Stack(newTestApp(), "AlarmStack");

const newFunction = (stack: cdk.Stack) =>
    new lambda.Function(stack, "ExampleFn", {
        runtime: lambda.Runtime.PYTHON_3_13,
        handler: "index.handler",
        code: lambda.Code.fromInline("def handler(event, context):\n    return None\n"),
    });

describe("operational alarm helpers", () => {
    test("queueBacklogAlarm emits one depth alarm in the DLQ form, with no action", () => {
        const stack = newStack();
        const queue = new sqs.Queue(stack, "ExampleDlq");
        queueBacklogAlarm(stack, {
            config,
            id: "exampleDlqDepth",
            nameSuffix: "exampleDLQ",
            description: "d",
            queue,
        });
        const template = Template.fromStack(stack);
        template.resourceCountIs("AWS::CloudWatch::Alarm", 1);
        template.hasResourceProperties("AWS::CloudWatch::Alarm", {
            ...DLQ_FORM,
            Namespace: "AWS/SQS",
            MetricName: "ApproximateNumberOfMessagesVisible",
            AlarmName: "vams-core-us-east-1-exampleDLQ",
            AlarmDescription: "d",
        });
        const alarms = template.findResources("AWS::CloudWatch::Alarm");
        const [logicalId] = Object.keys(alarms);
        expect(logicalId.startsWith("exampleDlqDepth")).toBe(true);
        const properties = alarms[logicalId].Properties;
        expect(properties.AlarmActions).toBeUndefined();
        expect(properties.OKActions).toBeUndefined();
        expect(properties.InsufficientDataActions).toBeUndefined();
    });

    test.each(["Errors", "RecursiveInvocationsDropped"] as const)(
        "functionMetricAlarm alarms the function's %s",
        (metricName) => {
            const stack = newStack();
            const fn = newFunction(stack);
            functionMetricAlarm(stack, {
                config,
                id: "exampleFnAlarm",
                nameSuffix: "exampleFn",
                description: "d",
                fn,
                metricName,
            });
            const template = Template.fromStack(stack);
            template.hasResourceProperties("AWS::CloudWatch::Alarm", {
                ...DLQ_FORM,
                Namespace: "AWS/Lambda",
                MetricName: metricName,
                Dimensions: [
                    {
                        Name: "FunctionName",
                        Value: { Ref: stack.getLogicalId(fn.node.defaultChild as cdk.CfnElement) },
                    },
                ],
            });
        }
    );

    test("no SNS topic or subscription is created", () => {
        const stack = newStack();
        queueBacklogAlarm(stack, {
            config,
            id: "q",
            nameSuffix: "q",
            description: "d",
            queue: new sqs.Queue(stack, "Q"),
        });
        functionMetricAlarm(stack, {
            config,
            id: "f",
            nameSuffix: "f",
            description: "d",
            fn: newFunction(stack),
            metricName: "Errors",
        });
        const template = Template.fromStack(stack);
        template.resourceCountIs("AWS::CloudWatch::Alarm", 2);
        template.resourceCountIs("AWS::SNS::Topic", 0);
        template.resourceCountIs("AWS::SNS::Subscription", 0);
    });

    test("the alarm is a direct child of the caller's scope", () => {
        const stack = newStack();
        queueBacklogAlarm(stack, {
            config,
            id: "exampleDlqDepth",
            nameSuffix: "exampleDLQ",
            description: "d",
            queue: new sqs.Queue(stack, "ExampleDlq"),
        });
        expect(stack.node.findChild("exampleDlqDepth")).toBeInstanceOf(cloudwatch.Alarm);
    });
});
