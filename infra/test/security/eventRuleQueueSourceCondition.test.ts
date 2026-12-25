/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The queues the orchestration bus rules deliver to (the file-upload workflow trigger buffer and the
 * vector indexer queue) let the EventBridge service principal send only for the one rule that targets
 * them, in this account: every events statement on a queue policy carries `aws:SourceArn`, and the two
 * queues carry `aws:SourceAccount` as well.
 *
 * Checked in every shipped template, with the customer managed key on and off. The vector queue exists
 * only with vector search, so that cell enables it and carries its own positive control.
 */

import { SynthResult, synthTemplate, TemplateName, expectAbsent } from "../support/templateSynth";

const TEMPLATES: TemplateName[] = ["commercial", "govcloud", "eusovereign"];

const withVectorSearch = (c: any) => {
    const p = c.app.pipelines.useSystemGenAiMetadata;
    p.enabled = true;
    p.autoRegisterWithVAMS = true;
    p.autoRegisterAutoTriggerOnFileUpload = true;
    c.app.vectorSearch = { enabled: true, indexingConcurrency: 2, reindexOnCdkDeploy: false };
};

const CELLS: Array<{
    label: string;
    template: TemplateName;
    mutate: (c: any) => void;
    key: string;
}> = TEMPLATES.flatMap((template) => [
    {
        label: `${template} CMK off`,
        template,
        mutate: (c: any) => {
            c.app.useKmsCmkEncryption.enabled = false;
        },
        key: "eventq-cmk-off",
    },
    {
        label: `${template} CMK on`,
        template,
        mutate: (c: any) => {
            c.app.useKmsCmkEncryption.enabled = true;
        },
        key: "eventq-cmk-on",
    },
]);

const eventsAllowStatements = (s: SynthResult) =>
    s
        .ofType("AWS::SQS::QueuePolicy")
        .flatMap((policy) =>
            (policy.properties.PolicyDocument.Statement as any[])
                .filter(
                    (st) =>
                        st.Effect === "Allow" &&
                        JSON.stringify(st.Principal?.Service) === '"events.amazonaws.com"'
                )
                .map((st) => ({ logicalId: policy.logicalId, statement: st }))
        );

const unconditioned = (s: SynthResult) =>
    eventsAllowStatements(s).filter(
        ({ statement }) => !statement.Condition?.ArnEquals?.["aws:SourceArn"]
    );

// The two queues this change scopes also carry the account condition.
const missingAccount = (s: SynthResult) =>
    eventsAllowStatements(s).filter(
        ({ logicalId, statement }) =>
            /WorkflowTriggerDispatchQueuePolicy|VectorIndexerQueuePolicy/.test(logicalId) &&
            !statement.Condition?.StringEquals?.["aws:SourceAccount"]
    );

describe("EventBridge deliveries to queues are scoped to their rule", () => {
    test.each(CELLS)("$label: no unscoped events statement on a queue policy", (cell) => {
        const s = synthTemplate(cell.template, { mutate: cell.mutate, mutateKey: cell.key });
        const all = eventsAllowStatements(s);
        expectAbsent("events allow statement without SourceArn", unconditioned(s), {
            description: "the dispatch queue policy carries an events statement",
            count: all.length,
        });
        expect(missingAccount(s)).toEqual([]);
        expect(all.some((e) => e.logicalId.startsWith("WorkflowTriggerDispatchQueuePolicy"))).toBe(
            true
        );
    });

    test.each(CELLS)("$label: vector queue and its dead-letter queue", (cell) => {
        const s = synthTemplate(cell.template, {
            mutate: (c: any) => {
                cell.mutate(c);
                withVectorSearch(c);
            },
            mutateKey: `${cell.key}-vector`,
        });
        const all = eventsAllowStatements(s);
        expect(s.ofType("AWS::SQS::QueuePolicy").length).toBeGreaterThan(0);
        expectAbsent("events allow statement without SourceArn", unconditioned(s), {
            description: "events statements exist",
            count: all.length,
        });
        expect(missingAccount(s)).toEqual([]);
        const vector = all.filter((e) => e.logicalId.includes("VectorIndexerQueuePolicy"));
        // Vector search is not available in every partition; where it synthesizes, its queue is scoped.
        if (
            s.ofType("AWS::Events::Rule").some((r) => r.logicalId.includes("VectorEmbeddingReady"))
        ) {
            expect(vector.length).toBeGreaterThan(0);
            for (const e of vector) {
                expect(JSON.stringify(e.statement.Condition.ArnEquals["aws:SourceArn"])).toContain(
                    "VectorEmbeddingReady"
                );
            }
        }
    });

    test("the dispatch statements name the file-upload rule and the upload session rule", () => {
        const s = synthTemplate("commercial");
        const dispatch = eventsAllowStatements(s).filter((e) =>
            e.logicalId.startsWith("WorkflowTriggerDispatchQueuePolicy")
        );
        // One statement per rule that delivers to the queue: the file upload rule, and (upload sessions
        // are on by default) the rule of the uploadSession trigger.
        expect(dispatch).toHaveLength(2);
        const sources = dispatch.map((e) =>
            JSON.stringify(e.statement.Condition.ArnEquals["aws:SourceArn"])
        );
        expect(sources.filter((arn) => arn.includes("WorkflowFileUploadTriggerRule"))).toHaveLength(
            1
        );
        expect(
            sources.filter((arn) => arn.includes("WorkflowUploadSessionTriggerRule"))
        ).toHaveLength(1);
    });
});
