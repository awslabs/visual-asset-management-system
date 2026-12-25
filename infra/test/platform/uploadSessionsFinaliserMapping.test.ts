/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The upload session finaliser's SQS mapping has a stable CloudFormation logical id (S1-D1).
 *
 * Lambda allows one event source mapping per function and queue. When a template gives the mapping of the
 * same queue a new logical id, CloudFormation creates the new mapping before it deletes the old one, the create
 * is refused ("provided mapping already exists") and the nested stack rolls back. The id is built from the
 * finaliser queue's construct node, and the queue is built in ApiBuilder3 with the finaliser
 * (`buildUploadSessionQueues`). It moved there from the storage stack (storage Outputs ceiling), which replaced
 * the queue: a mapping to the new queue is a new event source, so that one id change is safe. These ids are what
 * stacks hold from then on; a further change for the same queue is an upgrade failure.
 */

import { Resource, SynthResult, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

const COMMERCIAL_ID =
    "uploadSessionFinaliserSqsEventSourcevamst1commercialApiBuilder3UploadSessionFinaliserQueue3582108D230F67D9";
const DIRECT_ID = "UploadSessionFinaliserSqsEventSource1AF4D3BF";

function mappingsOf(synth: SynthResult): Resource[] {
    return synth
        .ofType("AWS::Lambda::EventSourceMapping")
        .filter((r) => /uploadsessionfinaliser/i.test(r.logicalId));
}

describe("upload session finaliser mapping (commercial)", () => {
    let mappings: Resource[];
    beforeAll(() => {
        mappings = mappingsOf(synthTemplate("commercial"));
    });

    test("there is exactly one mapping and it has the recorded logical id", () => {
        expect(mappings.map((r) => r.logicalId)).toEqual([COMMERCIAL_ID]);
    });

    test("its properties are the ones SqsEventSource gave it", () => {
        const p = mappings[0].properties;
        expect(p.BatchSize).toBe(5);
        expect(p.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        expect(p.ScalingConfig?.MaximumConcurrency).toBeGreaterThanOrEqual(2);
        expect(p.EventSourceArn).toBeDefined();
    });
});

describe.each(["govcloud", "eusovereign"] as const)(
    "upload session finaliser mapping (%s)",
    (name) => {
        test("the direct mapping keeps its logical id and carries no Tags", () => {
            const mappings = mappingsOf(synthTemplate(name));
            expect(mappings.map((r) => r.logicalId)).toEqual([DIRECT_ID]);
            expect(mappings[0].properties.Tags).toBeUndefined();
            expect(mappings[0].properties.BatchSize).toBe(5);
        });
    }
);
