/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * `app.pipelines.usePointCloudLabeling`: the defaults `getConfig()` backfills and the validation rules
 * V1 to V15. `getConfig()` reads `config/config.json` from disk, so `fs.readFileSync` is mocked to
 * serve a chosen template; every other path falls through to the real implementation. The last block
 * gives the same configurations to the ConfigBuilder's `evaluateRules` and checks the rule it reports.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import eusovereignTemplate from "../../config/config.template.eusovereign.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import { makeDefaultConfig } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/defaults";
import { newTestApp } from "../support/testApp";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const serveConfig = (configJson: unknown) => {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (path: string, ...rest: unknown[]) => {
            if (typeof path === "string" && path.endsWith("config.json")) {
                return JSON.stringify(configJson);
            }
            return realReadFileSync(path, ...rest);
        }
    );
};

const templateFor = (base: unknown, region: string) => {
    const config = JSON.parse(JSON.stringify(base));
    config.env.region = region;
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    if (config.app.useAlb?.enabled) {
        config.app.useAlb.domainHost = "vams.example.com";
        config.app.useAlb.certificateArn = `arn:${
            config.env.region.startsWith("eusc") ? "aws-eusc" : "aws"
        }:acm:${config.env.region}:123456789012:certificate/11111111-2222-3333-4444-555555555555`;
    }
    return config;
};

const SHA = "a".repeat(64);

type Mutate = (pcl: any, c: any) => void;

/** The pipeline enabled with a weights key and the VPC it needs; `mutate` then edits the block. */
const enabledConfig = (
    mutate?: Mutate,
    base: unknown = commercialTemplate,
    region = "us-east-1"
) => {
    const config = templateFor(base, region);
    config.app.useGlobalVpc.enabled = true;
    const pcl = config.app.pipelines.usePointCloudLabeling;
    pcl.enabled = true;
    pcl.weights.models.fcaf3d_scannet.key = "weights/fcaf3d.pth";
    pcl.weights.models.fcaf3d_scannet.sha256 = SHA;
    mutate?.(pcl, config);
    return config;
};

/** `getConfig()` for the enabled pipeline after `mutate`. */
const loadConfig = (mutate?: Mutate, base: unknown = commercialTemplate, region = "us-east-1") => {
    serveConfig(enabledConfig(mutate, base, region));
    return () => Config.getConfig(newTestApp());
};

/** The ConfigBuilder rule ids about this pipeline for the configuration `loadConfig` gives `getConfig()`. */
const builderRules = (mutate?: Mutate, base: unknown = commercialTemplate, region = "us-east-1") =>
    evaluateRules(enabledConfig(mutate, base, region))
        .map((rule) => rule.id)
        .filter(
            (id) =>
                id.startsWith("pcl-") ||
                id === "vpc-required-point-cloud-labeling" ||
                id === "vpc-private-subnets" ||
                id === "pipeline-armed-trigger-unregistered-usePointCloudLabeling"
        );

/** The result of getConfig() plus every warning it printed. */
const runCapturingWarnings = (run: () => any) => {
    const warnings: string[] = [];
    const spy = jest.spyOn(console, "warn").mockImplementation((...args: unknown[]) => {
        warnings.push(args.map(String).join(" "));
    });
    try {
        return { config: run(), warnings };
    } finally {
        spy.mockRestore();
    }
};

const warnsAbout = (warnings: string[], text: RegExp) => warnings.some((w) => text.test(w));

afterEach(() => {
    (fs.readFileSync as unknown as jest.Mock).mockReset();
});

describe("constants", () => {
    test("job size and ceiling equal the shared contract", () => {
        expect(Config.PCL_JOB_VCPUS).toBe(4);
        expect(Config.PCL_JOB_MEMORY_MIB).toBe(28000);
        expect(Config.PCL_JOB_GPUS).toBe(1);
        expect(Config.PCL_MAX_POINTS_CEILING).toBe(50_000_000);
        expect([...Config.PCL_ARCHITECTURES]).toEqual(["fcaf3d_scannet"]);
    });

    test("every default instance type passes the instance-type check", () => {
        expect(() =>
            Config.validatePointCloudLabelingInstanceTypes(
                [...Config.DEFAULT_PCL_INSTANCE_TYPES],
                "x"
            )
        ).not.toThrow();
    });
});

