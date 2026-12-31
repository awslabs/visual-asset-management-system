/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */

/**
 * Profile presets for the config builder.
 *
 * These are literal copies of the three deploy templates:
 *   - infra/config/config.template.commercial.json
 *   - infra/config/config.template.govcloud.json
 *   - infra/config/config.template.eusovereign.json
 *
 * Keep them byte-for-byte in sync with those files. `makeDefaultConfig()`
 * returns a deep clone so callers can freely mutate. GovCloud differs from
 * Commercial in the values buildGovCloud() sets (FIPS, KMS, govCloud, VPC with
 * cross-Region S3 endpoints off, OpenSearch serverless-vs-provisioned, Location
 * Service, ALB-vs-CloudFront, vector search off, the system GenAI pipeline off
 * with a GovCloud model id). EU Sovereign Cloud is GovCloud with the values
 * buildEuSovereign() sets (region, FIPS off, aws-eusc certificate ARN,
 * amazonaws.eu ECR URIs, empty embedding and analysis model ids).
 */

import type { ConfigShape, Profile } from "./types";
import { cloneConfig } from "./pathUtils";
import { ADDON_DEFAULTS } from "./addon";

/** Cosmos model trees are identical across both profiles — share one literal. */
const COSMOS_DEFAULT = {
    enabled: false,
    huggingFaceToken: "",
    huggingFaceTokenSecretArn: "",
    useCodeBuild: false,
    useWarmInstances: false,
    warmInstanceCount: 1,
    modelsPredict: {
        text2world2B_v2: {
            enabled: false,
            autoRegisterWithVAMS: true,
            instanceTypes: ["g6e.12xlarge", "g5.12xlarge", "g5.48xlarge"],
            maxVCpus: 192,
        },
        video2world2B_v2: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.12xlarge", "g5.12xlarge", "g5.48xlarge"],
            maxVCpus: 192,
        },
        text2world14B_v2: {
            enabled: false,
            autoRegisterWithVAMS: true,
            instanceTypes: ["g6e.48xlarge", "p5.48xlarge"],
            maxVCpus: 192,
        },
        video2world14B_v2: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.48xlarge", "p5.48xlarge"],
            maxVCpus: 192,
        },
    },
    modelsTransfer: {
        transfer2B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.48xlarge", "p5.48xlarge"],
            maxVCpus: 192,
        },
    },
    modelsReason: {
        reason2B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.12xlarge", "g5.12xlarge"],
            maxVCpus: 192,
        },
        reason8B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.12xlarge", "g6e.24xlarge"],
            maxVCpus: 192,
        },
    },
};

const GR00T_DEFAULT = {
    enabled: false,
    huggingFaceToken: "",
    huggingFaceTokenSecretArn: "",
    useCodeBuild: false,
    useWarmInstances: false,
    warmInstanceCount: 1,
    modelsFinetune: {
        gr00tN1_7_3B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            instanceTypes: ["g6e.4xlarge", "g6e.12xlarge"],
            maxVCpus: 192,
        },
    },
};

const FOUNDATIONFLOW_DEFAULT = {
    enabled: false,
    acceptNvidiaNonCommercialLicense: false,
    huggingFaceToken: "",
    huggingFaceTokenSecretArn: "",
    useCodeBuild: false,
    autoRegisterWithVAMS: true,
    autoTriggerOnFileExtensionsUpload: "",
    instanceTypes: ["g6.2xlarge", "g5.2xlarge", "g6e.xlarge"],
    maxVCpus: 32,
};

/** FoundationFlow's instance types in GovCloud and the EU Sovereign Cloud, mirroring config.ts
 * RESTRICTED_PARTITION_FOUNDATIONFLOW_INSTANCE_TYPES: G6 only, the family both offer. */
const RESTRICTED_PARTITION_FOUNDATIONFLOW_INSTANCE_TYPES = ["g6.2xlarge", "g6.4xlarge"];

