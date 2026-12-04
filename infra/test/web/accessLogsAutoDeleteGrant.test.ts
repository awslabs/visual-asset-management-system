/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * #2145: an upgrade from a build before #2121 removes the access-logs bucket's auto-delete resource.
 * Its delete reads the bucket's tags first, and the update had already removed the bucket policy
 * statement that allowed it, so the delete failed and the stack waited about nine minutes.
 *
 * The access-logs bucket policy allows the auto-delete provider's role `s3:GetBucketTagging` and
 * nothing else. The provider never empties the bucket: the tag it looks for is removed by the same
 * update, and the bucket is retained.
 */

import { Resource, SynthResult, synthTemplate } from "../support/templateSynth";

const albBranch = (c: any) => {
    c.app.useGlobalVpc.enabled = true;
    c.app.useCloudFront.enabled = false;
    c.app.useAlb.enabled = true;
};

const CELLS: Array<[string, () => SynthResult]> = [
    ["CloudFront (commercial)", () => synthTemplate("commercial")],
    [
        "ALB (commercial)",
        () => synthTemplate("commercial", { mutate: albBranch, mutateKey: "autodel-alb" }),
    ],
    ["GovCloud", () => synthTemplate("govcloud")],
];

describe.each(CELLS)("access-logs bucket auto-delete provider grant, %s", (_name, build) => {
    let synth: SynthResult;
    let logsPolicy: Resource;

    beforeAll(() => {
        synth = build();
        const policies = synth.where("AWS::S3::BucketPolicy", (r) =>
            JSON.stringify(r.properties.Bucket).includes("WebAppAccessLogsBucket")
        );
        expect(policies).toHaveLength(1);
        logsPolicy = policies[0];
    });

    const statements = () => (logsPolicy.properties as any).PolicyDocument.Statement as any[];
    const grant = () => statements().find((s) => s.Sid === "AllowAutoDeleteProviderReadTags");

    test("the provider role may read the bucket's tags", () => {
        expect(grant()).toBeDefined();
        expect(grant().Effect).toBe("Allow");
        expect([grant().Action].flat()).toEqual(["s3:GetBucketTagging"]);
        // the role of the S3 auto-delete provider, not a wildcard
        expect(JSON.stringify(grant().Principal)).toMatch(
            /S3AutoDeleteObjectsCustomResourceProvider/
        );
        expect(JSON.stringify(grant().Principal)).not.toContain('"*"');
    });

    test("the grant covers the bucket itself and no object", () => {
        const resources = [grant().Resource].flat();
        expect(resources).toHaveLength(1);
        expect(JSON.stringify(resources[0])).not.toContain("/*");
    });

    test("no statement lets the provider delete objects or change the policy", () => {
        const forProvider = statements().filter((s) =>
            JSON.stringify(s.Principal ?? {}).includes("S3AutoDeleteObjectsCustomResourceProvider")
        );
        expect(forProvider.length).toBeGreaterThan(0);
        const actions = forProvider.flatMap((s) => [s.Action].flat());
        expect(actions.filter((a: string) => /Delete|PutBucketPolicy|Put/.test(a))).toEqual([]);
    });
});
