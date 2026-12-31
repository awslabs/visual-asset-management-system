/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The upload session cleanup function's DynamoDB stream mapping keeps its CloudFormation logical id (S1-D1).
 *
 * Lambda allows one event source mapping per function and stream. When a template gives the mapping a new
 * logical id, CloudFormation creates the new mapping before it deletes the old one, the create is refused
 * ("provided mapping already exists") and the nested stack rolls back. The id is built from the files table's
 * own construct node, which the storage stack passes on as a string (`filesStorageTableNodeId`) because the
 * table itself reaches the API stack as a handle. These ids are what stacks that already run the upload
 * session functions hold; a change here is an upgrade failure.
 */

import { Resource, SynthResult, synthTemplate } from "../support/templateSynth";

jest.setTimeout(900_000);

const COMMERCIAL_ID =
    "uploadSessionCleanupDynamoDBEventSourcevamst1commercialStorageResourcesBuilder2UploadSessionFilesStorageTable3E207A944282015C";
const DIRECT_ID = "UploadSessionCleanupStreamEventSourceE80B2402";

function mappingsOf(synth: SynthResult): Resource[] {
    return synth
        .ofType("AWS::Lambda::EventSourceMapping")
        .filter((r) => /uploadsessioncleanup/i.test(r.logicalId));
}

describe("upload session stream mapping (commercial)", () => {
    let mappings: Resource[];
    beforeAll(() => {
        mappings = mappingsOf(synthTemplate("commercial"));
    });

    test("there is exactly one mapping and it keeps the logical id of the earlier builds", () => {
        expect(mappings.map((r) => r.logicalId)).toEqual([COMMERCIAL_ID]);
    });

    test("its properties are the ones DynamoEventSource gave it", () => {
        const p = mappings[0].properties;
        expect(p.StartingPosition).toBe("TRIM_HORIZON");
        expect(p.BatchSize).toBe(10);
        expect(p.BisectBatchOnFunctionError).toBe(true);
        expect(p.MaximumRetryAttempts).toBe(3);
        expect(p.FunctionResponseTypes).toEqual(["ReportBatchItemFailures"]);
        expect(p.DestinationConfig.OnFailure.Destination).toBeDefined();
        expect(JSON.parse(p.FilterCriteria.Filters[0].Pattern)).toEqual({
            eventName: ["REMOVE"],
            userIdentity: { type: ["Service"], principalId: ["dynamodb.amazonaws.com"] },
        });
        expect(p.EventSourceArn).toBeDefined();
    });
});

describe.each(["govcloud", "eusovereign"] as const)(
    "upload session stream mapping (%s)",
    (name) => {
        test("the direct mapping keeps its logical id and carries no Tags", () => {
            const mappings = mappingsOf(synthTemplate(name));
            expect(mappings.map((r) => r.logicalId)).toEqual([DIRECT_ID]);
            expect(mappings[0].properties.Tags).toBeUndefined();
            expect(mappings[0].properties.StartingPosition).toBe("TRIM_HORIZON");
        });
    }
);