describe("shipped templates", () => {
    const templates: Array<[string, any]> = [
        ["commercial", commercialTemplate],
        ["govcloud", govcloudTemplate],
        ["eusovereign", eusovereignTemplate],
    ];

    test.each(templates)("%s template carries the documented defaults", (name, template) => {
        const pcl = template.app.pipelines.usePointCloudLabeling;
        expect(pcl).toEqual({
            enabled: false,
            useCodeBuild: name !== "eusovereign",
            autoRegisterWithVAMS: true,
            autoRegisterAutoTriggerOnFileUpload: false,
            instanceTypes: [...Config.DEFAULT_PCL_INSTANCE_TYPES],
            maxVCpus: 192,
            maxInputFileBytes: 17179869184,
            weights: {
                existingBucketName: "",
                models: { fcaf3d_scannet: { key: "", sha256: "", versionId: "" } },
            },
            pretrainedCheckpoints: {
                allowNonCommercial: false,
                acceptNonCommercialLicenseTerms: false,
            },
        });
    });

    test.each(templates)(
        "%s template is accepted by getConfig() with the pipeline off",
        (_n, t) => {
            const config = templateFor(t, "us-east-1");
            serveConfig(config);
            const { warnings } = runCapturingWarnings(() => Config.getConfig(newTestApp()));
            expect(warnsAbout(warnings, /usePointCloudLabeling/)).toBe(false);
        }
    );
});

describe("V1: backfill", () => {
    test("a config without the block gets every default and the pipeline off", () => {
        const config = templateFor(commercialTemplate, "us-east-1");
        delete config.app.pipelines.usePointCloudLabeling;
        serveConfig(config);
        const out = Config.getConfig(newTestApp());
        expect(out.app.pipelines.usePointCloudLabeling).toEqual(
            (commercialTemplate as any).app.pipelines.usePointCloudLabeling
        );
    });

    test("an empty block gets every field", () => {
        const config = templateFor(commercialTemplate, "us-east-1");
        config.app.pipelines.usePointCloudLabeling = {};
        serveConfig(config);
        const out = Config.getConfig(newTestApp());
        expect(out.app.pipelines.usePointCloudLabeling).toEqual(
            (commercialTemplate as any).app.pipelines.usePointCloudLabeling
        );
    });

    test("a partial block keeps what the operator set and fills the rest", () => {
        const config = templateFor(commercialTemplate, "us-east-1");
        config.app.pipelines.usePointCloudLabeling = {
            maxVCpus: 16,
            weights: { models: { fcaf3d_scannet: { key: "", sha256: "" } } },
        };
        serveConfig(config);
        const pcl = Config.getConfig(newTestApp()).app.pipelines.usePointCloudLabeling;
        expect(pcl.maxVCpus).toBe(16);
        expect(pcl.enabled).toBe(false);
        expect(pcl.autoRegisterWithVAMS).toBe(true);
        expect(pcl.autoRegisterAutoTriggerOnFileUpload).toBe(false);
        expect(pcl.weights.existingBucketName).toBe("");
        expect(pcl.weights.models.fcaf3d_scannet.versionId).toBe("");
        expect(pcl.instanceTypes).toEqual([...Config.DEFAULT_PCL_INSTANCE_TYPES]);
    });
});

describe("V2 and V3: VPC", () => {
    test("V2: enabled without the global VPC throws and names the feature", () => {
        const run = loadConfig((_p, c) => {
            c.app.useGlobalVpc.enabled = false;
        });
        expect(run).toThrow(/pipelines\.usePointCloudLabeling/);
    });

    test("V2: enabled with the global VPC is accepted", () => {
        expect(loadConfig()).not.toThrow();
    });

    test("V2: disabled without the global VPC is accepted", () => {
        const run = loadConfig((p, c) => {
            p.enabled = false;
            c.app.useGlobalVpc.enabled = false;
        });
        expect(run).not.toThrow();
    });

    test("V3: an imported VPC without private subnets throws", () => {
        const run = loadConfig((_p, c) => {
            c.app.useGlobalVpc.optionalExternalVpcId = "vpc-0123456789abcdef0";
            c.app.useGlobalVpc.optionalExternalIsolatedSubnetIds = "subnet-0123456789abcdef0";
            c.app.useGlobalVpc.optionalExternalPrivateSubnetIds = "";
        });
        expect(run).toThrow(/at least one private subnet ID/);
    });
});

