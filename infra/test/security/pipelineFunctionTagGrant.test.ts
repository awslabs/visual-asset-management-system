/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The Lambda functions VAMS creates for pipelines are tagged with their pipeline (#1685). CreateFunction with
 * Tags needs `lambda:TagResource`, so the pipeline service holds it on the same VAMS-named functions it may
 * create, and nothing wider; it also learns the core stack name for the `VAMS:stack` tag.
 */

import {
    actionsOf,
    lambdaByHandler,
    resourcesOf,
    statementsOf,
    synthTemplate,
    TemplateName,
} from "../support/templateSynth";

const HANDLER = "handlers.pipelines.pipelineService.lambda_handler";
const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

describe.each(TEMPLATES)("%s: pipeline function tagging grant", (name) => {
    const s = synthTemplate(name);
    const fn = lambdaByHandler(s, HANDLER);

    test("TagResource sits with CreateFunction, on the same function names, never on *", () => {
        const statements = statementsOf(s, fn).filter((st) =>
            actionsOf(st).includes("lambda:TagResource")
        );
        expect(statements).toHaveLength(1);
        expect(actionsOf(statements[0]).sort()).toEqual([
            "lambda:CreateFunction",
            "lambda:TagResource",
        ]);
        const resources = resourcesOf(statements[0]);
        expect(resources.length).toBeGreaterThan(0);
        for (const resource of resources) {
            expect(resource).not.toBe("*");
            expect(resource).toContain(":function:");
        }
    });

    test("the function knows the core stack name for the VAMS:stack tag", () => {
        expect(fn.properties.Environment?.Variables?.VAMS_STACK_NAME).toBeDefined();
    });
});
