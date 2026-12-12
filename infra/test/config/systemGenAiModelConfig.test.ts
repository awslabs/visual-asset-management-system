/*
 * Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * The model settings of the SYSTEM GenAI metadata pipeline (`pipelines.useSystemGenAiMetadata.bedrockModels`):
 * the text model, the image flag, the inference settings, the id format and partition-prefix rules
 * every model id goes through, and the embedding family table.
 *
 * Every model id is both the `modelId` of a request and the resource of a function's
 * `bedrock:InvokeModel` grant, so an id VAMS cannot grant (an ARN, a malformed id, a prefix the
 * partition does not offer) is refused at synthesis rather than failing at the first invocation.
 * Each rejection asserts getConfig()'s MESSAGE and that the ConfigBuilder flags the same configuration
 * (`evaluateRules`), because the builder mirrors these rules by hand and a drift there tells an
 * operator a failing configuration is valid.
 */

import * as fs from "fs";
import * as Config from "../../config/config";
import commercialTemplate from "../../config/config.template.commercial.json";
import govcloudTemplate from "../../config/config.template.govcloud.json";
import { applyDerived } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/derived";
import { evaluateRules } from "../../../documentation/docusaurus-site/src/components/ConfigBuilder/validation";
import { newTestApp } from "../support/testApp";

const realReadFileSync = jest.requireActual("fs").readFileSync;

jest.mock("fs", () => {
    const actual = jest.requireActual("fs");
    return { ...actual, readFileSync: jest.fn(actual.readFileSync) };
});

const MODELS = "app.pipelines.useSystemGenAiMetadata.bedrockModels";

/** The commercial template with the test identity, then `mutate`. */
function build(mutate: (c: any) => void): any {
    const config = JSON.parse(JSON.stringify(commercialTemplate));
    config.env.region = "us-east-1";
    config.env.account = "123456789012";
    config.app.baseStackName = "vamstest";
    mutate(config);
    return config;
}

/** A thunk that runs getConfig() over `config` as config.json. */
function resolveConfig(config: any): () => Config.Config {
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(
        (p: string, ...rest: unknown[]) => {
            if (typeof p === "string" && p.endsWith("config.json")) return JSON.stringify(config);
            return realReadFileSync(p, ...rest);
        }
    );
    return () => Config.getConfig(newTestApp());
}

const resolve = (mutate: (c: any) => void) => resolveConfig(build(mutate));

/** The ConfigBuilder rules of this area that a configuration trips, by severity. */
function builder(mutate: (c: any) => void): { errors: string[]; warnings: string[] } {
    const rules = evaluateRules(build(mutate)).filter(
        (rule) =>
            rule.id.startsWith("system-genai-") || rule.id.startsWith("vector-search-embedding")
    );
    return {
        errors: rules.filter((r) => r.severity === "error").map((r) => r.id),
        warnings: rules.filter((r) => r.severity === "warning").map((r) => r.id),
    };
}

/** Everything a GovCloud-partition config needs to reach the model rules (they run after these). */
function govCloud(c: any) {
    c.env.region = "us-gov-west-1";
    c.app.govCloud.enabled = true;
    c.app.useGlobalVpc.enabled = true;
    c.app.useCloudFront.enabled = false;
    c.app.useAlb.enabled = true;
    c.app.useAlb.domainHost = "vams.example.com";
    c.app.useAlb.certificateArn =
        "arn:aws-us-gov:acm:us-gov-west-1:123456789012:certificate/11111111-2222-3333-4444-555555555555";
    c.app.useLocationService.enabled = false;
    c.app.openSearch.useServerless.enabled = false;
    c.app.openSearch.useServerless.nextGen = false;
    c.app.openSearch.useProvisioned.enabled = true;
    c.app.vectorSearch.enabled = false;
}

function euSovereign(c: any) {
    govCloud(c);
    c.env.region = "eusc-de-east-1";
    // Audit log search is refused in aws-eusc unless off (Logs Insights is not available there).
    c.app.auditLogging.search.enabled = false;
    c.app.useAlb.certificateArn =
        "arn:aws-eusc:acm:eusc-de-east-1:123456789012:certificate/11111111-2222-3333-4444-555555555555";
}