describe("V4: CodeBuild outside the supported partitions warns", () => {
    test("warns in the EU Sovereign Cloud when useCodeBuild is true", () => {
        const run = loadConfig(
            (p) => {
                p.useCodeBuild = true;
            },
            eusovereignTemplate,
            "eusc-de-east-1"
        );
        const { warnings } = runCapturingWarnings(run);
        expect(
            warnsAbout(warnings, /useCodeBuild is true for .*app\.pipelines\.usePointCloudLabeling/)
        ).toBe(true);
    });

    test("does not warn in the EU Sovereign Cloud with the shipped useCodeBuild false", () => {
        const run = loadConfig(undefined, eusovereignTemplate, "eusc-de-east-1");
        const { warnings } = runCapturingWarnings(run);
        expect(warnsAbout(warnings, /app\.pipelines\.usePointCloudLabeling/)).toBe(false);
    });

    test("does not warn in the commercial partition", () => {
        const { warnings } = runCapturingWarnings(loadConfig());
        expect(warnsAbout(warnings, /useCodeBuild is true for/)).toBe(false);
    });
});

describe("V5: instanceTypes", () => {
    test.each([
        ["an empty list", []],
        ["a blank entry", ["g6e.xlarge", " "]],
        ["a non-string entry", ["g6e.xlarge", 4]],
        ["a string", "g6e.xlarge"],
    ])("throws for %s", (_n, value) => {
        const run = loadConfig((p) => {
            p.instanceTypes = value;
        });
        expect(run).toThrow(/instanceTypes must be a non-empty list/);
    });

    test("throws for a multi-GPU type", () => {
        const run = loadConfig((p) => {
            p.instanceTypes = ["g6e.12xlarge"];
        });
        expect(run).toThrow(/g6e\.12xlarge.*GPUs/);
    });

    test("throws for a type whose registered memory is at or below the job request", () => {
        const run = loadConfig((p) => {
            p.instanceTypes = ["g6.xlarge"];
        });
        expect(run).toThrow(/g6\.xlarge.*MiB of installed memory/);
    });

    test("warns, and does not throw, for a type the tables do not know", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                p.instanceTypes = ["g99.2xlarge"];
            })
        );
        expect(warnsAbout(warnings, /g99\.2xlarge.*cannot verify/)).toBe(true);
    });

    test("is not checked while the pipeline is off", () => {
        const run = loadConfig((p) => {
            p.enabled = false;
            p.instanceTypes = [];
        });
        expect(run).not.toThrow();
    });
});

describe("V6: maxVCpus", () => {
    test.each([
        ["below one job", 3],
        ["above 1024", 1025],
        ["fractional", 8.5],
        ["a string", "192"],
    ])("throws for %s", (_n, value) => {
        const run = loadConfig((p) => {
            p.maxVCpus = value;
        });
        expect(run).toThrow(/maxVCpus must be an integer from 4/);
    });

    test.each([4, 192, 1024])("accepts %s", (value) => {
        const run = loadConfig((p) => {
            p.maxVCpus = value;
        });
        expect(run).not.toThrow();
    });
});

describe("V7 and V8: non-commercial opt-in", () => {
    test("V7: opt-in without the acknowledgement throws and names both keys", () => {
        const run = loadConfig((p) => {
            p.pretrainedCheckpoints.allowNonCommercial = true;
        });
        expect(run).toThrow(/allowNonCommercial/);
        expect(run).toThrow(/acceptNonCommercialLicenseTerms/);
        expect(run).toThrow(/ScanNet, S3DIS, nuScenes and KITTI/);
        expect(run).toThrow(/non-commercial/);
    });

    test("V7: opt-in with the acknowledgement is accepted", () => {
        const run = loadConfig((p) => {
            p.pretrainedCheckpoints.allowNonCommercial = true;
            p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
        });
        expect(run).not.toThrow();
    });

    test("V7: opt-in on a disabled pipeline does not throw", () => {
        const run = loadConfig((p) => {
            p.enabled = false;
            p.pretrainedCheckpoints.allowNonCommercial = true;
        });
        expect(run).not.toThrow();
    });

    test("V8: acknowledgement without the opt-in warns", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
            })
        );
        expect(
            warnsAbout(warnings, /acceptNonCommercialLicenseTerms is true while allowNonCommercial/)
        ).toBe(true);
    });
});