const COSMOS3_DEFAULT = {
    enabled: false,
    huggingFaceToken: "",
    huggingFaceTokenSecretArn: "",
    useCodeBuild: false,
    useWarmInstances: false,
    warmInstanceCount: 1,
    modelsOmni: {
        nano16B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.12xlarge", "g6e.24xlarge", "g6e.48xlarge"],
            maxVCpus: 192,
        },
        super64B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["p5.48xlarge", "p5e.48xlarge", "p4de.24xlarge"],
            maxVCpus: 192,
        },
        superText2Image64B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            instanceTypes: ["p5.48xlarge", "p5e.48xlarge"],
            maxVCpus: 192,
        },
        superImage2Video64B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["p5.48xlarge", "p5e.48xlarge", "p4de.24xlarge"],
            maxVCpus: 192,
        },
        edge4B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.2xlarge", "g6e.4xlarge", "g5.4xlarge", "g5.8xlarge"],
            maxVCpus: 64,
        },
        edgeReason4B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.2xlarge", "g6e.4xlarge", "g5.4xlarge", "g5.8xlarge"],
            maxVCpus: 64,
        },
        nanoReason16B: {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: ["g6e.12xlarge", "g6e.24xlarge", "g6e.48xlarge"],
            maxVCpus: 192,
        },
    },
};

const IMAGE_TO_3D_DEFAULT = {
    enabled: false,
    huggingFaceToken: "",
    huggingFaceTokenSecretArn: "",
    useCodeBuild: true,
    autoRegisterWithVAMS: true,
    autoTriggerOnFileExtensionsUpload: "",
    instanceTypes: [
        "g6e.xlarge",
        "g6e.2xlarge",
        "g6e.4xlarge",
        "g6.2xlarge",
        "g6.4xlarge",
        "g6.8xlarge",
        "g5.2xlarge",
        "g5.4xlarge",
        "g5.8xlarge",
    ],
    maxVCpus: 48,
    modelCacheGeneration: 0,
    models: {
        sam3d: { enabled: false },
        stable3dgen: { enabled: true },
        trellis2: { enabled: false },
        triposr: { enabled: false },
        step1x3d: { enabled: false },
        hunyuan3d: { enabled: false },
        blenderagent: {
            enabled: false,
            bedrockModelId: "global.openai.gpt-6-astra",
            useStabilityImageEditing: true,
        },
    },
};