const vectorSearchOff = (c: any) => {
    c.app.vectorSearch.enabled = false;
};

const models = (c: any) => c.app.pipelines.useSystemGenAiMetadata.bedrockModels;

let warn: jest.SpyInstance;
beforeEach(() => {
    warn = jest.spyOn(console, "warn").mockImplementation(() => undefined);
});
afterEach(() => {
    warn.mockRestore();
    (fs.readFileSync as unknown as jest.Mock).mockImplementation(realReadFileSync);
});
const warnings = () => warn.mock.calls.map((call) => String(call[0])).join("\n");

describe("backfill of the model settings", () => {
    // These backfill cases use Claude Haiku 4.5, a model that accepts a temperature, so an absent one
    // takes 0.2 (the template's Claude Haiku 5.5 refuses one).
    const ACCEPTS_TEMPERATURE = "global.anthropic.claude-haiku-4-5-20251001-v1:0";

    test("a block without the new fields gets the values today's requests carry", () => {
        const config = resolve((c) => {
            models(c).analysisModelId = ACCEPTS_TEMPERATURE;
            delete models(c).textModelId;
            delete models(c).analysisModelSupportsImages;
            delete models(c).inference;
        })();
        const resolved = config.app.pipelines.useSystemGenAiMetadata.bedrockModels;
        expect(resolved.textModelId).toBe("");
        expect(resolved.analysisModelSupportsImages).toBe(true);
        expect(resolved.inference).toEqual({ maxTokens: 2048, temperature: 0.2 });
        expect([
            Config.SYSTEM_GENAI_DEFAULT_MAX_TOKENS,
            Config.SYSTEM_GENAI_DEFAULT_TEMPERATURE,
        ]).toEqual([2048, 0.2]);
    });

    test("a partial inference block gets only the missing key", () => {
        const config = resolve((c) => {
            models(c).analysisModelId = ACCEPTS_TEMPERATURE;
            models(c).inference = { maxTokens: 4096 };
        })();
        expect(config.app.pipelines.useSystemGenAiMetadata.bedrockModels.inference).toEqual({
            maxTokens: 4096,
            temperature: 0.2,
        });
    });

    test("a null temperature is kept: it means send no temperature", () => {
        const config = resolve((c) => {
            models(c).inference.temperature = null;
        })();
        expect(
            config.app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature
        ).toBeNull();
    });

    test("a null text model (the ConfigBuilder's cleared field) resolves to empty", () => {
        const config = resolve((c) => {
            models(c).textModelId = null;
        })();
        expect(config.app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId).toBe("");
        expect(builder((c) => (models(c).textModelId = null)).errors).toEqual([]);
    });
});