describe("V9: weights model entry", () => {
    const setModel = (model: Record<string, string>) => (p: any) => {
        Object.assign(p.weights.models.fcaf3d_scannet, model);
    };

    test("a key without a digest throws", () => {
        expect(loadConfig(setModel({ sha256: "" }))).toThrow(/'key' and 'sha256' together/);
    });

    test("a digest without a key throws", () => {
        expect(loadConfig(setModel({ key: "" }))).toThrow(/'key' and 'sha256' together/);
    });

    test.each([
        ["uppercase", "A".repeat(64)],
        ["short", "a".repeat(63)],
        ["non-hex", "g".repeat(64)],
    ])("a %s digest throws", (_n, sha256) => {
        expect(loadConfig(setModel({ sha256 }))).toThrow(/64 lowercase hexadecimal/);
    });

    test.each([
        ["a leading slash", "/weights/m.pth"],
        ["a .. segment", "weights/../m.pth"],
        ["a scheme", "s3://bucket/m.pth"],
        ["a control character", "weights/m\n.pth"],
        ["more than 1024 characters", "k".repeat(1025)],
        ["an asterisk", "weights/*.pth"],
        ["a question mark", "weights/m?.pth"],
        ["a dollar sign", "weights/${aws:username}/m.pth"],
    ])("a key with %s throws", (_n, key) => {
        expect(loadConfig(setModel({ key }))).toThrow(/relative S3 object key/);
    });

    test("a key with dots inside a segment is accepted", () => {
        expect(loadConfig(setModel({ key: "weights/v1..2/m.pth" }))).not.toThrow();
    });

    test("both empty is accepted", () => {
        expect(loadConfig(setModel({ key: "", sha256: "" }))).not.toThrow();
    });
});

describe("V10: existingBucketName", () => {
    test.each(["ab", "Bucket-Upper", "-leading", "trailing-", "a..b", "192.168.0.1", "xn--abc"])(
        "throws for %s",
        (name) => {
            const run = loadConfig((p) => {
                p.weights.existingBucketName = name;
            });
            expect(run).toThrow(/existingBucketName must be empty or a valid S3 bucket name/);
        }
    );

    test.each(["", "my-weights-bucket", "my.weights.bucket"])("accepts %j", (name) => {
        const run = loadConfig((p) => {
            p.weights.existingBucketName = name;
        });
        expect(run).not.toThrow();
    });
});

describe("V11 and V13: no weights", () => {
    const noWeights = (p: any) => {
        p.weights.models.fcaf3d_scannet.key = "";
        p.weights.models.fcaf3d_scannet.sha256 = "";
    };

    test("V11: warns and does not throw", () => {
        const { warnings } = runCapturingWarnings(loadConfig(noWeights));
        expect(warnsAbout(warnings, /no weights key under weights\.models/)).toBe(true);
    });

    test("V11: does not warn when the opt-in covers the missing weights", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                noWeights(p);
                p.pretrainedCheckpoints.allowNonCommercial = true;
                p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
            })
        );
        expect(warnsAbout(warnings, /no weights key under weights\.models/)).toBe(false);
    });

    test("V11: does not warn when weights are set", () => {
        const { warnings } = runCapturingWarnings(loadConfig());
        expect(warnsAbout(warnings, /no weights key under weights\.models/)).toBe(false);
    });

    test("V13: an armed upload trigger with no weights warns", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                noWeights(p);
                p.autoRegisterAutoTriggerOnFileUpload = true;
            })
        );
        expect(warnsAbout(warnings, /arms the upload trigger with no weights/)).toBe(true);
    });

    test("V13: an armed upload trigger with weights does not warn", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                p.autoRegisterAutoTriggerOnFileUpload = true;
            })
        );
        expect(warnsAbout(warnings, /arms the upload trigger/)).toBe(false);
    });
});

describe("V12: upload trigger without registration", () => {
    test("warns", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                p.autoRegisterAutoTriggerOnFileUpload = true;
                p.autoRegisterWithVAMS = false;
            })
        );
        expect(warnsAbout(warnings, /autoRegisterWithVAMS is not, so no registration/)).toBe(true);
    });

    test("does not warn when registration is on", () => {
        const { warnings } = runCapturingWarnings(
            loadConfig((p) => {
                p.autoRegisterAutoTriggerOnFileUpload = true;
            })
        );
        expect(warnsAbout(warnings, /autoRegisterWithVAMS is not, so no registration/)).toBe(false);
    });
});

