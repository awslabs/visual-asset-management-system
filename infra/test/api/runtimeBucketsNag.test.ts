/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

import { synthTemplate, SynthResult, TemplateName } from "../support/templateSynth";

/**
 * The run-time bucket registration service is CDK Nag clean (AwsSolutions, as `bin/infra.ts` applies
 * it) in every partition template and in the hardened cell (customer managed key, every Lambda in the
 * VPC), with the switch on (#1735).
 */
jest.setTimeout(1_800_000);

interface Cell {
    name: string;
    template: TemplateName;
    mutate: (c: any) => void;
}

const on = (c: any) => {
    c.app.assetBuckets.runtimeRegistration = { enabled: true, regions: [], maxBuckets: 25 };
};

const CELLS: Cell[] = [
    { name: "commercial", template: "commercial", mutate: on },
    { name: "govcloud", template: "govcloud", mutate: on },
    { name: "eusovereign", template: "eusovereign", mutate: on },
    {
        name: "commercial hardened (CMK, every Lambda in the VPC)",
        template: "commercial",
        mutate: (c: any) => {
            on(c);
            c.app.useKmsCmkEncryption.enabled = true;
            c.app.useGlobalVpc.enabled = true;
            c.app.useGlobalVpc.useForAllLambdas = true;
        },
    },
];

const synth = (cell: Cell): SynthResult =>
    synthTemplate(cell.template, {
        mutate: cell.mutate,
        mutateKey: `runtime-buckets-nag-${cell.name}`,
        nag: true,
    });

describe.each(CELLS)("run-time bucket registration under CDK Nag: $name", (cell) => {
    test("no unsuppressed finding on the bucket registration service or ApiBuilder3", () => {
        const s = synth(cell);
        const bucketService = s.resources.filter(
            (r) =>
                r.type === "AWS::Lambda::Function" &&
                r.properties.Handler === "handlers.buckets.bucketService.lambda_handler"
        );
        expect(bucketService).toHaveLength(1);
        expect(s.errors.filter((e) => /ApiBuilder3/.test(e.path))).toEqual([]);
    });
});
