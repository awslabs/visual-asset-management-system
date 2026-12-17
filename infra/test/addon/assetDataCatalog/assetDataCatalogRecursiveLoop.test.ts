/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Every queue that feeds a function of the Asset Data Catalog add-on has a dead-letter queue, so a message that
 * keeps failing (or that Lambda's recursive-loop detection drops) ends in a queue an operator can read instead
 * of vanishing. Three queues are consumed: the file subscriber's, the asset subscriber's and the catalog
 * launcher's.
 *
 * Detection stays on for the file subscriber, the asset subscriber and the prune function, as it does for both
 * bucket-sync functions (`test/storage/bucketSyncRecursiveLoop.test.ts`): the catalog workflow's stamp ends every
 * chain at its first return, three to four hops in, under the detection limit (`LG2` of spec 6.4). The sweep
 * continues itself by a direct asynchronous invoke, not through a queue, so it adds no member to the queue set.
 * The `RecursiveLoop` of each function is pinned in `assetDataCatalogStackFunctions.test.ts`.
 */

import { ALL_TEMPLATES } from "../../support/templateSynth";
import { assetDataCatalogSynth } from "./support/assetDataCatalogSynth";

jest.setTimeout(900_000);

const ADDON_STACK = /AssetDataCatalogBuilderNestedStack/;

describe("the add-on's consumed queues", () => {
    test.each(ALL_TEMPLATES)("every one of them has a DLQ on %s", (name) => {
        const s = assetDataCatalogSynth(name);
        const inAddon = (r: { stack: string }) => ADDON_STACK.test(r.stack);
        const consumed = new Set<string>();
        for (const mapping of s.ofType("AWS::Lambda::EventSourceMapping").filter(inAddon)) {
            const arn = mapping.properties.EventSourceArn;
            if (arn?.["Fn::GetAtt"]?.[1] === "Arn") consumed.add(arn["Fn::GetAtt"][0]);
        }
        // The control that the filter finds them: file sync, asset sync and the launcher's queue.
        expect(consumed.size).toBe(3);
        const queues = s.ofType("AWS::SQS::Queue").filter(inAddon);
        for (const id of consumed) {
            const queue = queues.find((q) => q.logicalId === id);
            expect(queue?.properties.RedrivePolicy?.deadLetterTargetArn).toBeDefined();
        }
    });
});