const COMMERCIAL: ConfigShape = {
    name: "vams",
    env: {
        account: null,
        region: null,
        loadContextIgnoreVPCStacks: false,
    },
    app: {
        baseStackName: "prod",
        assetBuckets: {
            createNewBucket: true,
            defaultNewBucketSyncDatabaseId: "default",
            presignedUrlNetworkRestrictions: {
                allowedIpRanges: [],
                allowedVpceIds: [],
            },
            useS3TransferAcceleration: false,
            tagSyncedObjects: true,
            autoCreateAssets: true,
            autoCreateDatabases: false,
            runtimeRegistration: {
                enabled: false,
                regions: [],
                maxBuckets: 25,
            },
            externalAssetBuckets: null,
        },
        adminUserId: "administrator",
        adminEmailAddress: "adminEmail@example.com",
        iamRoleConfig: {
            useCustomBootstrapRoles: false,
            useCustomVamsStackRoles: false,
        },
        useFips: false,
        useWaf: true,
        addStackCloudTrailLogs: true,
        useKmsCmkEncryption: {
            enabled: false,
            optionalExternalCmkArn: null,
        },
        govCloud: {
            enabled: false,
            il6Compliant: false,
        },
        useGlobalVpc: {
            enabled: false,
            useForAllLambdas: false,
            addVpcEndpoints: true,
            addCrossRegionS3Endpoints: true,
            optionalExternalVpcId: null,
            optionalExternalIsolatedSubnetIds: null,
            optionalExternalPrivateSubnetIds: null,
            optionalExternalPublicSubnetIds: null,
            vpcCidrRange: "10.1.0.0/16",
            isolatedSubnetCidrMask: 23,
            privateSubnetCidrMask: 26,
            publicSubnetCidrMask: 26,
        },
        openSearch: {
            useServerless: {
                enabled: true,
                nextGen: true,
                allowPublic: true,
                enableStandbyReplicas: true,
                minIndexingOcu: 2,
                maxIndexingOcu: 16,
                minSearchOcu: 2,
                maxSearchOcu: 16,
                deployDeferredIndexSchema: false,
            },
            useProvisioned: {
                enabled: false,
                availabilityZoneCount: 2,
                numberOfShards: 1,
                dataNodeInstanceType: "r7g.large.search",
                masterNodeInstanceType: "r7g.large.search",
                ebsInstanceNodeSizeGb: 120,
            },
            reindexOnCdkDeploy: false,
        },
        vectorSearch: {
            enabled: true,
            indexingConcurrency: 5,
            reindexOnCdkDeploy: false,
        },
        useLocationService: { enabled: true },
        useAlb: {
            enabled: false,
            usePublicSubnet: false,
            addAlbS3SpecialVpcEndpoint: true,
            domainHost: "vams1.example.com",
            certificateArn: "arn:aws:acm:<REGION>:<ACCOUNTID>:certificate/<CERTIFICATEID>",
            optionalHostedZoneId: null,
        },
        useCloudFront: {
            enabled: true,
            customDomain: {
                enabled: false,
                domainHost: "",
                certificateArn: "",
                optionalHostedZoneId: "",
            },
        },
        pipelines: {
            deadlineCloudExecutionTypeEnabled: false,
            externalPipelineBridges: [],
            executionLogReadPrefixes: [
                "/aws/vendedlogs/VAMSStateMachine-*",
                "/aws/vendedlogs/VAMSstateMachine-*",
                "/aws/vendedlogs/Pipelines/*",
                "/aws/batch/job",
                "/aws/sagemaker/TrainingJobs",
            ],
            useConversion3dBasic: {
                enabled: true,
                autoRegisterWithVAMS: true,
                enableStepInput: false,
                batchTier: {
                    enabled: false,
                    maxMemoryGiB: 120,
                },
                nvidiaCadConverter: {
                    enabled: false,
                    enableAutoCadRevitInput: false,
                    cpuOnlyWithLicense: false,
                    useCodeBuild: false,
                    instanceTypes: [
                        "g5.2xlarge",
                        "g5.4xlarge",
                        "g5.8xlarge",
                        "g5.16xlarge",
                        "g6.2xlarge",
                        "g6.4xlarge",
                        "g6.8xlarge",
                        "g6.16xlarge",
                    ],
                },
            },
            usePreview3dThumbnail: {
                enabled: false,
                autoRegisterWithVAMS: true,
                autoRegisterAutoTriggerOnFileUpload: true,
                computeTiers: {
                    standard: { vcpu: 4, memoryGiB: 16 },
                    large: { vcpu: 16, memoryGiB: 120 },
                },
                largeTierThresholdGiB: 2,
                launchRate: { perAssetPerMinute: 0, perWorkflowPerMinute: 0 },
            },
            useMediaPreviews: {
                enabled: false,
                autoRegisterAutoTriggerOnFileUpload: false,
                downscaleSelfPreviewableImages: false,
                launchRate: { perAssetPerMinute: 0, perWorkflowPerMinute: 0 },
            },
            useSystemGenAiMetadata: {
                enabled: true,
                autoRegisterWithVAMS: true,
                autoRegisterAutoTriggerOnFileUpload: true,
                launchRate: { perAssetPerMinute: 0, perWorkflowPerMinute: 0 },
                useFargateRenderer: false,
                useGenAiAnalysis: true,
                bedrockModels: {
                    analysisModelId: "global.anthropic.claude-haiku-5-5",
                    textModelId: "",
                    analysisModelSupportsImages: true,
                    embeddingModelId: "amazon.titan-embed-text-v2:0",
                    embeddingDimensions: 1024,
                    // Claude Haiku 5.5 refuses a temperature, so none is sent.
                    inference: {
                        maxTokens: 2048,
                        temperature: null,
                    },
                },
                lambdaLimits: {
                    maxInputFileSizeMb: 2048,
                    maxPointCloudPoints: 20000000,
                },
                bedrockGuardrail: {
                    guardrailIdentifier: "",
                    guardrailVersion: "",
                    create: {
                        enabled: true,
                        promptAttackInputStrength: "LOW",
                        piiFilter: "anonymize",
                    },
                },
            },
            useConversionCoordinateTransform: {
                enabled: false,
                useCodeBuild: false,
                autoRegisterWithVAMS: true,
                autoRegisterAutoTriggerOnFileUpload: false,
            },
            useCogConversion: {
                enabled: false,
                useCodeBuild: false,
                autoRegisterWithVAMS: true,
                autoRegisterAutoTriggerOnFileUpload: false,
            },
            useGenAiCadStepAgent: {
                enabled: false,
                runtime: "agentcore",
                useCodeBuild: true,
                autoRegisterWithVAMS: true,
                autoRegisterAutoTriggerOnFileUpload: false,
                bedrockModelId: "global.anthropic.claude-opus-5-5",
                openAi: { modelId: "", apiKeySecretArn: "" },
                allowInternetResearch: false,
                bedrockGuardrail: { guardrailId: "", guardrailVersion: "" },
                agentCore: {
                    warmSessionSlots: 0,
                    idleRuntimeSessionTimeoutSeconds: 900,
                    maxLifetimeSeconds: 28800,
                },
                maxRunSeconds: 3600,
            },
            usePreviewPcPotreeViewer: {
                enabled: false,
                autoRegisterWithVAMS: true,
                autoRegisterAutoTriggerOnFileUpload: true,
            },
            useGenAiVideoSopBom: {
                enabled: false,
                useCodeBuild: false,
                autoRegisterWithVAMS: true,
                bedrockModelId: "global.anthropic.claude-sonnet-5-5",
                limits: {
                    maxVideoFiles: 4,
                    maxTotalDurationMinutes: 240,
                },
            },
            useSplatToolbox: {
                enabled: false,
                useCodeBuild: false,
                autoRegisterWithVAMS: true,
            },
            useRapidPipeline: {
                useEcs: {
                    enabled: false,
                    ecrContainerImageURI:
                        "<ACCOUNTID>.dkr.ecr.<REGION>.amazonaws.com/<ECR-REPOSITORY>/<IMAGE-ID>:<IMAGE-TAG>",
                    autoRegisterWithVAMS: true,
                },
                useEks: {
                    enabled: false,
                    ecrContainerImageURI:
                        "<ACCOUNTID>.dkr.ecr.<REGION>.amazonaws.com/<ECR-REPOSITORY>/<IMAGE-ID>:<IMAGE-TAG>",
                    autoRegisterWithVAMS: true,
                    eksClusterVersion: "1.36",
                    nodeInstanceType: "m5.2xlarge",
                    minNodes: 1,
                    maxNodes: 10,
                    desiredNodes: 2,
                    jobTimeout: 7200,
                    jobMemory: "16Gi",
                    jobCpu: "2000m",
                    jobBackoffLimit: 2,
                    jobTTLSecondsAfterFinished: 600,
                    observability: {
                        enableControlPlaneLogs: false,
                        enableContainerInsights: false,
                    },
                },
            },
            useModelOps: {
                enabled: false,
                ecrContainerImageURI:
                    "<ACCOUNTID>.dkr.ecr.<REGION>.amazonaws.com/<ECR-REPOSITORY>/<IMAGE-ID>:<IMAGE-TAG>",
                autoRegisterWithVAMS: true,
            },
            useIsaacLabTraining: {
                enabled: false,
                acceptNvidiaEula: false,
                useCodeBuild: false,
                autoRegisterWithVAMS: true,
                keepWarmInstance: false,
                instanceTypes: [
                    "g6.4xlarge",
                    "g6.8xlarge",
                    "g6.16xlarge",
                    "gr6.4xlarge",
                    "gr6.8xlarge",
                    "g6e.2xlarge",
                    "g6e.4xlarge",
                    "g6e.8xlarge",
                    "g5.4xlarge",
                    "g5.8xlarge",
                    "g5.16xlarge",
                ],
            },
            useNvidiaCosmos: cloneConfig(COSMOS_DEFAULT),
            useNvidiaCosmos3: cloneConfig(COSMOS3_DEFAULT),
            useNvidiaGr00t: cloneConfig(GR00T_DEFAULT),
            useNvidiaFoundationFlow: cloneConfig(FOUNDATIONFLOW_DEFAULT),
            useImageTo3d: cloneConfig(IMAGE_TO_3D_DEFAULT),
            useZipDownloads: {
                enabled: false,
                maxFilesPerRequest: 100000,
                maxTotalBytesPerRequest: 5497558138880,
                maxActiveRequestsPerUser: 5,
                computeVcpu: 16,
                computeMemoryGiB: 32,
                useCodeBuild: false,
            },
        },
        addons: {
            useGarnetFramework: {
                enabled: false,
                garnetApiEndpoint: "",
                garnetApiToken: "",
                garnetIngestionQueueSqsUrl: "",
            },
            usePhysnaSync: {
                enabled: false,
                tenantId: "",
                apiBaseEndpoint: "https://app-api.physna.com/v3/",
                authTokenEndpoint:
                    "https://physna-app.auth.us-east-2.amazoncognito.com/oauth2/token",
                authType: "cognito",
                credentialsSecretArn: "",
                clientId: "",
                clientSecret: "",
            },
            ...ADDON_DEFAULTS,
        },
        authProvider: {
            presignedUrlTimeoutSeconds: 86400,
            authorizerOptions: {
                allowedIpRanges: [],
                defaultUserRoleName: "",
            },
            useCognito: {
                enabled: true,
                useSaml: false,
                useOidc: false,
                useUserPasswordAuthFlow: false,
                credTokenTimeoutSeconds: 3600,
                retainLegacyGroupsAttribute: false,
                additionalTokenAudiences: [],
            },
            useExternalOAuthIdp: {
                enabled: false,
                idpDisplayName: "",
                idpAuthProviderUrl: null,
                idpAuthClientId: null,
                idpAuthProviderScope: null,
                idpAuthProviderScopeMfa: null,
                idpAuthPrincipalDomain: null,
                idpAuthProviderTokenEndpoint: null,
                idpAuthProviderAuthorizationEndpoint: null,
                idpAuthProviderDiscoveryEndpoint: null,
                lambdaAuthorizorJWTIssuerUrl: null,
                lambdaAuthorizorJWTAudience: null,
                lambdaAuthorizorJWTAudienceClaims: ["aud"],
                lambdaAuthorizorJWTUserIdClaim: "",
                additionalTokenAudiences: [],
            },
        },
        auditLogging: {
            recordReads: true,
            search: {
                enabled: true,
                maxQueryWindowDays: 31,
                maxRows: 1000,
                maxConcurrentQueries: 5,
                maxConcurrentQueriesPerUser: 2,
                queryDeadlineSeconds: 300,
                longPollWaitSeconds: 20,
                maxContainsTermLength: 64,
                maxContainsTerms: 3,
                handleRetentionMinutes: 60,
            },
        },
        uploadSessions: {
            enabled: true,
            expiryDays: 7,
            maxOpenSessionsPerUser: 25,
            defaultPartSizeMiB: 32,
            maxFilesPerSession: 10000,
            maxSessionBytesGiB: 10240,
            maxOpenBytesPerUserGiB: 51200,
            urlExpirySeconds: 3600,
            clientRequestsPerSecond: 5,
            moveMaxConcurrency: 10,
        },
        webUi: {
            optionalBannerHtmlMessage: "",
            allowUnsafeEvalFeatures: false,
            allowLocalhostAuthCallbacks: false,
        },
        api: {
            apiType: "APIGATEWAY_REST",
            apiGatewayRest: {
                globalRateLimit: 50,
                globalBurstLimit: 100,
                endpointType: "REGIONAL",
                optionalExternalPrivateApigVPCEId: "",
                apiGatewayTimeoutTime: 29,
                customDomain: {
                    enabled: false,
                    domainHost: "",
                    certificateArn: "",
                    optionalHostedZoneId: "",
                },
            },
        },
        metadataSchema: {
            autoLoadDefaultAssetLinksSchema: true,
            autoLoadDefaultDatabaseSchema: true,
            autoLoadDefaultAssetSchema: true,
            autoLoadDefaultAssetFileSchema: true,
        },
        compliance: {
            autoLoadDefaultSchema: true,
            quarantineBlocksDownload: false,
        },
        workflows: {
            executionQueue: {
                enabled: true,
                maxInFlight: 100,
                systemMaxInFlight: 25,
                maxQueued: 5000,
                maxQueueWaitHours: 24,
                fairness: "perAsset",
            },
        },
    },
};

