/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The pipeline service Lambda passes the pipeline-Lambda role to lambda:CreateFunction only, so its
 * iam:PassRole grant names that role and carries an iam:PassedToService condition for Lambda, in
 * every partition. Nothing else on the function's role is narrowed by it.
 */

import {
    ALL_TEMPLATES,
    SynthResult,
    TemplateName,
    actionsOf,
    lambdaByHandler,
    statementsOf,
    synthTemplate,
} from "../support/templateSynth";

describe("pipelineService iam:PassRole carries a PassedToService condition", () => {
    test.each(ALL_TEMPLATES)("%s", (name: TemplateName) => {
        const s: SynthResult = synthTemplate(name);
        const fn = lambdaByHandler(s, "handlers.pipelines.pipelineService.lambda_handler");
        const statements = statementsOf(s, fn);
        const passRole = statements.filter((st) => actionsOf(st).includes("iam:PassRole"));
        expect(passRole).toHaveLength(1);
        expect(passRole[0].Condition).toEqual({
            StringEquals: { "iam:PassedToService": "lambda.amazonaws.com" },
        });
        // Positive control: the statements it sits beside are still found and unconditioned.
        const create = statements.filter((st) => actionsOf(st).includes("lambda:CreateFunction"));
        expect(create).toHaveLength(1);
        expect(create[0].Condition).toBeUndefined();
    });
});