describe("V14: unknown architecture", () => {
    test("throws for a key under weights.models outside PCL_ARCHITECTURES", () => {
        const run = loadConfig((p) => {
            p.weights.models.votenet_sunrgbd = { key: "k", sha256: SHA, versionId: "" };
        });
        expect(run).toThrow(/votenet_sunrgbd.*not a supported architecture/);
    });
});

describe("V15: maxInputFileBytes", () => {
    test.each([
        ["below 1 GiB", 1024 ** 3 - 1],
        ["above 100 GiB", 100 * 1024 ** 3 + 1],
        ["fractional", 2e9 + 0.5],
        ["a string", "17179869184"],
    ])("throws for %s", (_n, value) => {
        const run = loadConfig((p) => {
            p.maxInputFileBytes = value;
        });
        expect(run).toThrow(/maxInputFileBytes must be an integer/);
    });

    test.each([1024 ** 3, 17179869184, 100 * 1024 ** 3])("accepts %s", (value) => {
        const run = loadConfig((p) => {
            p.maxInputFileBytes = value;
        });
        expect(run).not.toThrow();
    });
});

describe("helpers", () => {
    test("isValidS3BucketName", () => {
        expect(Config.isValidS3BucketName("my-bucket-1")).toBe(true);
        expect(Config.isValidS3BucketName("a".repeat(63))).toBe(true);
        expect(Config.isValidS3BucketName("a".repeat(64))).toBe(false);
        expect(Config.isValidS3BucketName("My-Bucket")).toBe(false);
        expect(Config.isValidS3BucketName("bucket-s3alias")).toBe(false);
    });

    test("isValidPointCloudLabelingWeightsKey", () => {
        expect(Config.isValidPointCloudLabelingWeightsKey("a/b/model.pth")).toBe(true);
        expect(Config.isValidPointCloudLabelingWeightsKey("")).toBe(false);
        expect(Config.isValidPointCloudLabelingWeightsKey("a/..")).toBe(false);
        expect(Config.isValidPointCloudLabelingWeightsKey("a/*")).toBe(false);
    });
});

