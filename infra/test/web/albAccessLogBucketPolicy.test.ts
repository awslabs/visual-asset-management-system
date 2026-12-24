/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The web ALB writes its access logs through the Elastic Load Balancing log delivery service principal,
 * and the access logs bucket policy names no other AWS account.
 *
 * CDK's `logAccessLogs` grants `s3:PutObject` to the Region's Elastic Load Balancing account (another AWS
 * account's root) wherever the Region has one, which includes us-east-1 and both AWS GovCloud (US)
 * Regions, and adds two `delivery.logs.amazonaws.com` statements an Application Load Balancer does not
 * use; the construct does not call it. The Elastic Load Balancing access log page calls the account
 * form legacy and recommends the
 * service principal `logdelivery.elasticloadbalancing.amazonaws.com` in every Region, with
 * `aws:SourceArn` naming the account's own load balancers.
 *
 * Three cells, one per partition VAMS supports: the GovCloud and EU Sovereign templates (both ship with
 * the ALB) and the commercial template switched to the ALB. Each asserts the one log delivery statement
 * whole (principal, action, resource, condition), that no statement carries an AWS account principal
 * other than a role ARN of the deployment's own account, that the per-Region Elastic Load Balancing
 * account appears nowhere in the policy, and that the load balancer turns access logs on under the same
 * prefix and waits for the bucket policy.
 */

import { RegionInfo } from "aws-cdk-lib/region-info";
import { ACCOUNT, Resource, SynthResult, synthTemplate } from "../support/templateSynth";

const PREFIX = "web-app-access-log-alb-logs";
const LOG_DELIVERY = "logdelivery.elasticloadbalancing.amazonaws.com";

const COMMERCIAL_DOMAIN_HOST = "vams-t1-alb-logs.example.com";
const TEMPLATE_DOMAIN_HOST = "vams-t1.example.com";

/** Commercial template served through an internet-facing ALB instead of CloudFront. */
function commercialAlb(c: any) {
    c.app.useGlobalVpc.enabled = true;
    c.app.useCloudFront.enabled = false;
    c.app.useAlb.enabled = true;
    c.app.useAlb.usePublicSubnet = true;
    c.app.useAlb.addAlbS3SpecialVpcEndpoint = true;
    c.app.useAlb.domainHost = COMMERCIAL_DOMAIN_HOST;
    c.app.useAlb.certificateArn = `arn:aws:acm:${c.env.region}:${ACCOUNT}:certificate/11111111-2222-3333-4444-555555555555`;
    c.app.useAlb.optionalHostedZoneId = "";
}

interface Cell {
    name: string;
    domainHost: string;
    build: () => SynthResult;
}

const CELLS: Cell[] = [
    {
        name: "govcloud template",
        domainHost: TEMPLATE_DOMAIN_HOST,
        build: () => synthTemplate("govcloud"),
    },
    {
        name: "eusovereign template",
        domainHost: TEMPLATE_DOMAIN_HOST,
        build: () => synthTemplate("eusovereign"),
    },
    {
        name: "commercial template with the ALB",
        domainHost: COMMERCIAL_DOMAIN_HOST,
        build: () =>
            synthTemplate("commercial", {
                mutate: commercialAlb,
                mutateKey: "alb-access-log-bucket-policy",
            }),
    },
];

const asList = (v: unknown): unknown[] => (v === undefined ? [] : Array.isArray(v) ? v : [v]);

function accessLogsBucket(synth: SynthResult, domainHost: string): Resource {
    const buckets = synth.where(
        "AWS::S3::Bucket",
        (r) => SynthResult.flatten(r.properties.BucketName) === `${domainHost}-webappaccesslogs`
    );
    expect(buckets).toHaveLength(1);
    return buckets[0];
}

function bucketPolicy(synth: SynthResult, bucket: Resource): Resource {
    const policies = synth.where(
        "AWS::S3::BucketPolicy",
        (p) => p.stack === bucket.stack && (p.properties.Bucket as any)?.Ref === bucket.logicalId
    );
    expect(policies).toHaveLength(1);
    return policies[0];
}

describe.each(CELLS)("$name: ALB access log bucket policy", ({ domainHost, build }) => {
    let synth: SynthResult;
    let bucket: Resource;
    let policy: Resource;
    let statements: any[];

    beforeAll(() => {
        synth = build();
        bucket = accessLogsBucket(synth, domainHost);
        policy = bucketPolicy(synth, bucket);
        statements = (policy.properties.PolicyDocument?.Statement ?? []) as any[];
    });

    test("grants the log delivery service principal PutObject on its own account's path only", () => {
        const delivery = statements.filter((st) =>
            asList(st.Principal?.Service).some((service) => service === LOG_DELIVERY)
        );
        expect(delivery).toHaveLength(1);
        const [st] = delivery;
        expect(st.Effect).toBe("Allow");
        expect(st.Principal).toEqual({ Service: LOG_DELIVERY });
        expect(asList(st.Action)).toEqual(["s3:PutObject"]);
        expect(asList(st.Resource).map(SynthResult.flatten)).toEqual([
            `\${${bucket.logicalId}.Arn}/${PREFIX}/AWSLogs/${ACCOUNT}/*`,
        ]);
        expect(st.Condition).toEqual({
            ArnLike: {
                "aws:SourceArn": `arn:${synth.partition}:elasticloadbalancing:${synth.region}:${ACCOUNT}:loadbalancer/*`,
            },
        });
    });

    test("names no other AWS account and no account root", () => {
        const stackRoles = new Set(
            synth.where("AWS::IAM::Role", (r) => r.stack === bucket.stack).map((r) => r.logicalId)
        );
        for (const st of statements) {
            if (st.Effect === "Allow") {
                expect(st.Principal).not.toBe("*");
            }
            for (const principal of asList(st.Principal?.AWS)) {
                const arn = SynthResult.flatten(principal);
                if (st.Effect === "Allow") {
                    // The only AWS principal allowed is a role of the deployment's own account: a role
                    // ARN in that account, or the ARN of a role in this stack.
                    const token = /^\$\{([A-Za-z0-9]+)\.Arn\}$/.exec(arn);
                    if (token) {
                        expect(stackRoles.has(token[1])).toBe(true);
                    } else {
                        expect(arn).toMatch(
                            new RegExp(`^arn:${synth.partition}:iam::${ACCOUNT}:role/`)
                        );
                    }
                }
                expect(arn).not.toMatch(/:root$/);
            }
        }
        const document = JSON.stringify(policy.properties.PolicyDocument);
        // The Region's Elastic Load Balancing account, the principal of the legacy policy form; CDK's
        // Region table has none for the EU Sovereign Cloud Region.
        const legacyElbAccount = RegionInfo.get(synth.region).elbv2Account;
        if (synth.partition !== "aws-eusc") {
            expect(legacyElbAccount).toMatch(/^\d{12}$/);
        }
        if (legacyElbAccount) {
            expect(document).not.toContain(legacyElbAccount);
        }
        const services = statements.flatMap((st) => asList(st.Principal?.Service));
        expect(services.filter((service) => service === "delivery.logs.amazonaws.com")).toEqual([]);
    });

    test("the load balancer logs under the same prefix and waits for the bucket policy", () => {
        const albs = synth.where(
            "AWS::ElasticLoadBalancingV2::LoadBalancer",
            (r) => r.stack === bucket.stack
        );
        expect(albs).toHaveLength(1);
        const attributes = Object.fromEntries(
            ((albs[0].properties.LoadBalancerAttributes ?? []) as any[]).map((a) => [
                a.Key,
                SynthResult.flatten(a.Value),
            ])
        );
        expect(attributes["access_logs.s3.enabled"]).toBe("true");
        expect(attributes["access_logs.s3.bucket"]).toBe(`\${${bucket.logicalId}}`);
        expect(attributes["access_logs.s3.prefix"]).toBe(PREFIX);
        expect(asList(albs[0].raw.DependsOn)).toContain(policy.logicalId);
    });
});