/**
 * The GovCloud preset is the Commercial preset with the ~13 GovCloud-specific
 * overrides applied. Building it from a clone guarantees the two stay
 * structurally identical except for the documented differences.
 */
function buildGovCloud(): ConfigShape {
    const cfg = cloneConfig(COMMERCIAL);
    cfg.app.useFips = true;
    // Off until the service availability of the queue's parts is confirmed in the restricted partitions.
    cfg.app.workflows.executionQueue.enabled = false;
    cfg.app.useKmsCmkEncryption.enabled = true;
    cfg.app.govCloud.enabled = true;
    cfg.app.useGlobalVpc.enabled = true;
    // Cross-Region AWS PrivateLink to Amazon S3 exists in the commercial partition only, and
    // getConfig() refuses this flag elsewhere once a bucket in another Region is added.
    cfg.app.useGlobalVpc.addCrossRegionS3Endpoints = false;
    cfg.app.openSearch.useServerless.enabled = false;
    cfg.app.openSearch.useServerless.nextGen = false;
    cfg.app.openSearch.useServerless.allowPublic = false;
    cfg.app.openSearch.useServerless.enableStandbyReplicas = false;
    cfg.app.openSearch.useProvisioned.enabled = true;
    cfg.app.useLocationService.enabled = false;
    cfg.app.useAlb.enabled = true;
    // Set explicitly: the commercial base now carries an aws-partition ARN, so this is no
    // longer inherited.
    cfg.app.useAlb.certificateArn =
        "arn:aws-us-gov:acm:<REGION>:<ACCOUNTID>:certificate/<CERTIFICATEID>";
    cfg.app.useCloudFront.enabled = false;
    // Off in the restricted partitions; Amazon Bedrock model access there is a manual, two-account step.
    cfg.app.vectorSearch.enabled = false;
    cfg.app.pipelines.useSystemGenAiMetadata.enabled = false;
    // Amazon Bedrock Guardrails is offered in AWS GovCloud (US), and getConfig() refuses a pipeline that
    // calls Amazon Bedrock with no guardrail, so the deployment creates one there as in commercial.
    cfg.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled = true;
    // The GovCloud preset names the "us-gov." inference profile; getConfig() also accepts a "us."
    // profile there, with a warning. Claude Haiku 5.5 refuses a temperature, so the preset sends none,
    // as the commercial one does.
    cfg.app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId =
        "us-gov.anthropic.claude-haiku-5-5";
    // Left empty: one model id serves the Video SOP/BOM pipeline's text and vision calls, and the
    // commercial default is a "global." inference profile, which getConfig() rejects here.
    cfg.app.pipelines.useGenAiVideoSopBom.bedrockModelId = "";
    // AgentCore Runtime is commercial-only, so the restricted presets ship the Fargate runtime. The
    // GovCloud preset names Claude Opus 5.5 through its "us-gov." inference profile.
    cfg.app.pipelines.useGenAiCadStepAgent.runtime = "fargate";
    cfg.app.pipelines.useGenAiCadStepAgent.bedrockModelId = "us-gov.anthropic.claude-opus-5-5";
    // Left empty for the same reason as the labeling model id: the "global." inference profile exists only
    // in the commercial partition.
    cfg.app.pipelines.useImageTo3d.models.blenderagent.bedrockModelId = "";
    // The Stability AI image-editing models run only through their us. inference profiles, which exist
    // only in the commercial partition.
    cfg.app.pipelines.useImageTo3d.models.blenderagent.useStabilityImageEditing = false;
    // The NVIDIA converter's GPU instance types are g6 4xlarge and larger here (config.ts
    // RESTRICTED_PARTITION_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES): neither AWS GovCloud (US) Region nor the
    // EU Sovereign Cloud offers G5 instances, and the 2xlarge types are not verified there.
    cfg.app.pipelines.useConversion3dBasic.nvidiaCadConverter.instanceTypes = [
        "g6.4xlarge",
        "g6.8xlarge",
        "g6.16xlarge",
    ];
    // The other GPU pipelines list only offered types too: neither GovCloud Region offers G5 or G6e, so
    // Isaac Lab keeps its G6 and Gr6 sizes (config.ts RESTRICTED_PARTITION_ISAAC_LAB_INSTANCE_TYPES) and
    // Image to 3D its G6 sizes, and the Cosmos tiers sized for P5 list p5.48xlarge alone, which AWS
    // GovCloud (US-West) offers (P5e and P4de are offered in neither Region). The tiers sized for G6e or
    // G5 keep the commercial lists, which name no type offered here, so getConfig() refuses them
    // (checkGpuInstanceTypeOfferings).
    cfg.app.pipelines.useIsaacLabTraining.instanceTypes = [
        "g6.4xlarge",
        "g6.8xlarge",
        "g6.16xlarge",
        "gr6.4xlarge",
        "gr6.8xlarge",
    ];
    cfg.app.pipelines.useImageTo3d.instanceTypes = ["g6.2xlarge", "g6.4xlarge", "g6.8xlarge"];
    cfg.app.pipelines.useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes = [
        "p5.48xlarge",
    ];
    cfg.app.pipelines.useNvidiaCosmos.modelsPredict.video2world14B_v2.instanceTypes = [
        "p5.48xlarge",
    ];
    cfg.app.pipelines.useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes = ["p5.48xlarge"];
    cfg.app.pipelines.useNvidiaFoundationFlow.instanceTypes = [
        ...RESTRICTED_PARTITION_FOUNDATIONFLOW_INSTANCE_TYPES,
    ];
    cfg.app.pipelines.useNvidiaCosmos3.modelsOmni.super64B.instanceTypes = ["p5.48xlarge"];
    cfg.app.pipelines.useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes = [
        "p5.48xlarge",
    ];
    cfg.app.pipelines.useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes = [
        "p5.48xlarge",
    ];
    return cfg;
}

