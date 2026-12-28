/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The GPU instance type lists of the AWS GovCloud (US) and AWS European Sovereign Cloud templates.
 *
 * A compute environment whose list names a type the Region does not offer can never start a job on
 * that type, and AWS Batch can set the whole environment INVALID. So each restricted template lists
 * only offered types for the pipelines and model tiers that can run in its Regions. The tiers that
 * cannot run there keep the commercial template's list, which names no offered type, and must stay
 * off; the known issues in CHANGELOG.md and revisions.md name them.
 *
 * Offered GPU families: AWS GovCloud (US) from `aws ec2 describe-instance-type-offerings
 * --location-type availability-zone` for every G and P type in both Regions; the AWS European
 * Sovereign Cloud from the Amazon EC2 "Instance types by Region" page, which lists G6 as its only
 * accelerated family.
 */

import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";

const OFFERED_GPU_FAMILIES: Record<string, string[]> = {
    "us-gov-west-1": ["g4dn", "g6", "g7", "gr6", "p3dn", "p4d", "p5", "p5en", "p6-b200"],
    "us-gov-east-1": ["g4dn", "g6", "gr6", "p3dn", "p6-b200", "p6-b300"],
    "eusc-de-east-1": ["g6"],
};

const family = (instanceType: string) => instanceType.split(".")[0];

const offeredIn = (instanceType: string, region: string) =>
    OFFERED_GPU_FAMILIES[region].includes(family(instanceType));

/** Every GPU instance type list a template carries, by a short name. */
const gpuLists = (template: any): Record<string, string[]> => {
    const p = template.app.pipelines;
    return {
        isaacLab: p.useIsaacLabTraining.instanceTypes,
        imageTo3d: p.useImageTo3d.instanceTypes,
        text2world2B_v2: p.useNvidiaCosmos.modelsPredict.text2world2B_v2.instanceTypes,
        video2world2B_v2: p.useNvidiaCosmos.modelsPredict.video2world2B_v2.instanceTypes,
        text2world14B_v2: p.useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes,
        video2world14B_v2: p.useNvidiaCosmos.modelsPredict.video2world14B_v2.instanceTypes,
        transfer2B: p.useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes,
        reason2B: p.useNvidiaCosmos.modelsReason.reason2B.instanceTypes,
        reason8B: p.useNvidiaCosmos.modelsReason.reason8B.instanceTypes,
        nano16B: p.useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes,
        super64B: p.useNvidiaCosmos3.modelsOmni.super64B.instanceTypes,
        superText2Image64B: p.useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes,
        superImage2Video64B: p.useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes,
        gr00tN1_5_3B: p.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B.instanceTypes,
    };
};

const commercial = gpuLists(commercialTemplate);

describe("restricted templates: GPU instance types", () => {
    const cases: Array<{
        name: string;
        template: unknown;
        regions: string[];
        everyRegion: string[];
        westOnly: string[];
        notRunnable: string[];
    }> = [
        {
            name: "govcloud",
            template: govcloudTemplate,
            regions: ["us-gov-west-1", "us-gov-east-1"],
            everyRegion: ["isaacLab", "imageTo3d"],
            westOnly: [
                "text2world14B_v2",
                "video2world14B_v2",
                "transfer2B",
                "super64B",
                "superText2Image64B",
                "superImage2Video64B",
            ],
            notRunnable: [
                "text2world2B_v2",
                "video2world2B_v2",
                "reason2B",
                "reason8B",
                "nano16B",
                "gr00tN1_5_3B",
            ],
        },
        {
            name: "eusovereign",
            template: eusovereignTemplate,
            regions: ["eusc-de-east-1"],
            everyRegion: ["isaacLab", "imageTo3d"],
            westOnly: [],
            notRunnable: [
                "text2world2B_v2",
                "video2world2B_v2",
                "text2world14B_v2",
                "video2world14B_v2",
                "transfer2B",
                "reason2B",
                "reason8B",
                "nano16B",
                "super64B",
                "superText2Image64B",
                "superImage2Video64B",
                "gr00tN1_5_3B",
            ],
        },
    ];

    test.each(cases)("$name: every list is classified", (c) => {
        expect([...c.everyRegion, ...c.westOnly, ...c.notRunnable].sort()).toEqual(
            Object.keys(gpuLists(c.template)).sort()
        );
    });

    test.each(cases)(
        "$name: the pipelines that run in every Region list only types each Region offers",
        (c) => {
            const lists = gpuLists(c.template);
            for (const key of c.everyRegion) {
                expect(lists[key].length).toBeGreaterThan(0);
                for (const region of c.regions) {
                    expect({
                        key,
                        region,
                        notOffered: lists[key].filter((t) => !offeredIn(t, region)),
                    }).toEqual({
                        key,
                        region,
                        notOffered: [],
                    });
                }
            }
        }
    );

    test("govcloud: the P5 tiers list p5.48xlarge alone, which AWS GovCloud (US-West) offers", () => {
        const lists = gpuLists(govcloudTemplate);
        for (const key of cases[0].westOnly) {
            expect({ key, list: lists[key] }).toEqual({ key, list: ["p5.48xlarge"] });
            expect(offeredIn("p5.48xlarge", "us-gov-west-1")).toBe(true);
            expect(offeredIn("p5.48xlarge", "us-gov-east-1")).toBe(false);
        }
    });

    test.each(cases)(
        "$name: the tiers that cannot run keep the commercial list, which names no offered type",
        (c) => {
            const lists = gpuLists(c.template);
            for (const key of c.notRunnable) {
                expect({ key, list: lists[key] }).toEqual({ key, list: commercial[key] });
                for (const region of c.regions) {
                    expect({
                        key,
                        region,
                        offered: lists[key].filter((t) => offeredIn(t, region)),
                    }).toEqual({
                        key,
                        region,
                        offered: [],
                    });
                }
            }
        }
    );
});
