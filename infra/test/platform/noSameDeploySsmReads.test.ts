/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * T1 tier: no template reads an SSM parameter that the same deployment creates (#3103, L9-D1).
 *
 * CloudFormation resolves an `AWS::SSM::Parameter::Value<...>` template parameter, and a `{{resolve:ssm:...}}`
 * dynamic reference in a nested stack, while it creates the change set, before the stack that creates the
 * parameter has run. A fresh deployment, and every upgrade from a release that lacks the parameter, then
 * stops with "Unable to fetch parameters" before any resource changes. Neither `cdk synth` nor a unit test
 * sees it. A value that one stack creates and another stack of the same app needs travels by reference
 * (a nested stack output or parameter), never through SSM. Reads of parameters the deployment does not
 * create (for example a value an operator or another stack set owns) are not affected.
 */

import { ALL_TEMPLATES, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

const HOLE = "\u0000";

/** The text of a parameter name: literals kept, anything else (a Ref, GetAtt, Sub) a wildcard. */
function nameText(value: any): string {
    if (typeof value === "string") return value;
    if (value && typeof value === "object") {
        if (Array.isArray(value["Fn::Join"])) {
            const [separator, parts] = value["Fn::Join"];
            return (parts as any[]).map(nameText).join(separator);
        }
        if (typeof value["Fn::Sub"] === "string")
            return value["Fn::Sub"].replace(/\$\{[^}]*\}/g, HOLE);
    }
    return HOLE;
}

const toRegExp = (text: string): RegExp =>
    new RegExp(
        "^" +
            text
                .split(HOLE)
                .map((chunk) => chunk.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"))
                .join(".+") +
            "$"
    );

export interface SsmReadFinding {
    stack: string;
    kind: "template parameter" | "dynamic reference";
    name: string;
}

/** Every SSM read of a parameter name that some resource of the same set of templates creates. */
export function sameDeploySsmReads(templates: Record<string, any>): SsmReadFinding[] {
    const created: RegExp[] = [];
    for (const template of Object.values<any>(templates)) {
        for (const resource of Object.values<any>(template.Resources ?? {})) {
            if (
                resource?.Type === "AWS::SSM::Parameter" &&
                resource.Properties?.Name !== undefined
            ) {
                created.push(toRegExp(nameText(resource.Properties.Name)));
            }
        }
    }
    const isCreated = (name: string) => created.some((pattern) => pattern.test(name));
    const findings: SsmReadFinding[] = [];
    for (const [stack, template] of Object.entries<any>(templates)) {
        for (const parameter of Object.values<any>(template.Parameters ?? {})) {
            if (
                typeof parameter?.Type === "string" &&
                parameter.Type.startsWith("AWS::SSM::Parameter::Value") &&
                typeof parameter.Default === "string" &&
                isCreated(parameter.Default)
            ) {
                findings.push({ stack, kind: "template parameter", name: parameter.Default });
            }
        }
        const text = JSON.stringify(template.Resources ?? {});
        for (const match of text.matchAll(/\{\{resolve:ssm(?:-secure)?:([^}:]+)(?::\d+)?\}\}/g)) {
            if (isCreated(match[1])) {
                findings.push({ stack, kind: "dynamic reference", name: match[1] });
            }
        }
    }
    return findings;
}

describe("the guard itself", () => {
    const creator = {
        Resources: {
            P: {
                Type: "AWS::SSM::Parameter",
                Properties: { Name: "/app/resourceNames/x/y", Value: "v" },
            },
        },
    };

    test("flags a template parameter of the SSM value type for a parameter the app creates", () => {
        const reader = {
            Parameters: {
                SsmParameterValueX: {
                    Type: "AWS::SSM::Parameter::Value<String>",
                    Default: "/app/resourceNames/x/y",
                },
            },
        };
        expect(sameDeploySsmReads({ storage: creator, search: reader })).toEqual([
            { stack: "search", kind: "template parameter", name: "/app/resourceNames/x/y" },
        ]);
    });

    test("flags a dynamic reference to a parameter the app creates, also behind a Fn::Join name", () => {
        const joined = {
            Resources: {
                P: {
                    Type: "AWS::SSM::Parameter",
                    Properties: { Name: { "Fn::Join": ["", ["/app/", { Ref: "Stage" }, "/z"]] } },
                },
            },
        };
        const reader = { Resources: { M: { Properties: { Arn: "{{resolve:ssm:/app/prod/z}}" } } } };
        expect(sameDeploySsmReads({ storage: joined, search: reader })).toEqual([
            { stack: "search", kind: "dynamic reference", name: "/app/prod/z" },
        ]);
    });

    test("leaves a read of a parameter the app does not create", () => {
        const reader = {
            Parameters: {
                SsmParameterValueX: {
                    Type: "AWS::SSM::Parameter::Value<String>",
                    Default: "/other/param",
                },
            },
            Resources: { M: { Properties: { Arn: "{{resolve:ssm:/other/param}}" } } },
        };
        expect(sameDeploySsmReads({ storage: creator, search: reader })).toEqual([]);
    });
});

describe("the synthesized app reads no SSM parameter it creates", () => {
    test.each(ALL_TEMPLATES)("%s", (name) => {
        const s = synthTemplate(name);
        expect(sameDeploySsmReads(s.templates)).toEqual([]);
    });
});
