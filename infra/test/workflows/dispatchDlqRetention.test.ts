/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The file-upload trigger dispatcher's dead-letter queue keeps launches that ran out of deferrals for 14 days, so
 * they survive until an operator redrives them.
 */

import { ALL_TEMPLATES, synthTemplate } from "../support/templateSynth";

jest.setTimeout(600_000);

describe("workflow trigger dispatch dead-letter queue", () => {
    test.each(ALL_TEMPLATES)("%s: retention is 14 days", (name) => {
        const s = synthTemplate(name);
        const dlq = s.where("AWS::SQS::Queue", (r) =>
            /WorkflowTriggerDispatchDLQ/.test(r.logicalId)
        );
        expect(dlq).toHaveLength(1);
        expect(dlq[0].properties.MessageRetentionPeriod).toBe(14 * 24 * 60 * 60);
    });
});