const GOVCLOUD: ConfigShape = buildGovCloud();

/**
 * The EU Sovereign Cloud preset is the GovCloud preset with 5 further
 * differences: the fixed `eusc-de-east-1` region, FIPS off, an `aws-eusc`
 * partition certificate ARN, `amazonaws.eu` ECR image URIs, and the Image to 3D
 * images built locally rather than by AWS CodeBuild.
 */
function buildEuSovereign(): ConfigShape {
    const cfg = cloneConfig(GOVCLOUD);
    cfg.env.region = "eusc-de-east-1";
    cfg.app.useFips = false;
    cfg.app.useAlb.certificateArn =
        "arn:aws-eusc:acm:<REGION>:<ACCOUNTID>:certificate/<CERTIFICATEID>";
    const euEcr =
        "<ACCOUNTID>.dkr.ecr.<REGION>.amazonaws.eu/<ECR-REPOSITORY>/<IMAGE-ID>:<IMAGE-TAG>";
    cfg.app.pipelines.useRapidPipeline.useEcs.ecrContainerImageURI = euEcr;
    cfg.app.pipelines.useRapidPipeline.useEks.ecrContainerImageURI = euEcr;
    cfg.app.pipelines.useModelOps.ecrContainerImageURI = euEcr;
    // No embedding or analysis model is verified in the partition, so neither is preset, and the
    // pipeline's GenAI layer is off: enabling the pipeline there yields an attributes-only run.
    cfg.app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId = "";
    cfg.app.pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId = "";
    // With no model preset, the template keeps the default temperature the GovCloud preset leaves out.
    cfg.app.pipelines.useSystemGenAiMetadata.bedrockModels.inference.temperature = 0.2;
    // No GenAI CAD STEP agent model is verified in the partition either, so the id is left for the operator.
    cfg.app.pipelines.useGenAiCadStepAgent.bedrockModelId = "";
    cfg.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis = false;
    // Amazon Bedrock Guardrails availability there is unverified and the attributes-only pipeline makes
    // no Amazon Bedrock call, so no guardrail is created; turning on the GenAI layer requires one.
    cfg.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled = false;
    // CodeBuild is not offered in the EU Sovereign Cloud (config.ts codeBuildSupportedPartitions).
    cfg.app.pipelines.useGenAiCadStepAgent.useCodeBuild = false;
    // The in-account CodeBuild container build is supported in the aws and aws-us-gov partitions.
    cfg.app.pipelines.useImageTo3d.useCodeBuild = false;
    // Audit log search needs Amazon CloudWatch Logs Insights, which the EU Sovereign Cloud lacks.
    // The recording of audit events is not affected.
    cfg.app.auditLogging.search.enabled = false;
    // G6 is the partition's only accelerated family, so Isaac Lab lists G6 sizes alone. No P5 either:
    // getConfig() refuses every Cosmos, Cosmos 3 and Gr00t tier's shipped list here, so the lists stay
    // commercial.
    cfg.app.pipelines.useIsaacLabTraining.instanceTypes = [
        "g6.4xlarge",
        "g6.8xlarge",
        "g6.16xlarge",
    ];
    cfg.app.pipelines.useNvidiaCosmos = cloneConfig(COSMOS_DEFAULT);
    cfg.app.pipelines.useNvidiaFoundationFlow.instanceTypes = [
        ...RESTRICTED_PARTITION_FOUNDATIONFLOW_INSTANCE_TYPES,
    ];
    cfg.app.pipelines.useNvidiaCosmos3 = cloneConfig(COSMOS3_DEFAULT);
    return cfg;
}

const EUSOVEREIGN: ConfigShape = buildEuSovereign();

/** Return a fresh, mutable config object for the given profile. */
export function makeDefaultConfig(profile: Profile): ConfigShape {
    return cloneConfig(
        profile === "eusovereign" ? EUSOVEREIGN : profile === "govcloud" ? GOVCLOUD : COMMERCIAL
    );
}