describe("ConfigBuilder rules mirror getConfig()", () => {
    const setModel = (model: Record<string, string>) => (p: any) => {
        Object.assign(p.weights.models.fcaf3d_scannet, model);
    };
    const noWeights = (p: any) => {
        p.weights.models.fcaf3d_scannet.key = "";
        p.weights.models.fcaf3d_scannet.sha256 = "";
    };
    const ARCH = "fcaf3d_scannet";

    test("the enabled pipeline with weights and a VPC reports no rule", () => {
        expect(builderRules()).toEqual([]);
    });

    test.each(["commercial", "govcloud", "eusovereign"] as const)(
        "the %s preset reports no rule",
        (profile) => {
            const ids = evaluateRules(makeDefaultConfig(profile)).map((rule) => rule.id);
            expect(ids.filter((id) => id.startsWith("pcl-"))).toEqual([]);
            expect(ids).not.toContain("vpc-required-point-cloud-labeling");
            expect(ids).not.toContain("pipeline-armed-trigger-unregistered-usePointCloudLabeling");
        }
    );

    test("V2: enabled without the global VPC", () => {
        const rules = evaluateRules(
            enabledConfig((_p, c) => {
                c.app.useGlobalVpc.enabled = false;
            })
        );
        const rule = rules.find((r) => r.id === "vpc-required-point-cloud-labeling");
        expect(rule?.severity).toBe("error");
        expect(rule?.message).toContain("pipelines.usePointCloudLabeling");
    });

    test("V2: disabled without the global VPC reports no rule", () => {
        expect(
            builderRules((p, c) => {
                p.enabled = false;
                c.app.useGlobalVpc.enabled = false;
            })
        ).toEqual([]);
    });

    test("V3: an imported VPC without private subnets", () => {
        expect(
            builderRules((_p, c) => {
                c.app.useGlobalVpc.optionalExternalVpcId = "vpc-0123456789abcdef0";
                c.app.useGlobalVpc.optionalExternalIsolatedSubnetIds = "subnet-0123456789abcdef0";
                c.app.useGlobalVpc.optionalExternalPrivateSubnetIds = "";
            })
        ).toEqual(["vpc-private-subnets"]);
    });

    test("V4: useCodeBuild in the EU Sovereign Cloud warns, and nowhere else", () => {
        const withCodeBuild = (p: any) => {
            p.useCodeBuild = true;
        };
        expect(builderRules(withCodeBuild, eusovereignTemplate, "eusc-de-east-1")).toEqual([
            "pcl-codebuild-partition",
        ]);
        expect(builderRules(undefined, eusovereignTemplate, "eusc-de-east-1")).toEqual([]);
        expect(builderRules(withCodeBuild)).toEqual([]);
        expect(builderRules(withCodeBuild, govcloudTemplate, "us-gov-west-1")).toEqual([]);
    });

    test.each([
        ["an empty list", []],
        ["a blank entry", ["g6e.xlarge", " "]],
        ["a non-string entry", ["g6e.xlarge", 4]],
        ["a string", "g6e.xlarge"],
        ["a multi-GPU type", ["g6e.12xlarge"]],
        ["a type with too little memory", ["g6.xlarge"]],
    ])("V5: instanceTypes with %s is an error", (_n, value) => {
        expect(
            builderRules((p) => {
                p.instanceTypes = value;
            })
        ).toContain("pcl-instance-types");
    });

    test("V5: a type the tables do not know warns and is no error", () => {
        expect(
            builderRules((p) => {
                p.instanceTypes = ["g99.2xlarge"];
            })
        ).toEqual(["pcl-instance-types-unverified"]);
    });

    test("V5: instanceTypes is not checked while the pipeline is off", () => {
        expect(
            builderRules((p) => {
                p.enabled = false;
                p.instanceTypes = [];
            })
        ).toEqual([]);
    });

    test("V5: every default instance type passes", () => {
        expect(
            builderRules((p) => {
                p.instanceTypes = [...Config.DEFAULT_PCL_INSTANCE_TYPES];
            })
        ).toEqual([]);
    });

    test.each([
        ["below one job", 3],
        ["above 1024", 1025],
        ["fractional", 8.5],
        ["a string", "192"],
    ])("V6: maxVCpus %s is an error", (_n, value) => {
        expect(
            builderRules((p) => {
                p.maxVCpus = value;
            })
        ).toEqual(["pcl-max-vcpus"]);
    });

    test.each([4, 192, 1024])("V6: maxVCpus %s is accepted", (value) => {
        expect(
            builderRules((p) => {
                p.maxVCpus = value;
            })
        ).toEqual([]);
    });

    test("V7: opt-in without the acknowledgement is an error, and none while the pipeline is off", () => {
        expect(
            builderRules((p) => {
                p.pretrainedCheckpoints.allowNonCommercial = true;
            })
        ).toEqual(["pcl-non-commercial-terms"]);
        expect(
            builderRules((p) => {
                p.pretrainedCheckpoints.allowNonCommercial = true;
                p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
            })
        ).toEqual([]);
        expect(
            builderRules((p) => {
                p.enabled = false;
                p.pretrainedCheckpoints.allowNonCommercial = true;
            })
        ).toEqual([]);
    });

    test("V8: acknowledgement without the opt-in warns", () => {
        expect(
            builderRules((p) => {
                p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
            })
        ).toEqual(["pcl-non-commercial-terms-without-opt-in"]);
    });

    test("V9: a key without a digest, and a digest without a key", () => {
        // A missing key also leaves the pipeline with no weights source, which is the V11 warning.
        expect(builderRules(setModel({ sha256: "" }))).toEqual([
            `pcl-weights-key-sha256-pair-${ARCH}`,
        ]);
        expect(builderRules(setModel({ key: "" }))).toEqual([
            `pcl-weights-key-sha256-pair-${ARCH}`,
            "pcl-no-weights",
        ]);
    });

    test.each([
        ["uppercase", "A".repeat(64)],
        ["short", "a".repeat(63)],
        ["non-hex", "g".repeat(64)],
    ])("V9: a %s digest is an error", (_n, sha256) => {
        expect(builderRules(setModel({ sha256 }))).toEqual([`pcl-weights-sha256-shape-${ARCH}`]);
    });

    test.each([
        ["a leading slash", "/weights/m.pth"],
        ["a .. segment", "weights/../m.pth"],
        ["a scheme", "s3://bucket/m.pth"],
        ["a control character", "weights/m\n.pth"],
        ["more than 1024 characters", "k".repeat(1025)],
        ["an asterisk", "weights/*.pth"],
        ["a question mark", "weights/m?.pth"],
        ["a dollar sign", "weights/${aws:username}/m.pth"],
    ])("V9: a key with %s is an error", (_n, key) => {
        expect(builderRules(setModel({ key }))).toEqual([`pcl-weights-key-shape-${ARCH}`]);
    });

    test("V9: a key with dots inside a segment, and both fields empty with the opt-in, are accepted", () => {
        expect(builderRules(setModel({ key: "weights/v1..2/m.pth" }))).toEqual([]);
        expect(
            builderRules((p) => {
                noWeights(p);
                p.pretrainedCheckpoints.allowNonCommercial = true;
                p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
            })
        ).toEqual([]);
    });

    test.each([
        "ab",
        "Bucket-Upper",
        "-leading",
        "trailing-",
        "a..b",
        "192.168.0.1",
        "xn--abc",
        "bucket-s3alias",
        "a".repeat(64),
    ])("V10: existingBucketName %s is an error", (name) => {
        expect(
            builderRules((p) => {
                p.weights.existingBucketName = name;
            })
        ).toEqual(["pcl-weights-bucket-name"]);
    });

    test.each(["", "my-weights-bucket", "my.weights.bucket", "a".repeat(63)])(
        "V10: existingBucketName %j is accepted",
        (name) => {
            expect(
                builderRules((p) => {
                    p.weights.existingBucketName = name;
                })
            ).toEqual([]);
        }
    );

    test("V11 and V13: no weights warns, and an armed upload trigger warns again", () => {
        expect(builderRules(noWeights)).toEqual(["pcl-no-weights"]);
        expect(
            builderRules((p) => {
                noWeights(p);
                p.autoRegisterAutoTriggerOnFileUpload = true;
            })
        ).toEqual(["pcl-no-weights", "pcl-armed-trigger-no-weights"]);
        expect(
            builderRules((p) => {
                p.autoRegisterAutoTriggerOnFileUpload = true;
            })
        ).toEqual([]);
    });

    test("V12: an upload trigger without registration warns", () => {
        expect(
            builderRules((p) => {
                p.autoRegisterAutoTriggerOnFileUpload = true;
                p.autoRegisterWithVAMS = false;
            })
        ).toEqual(["pipeline-armed-trigger-unregistered-usePointCloudLabeling"]);
    });

    test("V14: an architecture the pipeline does not ship is an error", () => {
        expect(
            builderRules((p) => {
                p.weights.models.votenet_sunrgbd = { key: "k", sha256: SHA, versionId: "" };
            })
        ).toEqual(["pcl-weights-unknown-architecture"]);
    });

    test.each([
        ["below 1 GiB", 1024 ** 3 - 1],
        ["above 100 GiB", 100 * 1024 ** 3 + 1],
        ["fractional", 2e9 + 0.5],
        ["a string", "17179869184"],
    ])("V15: maxInputFileBytes %s is an error", (_n, value) => {
        expect(
            builderRules((p) => {
                p.maxInputFileBytes = value;
            })
        ).toEqual(["pcl-max-input-file-bytes"]);
    });

    test.each([1024 ** 3, 17179869184, 100 * 1024 ** 3])(
        "V15: maxInputFileBytes %s is accepted",
        (value) => {
            expect(
                builderRules((p) => {
                    p.maxInputFileBytes = value;
                })
            ).toEqual([]);
        }
    );

    test("every error rule above is an error and every warning a warning", () => {
        const severity = (id: string) =>
            evaluateRules(
                enabledConfig((p, c) => {
                    c.app.useGlobalVpc.enabled = false;
                    p.instanceTypes = ["g6e.12xlarge", "g99.2xlarge"];
                    p.maxVCpus = 3;
                    p.maxInputFileBytes = 1;
                    p.pretrainedCheckpoints.acceptNonCommercialLicenseTerms = true;
                    p.weights.existingBucketName = "ab";
                    p.weights.models.votenet_sunrgbd = { key: "k", sha256: SHA, versionId: "" };
                })
            ).find((rule) => rule.id === id)?.severity;
        for (const id of [
            "vpc-required-point-cloud-labeling",
            "pcl-instance-types",
            "pcl-max-vcpus",
            "pcl-max-input-file-bytes",
            "pcl-weights-bucket-name",
            "pcl-weights-unknown-architecture",
        ]) {
            expect([id, severity(id)]).toEqual([id, "error"]);
        }
        for (const id of [
            "pcl-instance-types-unverified",
            "pcl-non-commercial-terms-without-opt-in",
        ]) {
            expect([id, severity(id)]).toEqual([id, "warning"]);
        }
    });
});