describe("the model id format, for every model id", () => {
    test.each([
        ["analysisModelId", "analysis"],
        ["textModelId", "text"],
        ["embeddingModelId", "embedding"],
    ])("an ARN in %s is refused with the reason", (field, name) => {
        const mutate = (c: any) => {
            models(c)[field] =
                "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/a1b2c3d4e5f6";
        };
        expect(resolve(mutate)).toThrow(
            new RegExp(
                `bedrockModels\\.${field} is an ARN .*each function is granted the model it names`
            )
        );
        expect(builder(mutate).errors).toContain(`system-genai-${name}-model-arn`);
    });

    test.each([
        ["upper case", "Anthropic.Claude-Haiku-4-5:0"],
        ["no provider segment", "claude-haiku-4-5"],
        ["a space", "anthropic.claude haiku:0"],
        ["a slash", "anthropic/claude-haiku-4-5:0"],
        ["leading whitespace", " anthropic.claude-haiku-4-5:0"],
        ["over the length limit", `anthropic.${"x".repeat(130)}:0`],
    ])("an analysis model id with %s is refused", (_case, id) => {
        const mutate = (c: any) => {
            vectorSearchOff(c);
            models(c).analysisModelId = id;
        };
        expect(resolve(mutate)).toThrow(
            /bedrockModels\.analysisModelId is .*, which is not an Amazon Bedrock model id/
        );
        expect(builder(mutate).errors).toContain("system-genai-analysis-model-format");
    });

    test.each([
        "anthropic.claude-3-sonnet-20240229-v1:0:200k",
        "meta.llama3-2-90b-instruct-v1:0",
        "openai.gpt-oss-120b-1:0",
        "amazon.nova-2-lite-v1:0",
        "mistral.pixtral-large-2502-v1:0",
    ])("the real model id %s is accepted", (id) => {
        const mutate = (c: any) => {
            vectorSearchOff(c);
            models(c).analysisModelId = id;
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });

    test("the embedding model id is checked while vector search is off, since it is still granted", () => {
        const mutate = (c: any) => {
            vectorSearchOff(c);
            models(c).embeddingModelId = "arn:aws:bedrock:us-east-1::foundation-model/x";
        };
        expect(resolve(mutate)).toThrow(/bedrockModels\.embeddingModelId is an ARN/);
        expect(builder(mutate).errors).toContain("system-genai-embedding-model-arn");
    });

    test("no model id is checked while the pipeline is disabled", () => {
        const mutate = (c: any) => {
            vectorSearchOff(c);
            c.app.pipelines.useSystemGenAiMetadata.enabled = false;
            models(c).analysisModelId = "arn:aws:bedrock:us-east-1:1:x";
            models(c).textModelId = "Not An Id";
            models(c).embeddingModelId = "arn:aws:bedrock:us-east-1:1:y";
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });
});

describe("cross-Region inference-profile prefixes", () => {
    test.each(["eu.", "apac.", "au.", "jp.", "in.", "ca."])(
        "a %s profile is accepted in the commercial partition",
        (prefix) => {
            const mutate = (c: any) => {
                vectorSearchOff(c);
                models(c).analysisModelId = `${prefix}anthropic.claude-haiku-4-5-20251001-v1:0`;
            };
            expect(resolve(mutate)).not.toThrow();
            expect(builder(mutate).errors).toEqual([]);
        }
    );

    test.each([
        ["GovCloud", govCloud, "eu."],
        ["GovCloud", govCloud, "au."],
        ["GovCloud", govCloud, "jp."],
        ["GovCloud", govCloud, "in."],
        ["GovCloud", govCloud, "ca."],
        ["the EU Sovereign Cloud", euSovereign, "ca."],
        ["GovCloud", govCloud, "apac."],
        ["the EU Sovereign Cloud", euSovereign, "eu."],
        ["the EU Sovereign Cloud", euSovereign, "global."],
    ])("in %s a %s profile is refused, naming the prefix", (_name, partition, prefix) => {
        const mutate = (c: any) => {
            partition(c);
            models(c).analysisModelId = `${prefix}anthropic.claude-haiku-4-5-20251001-v1:0`;
        };
        expect(resolve(mutate)).toThrow(
            new RegExp(
                `"${prefix.replace(
                    ".",
                    "\\."
                )}" cross-Region inference-profile prefix exists only in the commercial partition`
            )
        );
        expect(builder(mutate).errors).toContain("system-genai-analysis-model-prefix-partition");
    });

    test("the text model goes through the same prefix rules", () => {
        const refused = (c: any) => {
            govCloud(c);
            models(c).analysisModelId = "us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0";
            models(c).textModelId = "global.amazon.nova-2-lite-v1:0";
        };
        expect(resolve(refused)).toThrow(
            /bedrockModels\.textModelId is "global\.amazon\.nova-2-lite-v1:0", whose "global\." cross-Region inference-profile prefix exists only in the commercial partition/
        );
        expect(builder(refused).errors).toContain("system-genai-text-model-prefix-partition");

        const warned = (c: any) => {
            govCloud(c);
            models(c).analysisModelId = "us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0";
            models(c).textModelId = "us.amazon.nova-2-lite-v1:0";
        };
        expect(resolveConfig(build(warned))).not.toThrow();
        expect(warnings()).toContain(
            'bedrockModels.textModelId is "us.amazon.nova-2-lite-v1:0", whose "us." cross-Region'
        );
        expect(warnings()).toContain(
            "verify that this inference profile exists in your GovCloud account"
        );
        expect(builder(warned).warnings).toContain("system-genai-text-model-prefix-unverified");
        expect(builder(warned).errors).toEqual([]);
    });

    test("a profile id's prefix is matched only at the start", () => {
        // "jp" inside the model name is not a prefix: the id is an in-Region model id everywhere.
        const mutate = (c: any) => {
            govCloud(c);
            models(c).analysisModelId = "amazon.jp-model-v1:0";
        };
        expect(resolve(mutate)).not.toThrow();
    });
});

describe("textModelId", () => {
    test("empty is the shipped value and means the analysis model answers (control)", () => {
        expect(
            commercialTemplate.app.pipelines.useSystemGenAiMetadata.bedrockModels.textModelId
        ).toBe("");
        expect(resolve(() => undefined)).not.toThrow();
    });

    test("a model id is accepted", () => {
        const mutate = (c: any) => {
            models(c).textModelId = "amazon.nova-2-lite-v1:0";
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });

    test("is not checked while the GenAI layer is off", () => {
        const mutate = (c: any) => {
            c.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis = false;
            models(c).analysisModelId = "";
            models(c).textModelId = "arn:aws:bedrock:us-east-1:1:x";
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });

    test("a value that is not a string is refused", () => {
        const mutate = (c: any) => {
            models(c).textModelId = 7;
        };
        expect(resolve(mutate)).toThrow(/bedrockModels\.textModelId must be a model id string/);
        expect(builder(mutate).errors).toContain("system-genai-text-model-type");
    });

    test("an Anthropic text model gets the use-case form warning, naming the field", () => {
        resolve((c) => {
            models(c).analysisModelId = "amazon.nova-2-lite-v1:0";
            models(c).textModelId = "global.anthropic.claude-haiku-4-5-20251001-v1:0";
        })();
        expect(warnings()).toContain(
            "pipelines.useSystemGenAiMetadata.bedrockModels.textModelId names an Anthropic model"
        );
        expect(
            builder((c) => {
                models(c).analysisModelId = "amazon.nova-2-lite-v1:0";
                models(c).textModelId = "global.anthropic.claude-haiku-4-5-20251001-v1:0";
            }).warnings
        ).toContain("system-genai-anthropic-use-case-form");
    });
});

describe("inference settings", () => {
    const maxTokensMessage =
        /bedrockModels\.inference\.maxTokens must be an integer between 256 and 8192/;
    const temperatureMessage =
        /bedrockModels\.inference\.temperature must be a number between 0 and 1, or null to send no temperature/;

    test.each([[255], [8193], [1.5], ["2048"], [""]])("maxTokens %p is refused", (value) => {
        const mutate = (c: any) => {
            models(c).inference.maxTokens = value;
        };
        expect(resolve(mutate)).toThrow(maxTokensMessage);
        expect(builder(mutate).errors).toContain("system-genai-inference-max-tokens");
    });

    test.each([[256], [8192]])("maxTokens %p (a bound) is accepted", (value) => {
        const mutate = (c: any) => {
            models(c).inference.maxTokens = value;
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });

    test.each([[-0.1], [1.1], ["0.2"], [""]])("temperature %p is refused", (value) => {
        const mutate = (c: any) => {
            models(c).inference.temperature = value;
        };
        expect(resolve(mutate)).toThrow(temperatureMessage);
        expect(builder(mutate).errors).toContain("system-genai-inference-temperature");
    });

    test.each([[0], [1], [null]])("temperature %p is accepted", (value) => {
        const mutate = (c: any) => {
            // A model that accepts a temperature (the template's Claude Haiku 5.5 refuses one).
            models(c).analysisModelId = "global.anthropic.claude-haiku-4-5-20251001-v1:0";
            models(c).inference.temperature = value;
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });

    test("are checked with the GenAI layer off too, and not while the pipeline is disabled", () => {
        expect(
            resolve((c) => {
                c.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis = false;
                models(c).inference.maxTokens = 0;
            })
        ).toThrow(maxTokensMessage);
        const disabled = (c: any) => {
            vectorSearchOff(c);
            c.app.pipelines.useSystemGenAiMetadata.enabled = false;
            models(c).inference = { maxTokens: 0, temperature: 5 };
            models(c).analysisModelSupportsImages = "no";
        };
        expect(resolve(disabled)).not.toThrow();
        expect(builder(disabled).errors).toEqual([]);
    });

    test("analysisModelSupportsImages must be a boolean", () => {
        const mutate = (c: any) => {
            models(c).analysisModelSupportsImages = "false";
        };
        expect(resolve(mutate)).toThrow(
            /bedrockModels\.analysisModelSupportsImages must be true or false/
        );
        expect(builder(mutate).errors).toContain("system-genai-analysis-model-supports-images");
        const off = (c: any) => {
            models(c).analysisModelSupportsImages = false;
        };
        expect(resolve(off)).not.toThrow();
        expect(builder(off).errors).toEqual([]);
    });
});

describe("the embedding family and width, with vector search on", () => {
    test("a model outside the families is refused, listing them", () => {
        const mutate = (c: any) => {
            models(c).embeddingModelId = "cohere.embed-v4:0";
        };
        expect(resolve(mutate)).toThrow(
            /embeddingModelId is "cohere\.embed-v4:0", which is not a model of a supported embedding family: Amazon Titan Text Embeddings V2 \(for example amazon\.titan-embed-text-v2:0\), Amazon Nova Multimodal Embeddings/
        );
        expect(builder(mutate).errors).toContain("vector-search-embedding-model-family");
    });

    test.each([
        ["amazon.titan-embed-text-v2:0", 3072, "256, 512, 1024"],
        ["amazon.titan-embed-text-v2:0", 1, "256, 512, 1024"],
        ["cohere.embed-multilingual-v3", 512, "1024"],
        ["amazon.nova-2-multimodal-embeddings-v1:0", 512, "256, 384, 1024, 3072"],
    ])("%s at %p dimensions is refused, naming the widths", (id, width, supported) => {
        const mutate = (c: any) => {
            models(c).embeddingModelId = id;
            models(c).embeddingDimensions = width;
        };
        expect(resolve(mutate)).toThrow(
            new RegExp(
                `embeddingDimensions is ${width}, which .* does not produce\\. Supported widths: ${supported}\\.`
            )
        );
        expect(builder(mutate).errors).toContain("vector-search-embedding-dimensions-family");
    });

    test.each([
        ["amazon.titan-embed-text-v2:0", 512],
        ["amazon.nova-2-multimodal-embeddings-v1:0", 3072],
        ["cohere.embed-english-v3", 1024],
    ])("%s at %p dimensions is accepted", (id, width) => {
        const mutate = (c: any) => {
            models(c).embeddingModelId = id;
            models(c).embeddingDimensions = width;
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });

    test("the family is not checked while vector search is off", () => {
        const mutate = (c: any) => {
            vectorSearchOff(c);
            models(c).embeddingModelId = "cohere.embed-v4:0";
            models(c).embeddingDimensions = 1536;
        };
        expect(resolve(mutate)).not.toThrow();
        expect(builder(mutate).errors).toEqual([]);
    });
});

/**
 * Models that refuse a sampling temperature (Config.BEDROCK_MODELS_WITHOUT_TEMPERATURE): every request
 * carrying one answers ValidationException "`temperature` is deprecated for this model", so getConfig()
 * resolves an absent temperature to null for them and refuses a number, and the ConfigBuilder mirrors
 * both. The templates' metadata model, Claude Haiku 5.5, is one of them.
 */
describe("a model that refuses a temperature", () => {
    const HAIKU_55 = "global.anthropic.claude-haiku-5-5";
    const SONNET_55 = "global.anthropic.claude-sonnet-5-5";
    const HAIKU_45 = "global.anthropic.claude-haiku-4-5-20251001-v1:0";
    const RULE = "system-genai-temperature-refused-by-model";
    const temperatureOf = (config: Config.Config) =>
        config.app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature;

    /** The GovCloud template with the test identity, its ALB placeholders filled and the pipeline on. */
    const buildGovCloudTemplate = (mutate: (c: any) => void): any => {
        const config = JSON.parse(JSON.stringify(govcloudTemplate));
        config.env.region = "us-gov-west-1";
        config.env.account = "123456789012";
        config.app.baseStackName = "vamstest";
        config.app.useAlb.domainHost = "vams.example.com";
        config.app.useAlb.certificateArn =
            "arn:aws-us-gov:acm:us-gov-west-1:123456789012:certificate/11111111-2222-3333-4444-555555555555";
        config.app.pipelines.useSystemGenAiMetadata.enabled = true;
        mutate(config);
        return config;
    };

    test("the templates' metadata and CAD STEP default models refuse a temperature, and the templates send none", () => {
        expect(
            Config.bedrockModelRejectsTemperature(models(commercialTemplate).analysisModelId)
        ).toBe(true);
        expect(
            Config.bedrockModelRejectsTemperature(models(govcloudTemplate).analysisModelId)
        ).toBe(true);
        expect(models(commercialTemplate).inference.temperature).toBeNull();
        expect(models(govcloudTemplate).inference.temperature).toBeNull();
        // The CAD STEP agent sends no temperature to any model; its default refuses one too.
        expect(Config.bedrockModelRejectsTemperature(Config.GENAI_DEFAULT_BEDROCK_MODEL_ID)).toBe(
            true
        );
    });

    test.each([[HAIKU_55], [SONNET_55], ["ca.anthropic.claude-haiku-5-5"]])(
        "an absent temperature resolves to null (none sent) with %s as the analysis model",
        (model) => {
            const mutate = (c: any) => {
                models(c).analysisModelId = model;
                delete models(c).inference.temperature;
            };
            expect(temperatureOf(resolve(mutate)())).toBeNull();
            expect(builder(mutate).errors).toEqual([]);
        }
    );

    test("an absent temperature resolves to null with such a text model", () => {
        const config = resolve((c) => {
            models(c).analysisModelId = HAIKU_45;
            models(c).textModelId = "us.anthropic.claude-sonnet-5-5";
            delete models(c).inference.temperature;
        })();
        expect(temperatureOf(config)).toBeNull();
    });

    test("an absent inference block (as a hand-written block omits it) resolves to null", () => {
        const config = resolve((c) => {
            delete models(c).inference;
        })();
        expect(config.app.pipelines.useSystemGenAiMetadata.bedrockModels.inference).toEqual({
            maxTokens: 2048,
            temperature: null,
        });
    });

    test("[control] an absent temperature still resolves to 0.2 with a model that accepts it", () => {
        const config = resolve((c) => {
            models(c).analysisModelId = HAIKU_45;
            delete models(c).inference.temperature;
        })();
        expect(temperatureOf(config)).toBe(0.2);
    });

    test("a number with each listed model as the analysis model is refused", () => {
        expect(Config.BEDROCK_MODELS_WITHOUT_TEMPERATURE).toContain("anthropic.claude-haiku-5-5");
        for (const model of Config.BEDROCK_MODELS_WITHOUT_TEMPERATURE) {
            const mutate = (c: any) => {
                models(c).analysisModelId = `global.${model}`;
                models(c).inference.temperature = 0.2;
            };
            expect(resolve(mutate)).toThrow(/a model that refuses a temperature/);
            expect(`${model}: ${builder(mutate).errors.join(",")}`).toContain(RULE);
        }
    });

    test("the message names the setting, the model field and the fix", () => {
        const mutate = (c: any) => {
            models(c).inference.temperature = 0.2;
        };
        expect(resolve(mutate)).toThrow(
            'Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature is 0.2, but bedrockModels.analysisModelId is "global.anthropic.claude-haiku-5-5", a model that refuses a temperature: Amazon Bedrock answers "`temperature` is deprecated for this model" and every analysis request fails. Set bedrockModels.inference.temperature to null to send no temperature.'
        );
    });

    test("a number with such a text model is refused, naming textModelId", () => {
        const mutate = (c: any) => {
            models(c).analysisModelId = HAIKU_45;
            models(c).textModelId = "us.anthropic.claude-sonnet-5-5";
            models(c).inference.temperature = 0;
        };
        expect(resolve(mutate)).toThrow(
            /temperature is 0, but bedrockModels\.textModelId is "us\.anthropic\.claude-sonnet-5-5"/
        );
        expect(builder(mutate).errors).toContain(RULE);
    });

    test.each([
        [HAIKU_45],
        ["global.anthropic.claude-opus-4-5-20251101-v1:0"],
        ["global.anthropic.claude-opus-4-6-v1"],
        ["global.anthropic.claude-sonnet-4-6"],
    ])("a number with %s, which accepts a temperature, is unchanged", (model) => {
        const mutate = (c: any) => {
            models(c).analysisModelId = model;
            models(c).inference.temperature = 0.2;
        };
        expect(temperatureOf(resolve(mutate)())).toBe(0.2);
        expect(builder(mutate).errors).toEqual([]);
    });

    test("a null temperature with such a model is accepted", () => {
        const mutate = (c: any) => {
            models(c).analysisModelId = SONNET_55;
            models(c).inference.temperature = null;
        };
        expect(temperatureOf(resolve(mutate)())).toBeNull();
        expect(builder(mutate).errors).toEqual([]);
    });

    test("a number is not refused while the GenAI layer is off or the pipeline is disabled", () => {
        const layerOff = (c: any) => {
            c.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis = false;
            models(c).inference.temperature = 0.2;
        };
        expect(resolve(layerOff)).not.toThrow();
        expect(builder(layerOff).errors).toEqual([]);
        const disabled = (c: any) => {
            vectorSearchOff(c);
            c.app.pipelines.useSystemGenAiMetadata.enabled = false;
            models(c).inference.temperature = 0.2;
        };
        expect(resolve(disabled)).not.toThrow();
        expect(builder(disabled).errors).toEqual([]);
    });

    test("the GovCloud template: null as shipped resolves, 0.2 is refused, an absent block resolves to null", () => {
        expect(temperatureOf(resolveConfig(buildGovCloudTemplate(() => undefined))())).toBeNull();
        expect(
            resolveConfig(
                buildGovCloudTemplate((c) => {
                    models(c).inference.temperature = 0.2;
                })
            )
        ).toThrow(/bedrockModels\.analysisModelId is "us-gov\.anthropic\.claude-haiku-5-5"/);
        expect(
            temperatureOf(
                resolveConfig(
                    buildGovCloudTemplate((c) => {
                        delete models(c).inference;
                    })
                )()
            )
        ).toBeNull();
    });

    test("the ConfigBuilder writes null over the preset's 0.2 or a cleared field once such a model is chosen", () => {
        const temperature = (c: any) => models(c).inference.temperature;
        for (const start of [0.2, ""]) {
            const { config, changes } = applyDerived(
                build((c) => {
                    models(c).analysisModelId = SONNET_55;
                    models(c).inference.temperature = start;
                })
            );
            expect(temperature(config)).toBeNull();
            expect(changes.map((change) => change.path)).toContain(
                `${MODELS}.inference.temperature`
            );
        }
        // Any other number is the operator's: kept, and flagged by the validation rule.
        const typed = applyDerived(
            build((c) => {
                models(c).inference.temperature = 0.5;
            })
        );
        expect(temperature(typed.config)).toBe(0.5);
        expect(evaluateRules(typed.config).map((rule) => rule.id)).toContain(RULE);
        // A model that accepts a temperature keeps the 0.2.
        const accepted = applyDerived(
            build((c) => {
                models(c).analysisModelId = HAIKU_45;
                models(c).inference.temperature = 0.2;
            })
        );
        expect(temperature(accepted.config)).toBe(0.2);
        expect(accepted.changes).toEqual([]);
    });
});
