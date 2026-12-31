/* eslint-disable @typescript-eslint/no-unused-vars */
/*
 * Copyright 2023 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 * SPDX-License-Identifier: Apache-2.0
 */
import { RemovalPolicy } from "aws-cdk-lib";
import { Runtime } from "aws-cdk-lib/aws-lambda";
import * as codebuild from "aws-cdk-lib/aws-codebuild";
import { readFileSync } from "fs";
import { join } from "path";
import * as dotenv from "dotenv";
import * as cdk from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import { region_info } from "aws-cdk-lib";
import { oidcSettings } from "./oidc-config";
import { samlSettings } from "./saml-config";
import type { ConfigAddonLane } from "./addon/addonConfig";
import { searchLambdasInVpc } from "../lib/helper/searchPlacement";
import {
    DEFAULT_SUBNET_MASKS,
    hasCustomSubnetMasks,
    resolveSubnetMasks,
    usesExternalVpc,
    validateSubnetSizing,
    vpcAvailabilityZoneCount,
    vpcHasPrivateAndPublicSubnets,
} from "../lib/helper/vpcSubnetLayout";
import {
    addonVpcRequiringFeatures,
    applyAddonConfigDefaults,
    validateAddonConfig,
    warnAddonCodeBuildPartition,
} from "./addon/addonConfig";
import {
    CONFIG_FILE_CONTEXT_KEY,
    DEFAULT_CONFIG_FILE_NAME,
    resolveConfigFilePath,
} from "./configFile";
import { validateOutboundHttpsEndpoint } from "./outboundEndpoint";
import embeddingModelTable from "../../backend/backend/common/vectorsearch/embeddingModels.json";

dotenv.config({ quiet: true });

// ============================================================================================
// Constants that shape the deployment
//
// Every value here reaches synthesized infrastructure: either imported directly by lib/ or bin/, or
// written into the config object by getConfig() and consumed from there. Changing one changes what
// CloudFormation receives.
// ============================================================================================

export const VAMS_VERSION = "2.7.1";

export const LAMBDA_PYTHON_RUNTIME = Runtime.PYTHON_3_12;
export const LAMBDA_NODE_RUNTIME = Runtime.NODEJS_22_X;
export const LAMBDA_MEMORY_SIZE = 5308;
export const OPENSEARCH_VERSION = cdk.aws_opensearchservice.EngineVersion.OPENSEARCH_3_5;
export const OPENSEARCH_VERSION_EUSOVEREIGN =
    cdk.aws_opensearchservice.EngineVersion.OPENSEARCH_2_19;
export const CODEBUILD_BUILD_IMAGE = codebuild.LinuxBuildImage.STANDARD_7_0;

export const STACK_WAF_DESCRIPTION =
    "(SO9299) (uksb-1608h3hqer) (VAMS-WAF) (version:" +
    VAMS_VERSION +
    ") WAF Components for the Visual Asset Management Systems";
export const STACK_CORE_DESCRIPTION =
    "(SO9299) (uksb-1608h3hqer) (VAMS-CORE) (version:" +
    VAMS_VERSION +
    ") Primary Components for the Visual Asset Management Systems";
export const STACK_XREGION_DESCRIPTION =
    "(SO9299) (uksb-1608h3hqer) (VAMS-XREGION) (version:" +
    VAMS_VERSION +
    ") Cross-Region asset bucket notification components for the Visual Asset Management Systems";
export const STACK_ORIGIN_VERIFY_DESCRIPTION =
    "(SO9299) (uksb-1608h3hqer) (VAMS-ORIGINVERIFY) (version:" +
    VAMS_VERSION +
    ") API origin verification secret for the Visual Asset Management Systems";

// Custom Authorizer Configuration
export const CUSTOM_AUTHORIZER_IGNORED_PATHS = ["/api/amplify-config", "/api/version"];

// Backend API implementation type. Only API Gateway REST is supported today; the value is
// fixed so the api-nestedStack can select an implementation construct and future API types
// (e.g. an ALB-based entry point) can be added without changing the selection contract.
export const API_TYPE_APIGATEWAY_REST = "APIGATEWAY_REST";
export const SUPPORTED_API_TYPES = [API_TYPE_APIGATEWAY_REST];

/**
 * Secrets Manager secret ARN shape accepted for a HuggingFace token secret: the complete ARN,
 * including the random six-character suffix Secrets Manager appends to the name, in any partition.
 */
export const HUGGING_FACE_TOKEN_SECRET_ARN_PATTERN =
    /^arn:aws(?:-[a-z]+)*:secretsmanager:[a-z0-9-]+:\d{12}:secret:[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}$/;

// Fixed REST API deployment stage name. This is intentionally NOT a per-deployment config
// option: the value is also baked into the VamsCLI endpoint constants and the web app's
// /api/* fronting, so it must stay constant across the stack and clients. The web
// distribution (CloudFront originPath / ALB redirect) maps the web URL's /api/* paths onto
// this stage; clients call every other route on the stage-inclusive invoke URL.
export const API_GATEWAY_STAGE_NAME = "api";

// The routes registered under the stage's own `/api/` prefix: the anonymous bootstrap routes. The
// CloudFront distribution forwards each of these exact paths with the stage as its origin path and
// every other `/api/*` path without one, so no other route may begin with `/api/`.
export const API_STAGE_PREFIXED_ROUTE_PATHS = ["/api/amplify-config", "/api/version"];

// On a CloudFront deployment, CloudFront adds this header to every request it forwards to the REST
// API, carrying the deployment's origin verification value (an AWS Secrets Manager secret). The
// regional web ACL's rate-based rules and the REST authorizer's client-address resolution read it.
// Lower-case, because AWS WAF matches a single header by its lower-case name. Mirrored in
// backend/backend/common/auth/originVerify.py and in the SENSITIVE_KEYS of
// backend/backend/customLogging/logger.py (test/security/apiOriginVerifyMirror.test.ts).
export const API_ORIGIN_VERIFY_HEADER_NAME = "x-vams-origin-verify";
// JSON keys of the origin verification secret: the value CloudFront sends, and the value it sent
// before the last rotation.
export const API_ORIGIN_VERIFY_CURRENT_KEY = "current";
export const API_ORIGIN_VERIFY_PREVIOUS_KEY = "previous";
// Days between automatic rotations of the origin verification secret. A value stays accepted as
// `previous` until the rotation after the one that replaced it, so each value is accepted for at
// most two intervals: 45 days keeps that lifetime at about 90 days.
export const API_ORIGIN_VERIFY_ROTATION_DAYS = 45;

// The REST API integration timeout applied when a deployment names none, in seconds. 29 seconds is
// the API Gateway default and the floor VAMS allows. Raising it above the default requires an
// account-level quota increase for the "Integration timeout" quota (L-E5AE38E3) in the deployment
// Region first — the increase applies to Regional and Private APIs (edge-optimized cannot be raised,
// and VAMS uses neither). Without the approved quota the deployment fails when API Gateway rejects
// the higher TimeoutInMillis.
//
// This constant is in the deployment section, not the checks section, because getConfig() ASSIGNS it
// into `apiGatewayRest.apiGatewayTimeoutTime`; it doubles as the validation floor below.
export const API_GATEWAY_DEFAULT_TIMEOUT_SECONDS = 29;

// Audit log search (`app.auditLogging.search.*`): defaults and ceilings of the limits the search Lambda
// enforces. The Lambda reads the same ceilings (backend/backend/handlers/audit/auditLogService.py and
// common/auditSearch/queryBuilder.py), so a value above a ceiling is refused here rather than being
// held silently there. getConfig() validates the block; an absent block or key takes its default.
export const AUDIT_SEARCH_DEFAULTS = {
    maxQueryWindowDays: 31,
    maxRows: 1000,
    maxConcurrentQueries: 5,
    maxConcurrentQueriesPerUser: 2,
    queryDeadlineSeconds: 300,
    longPollWaitSeconds: 20,
    maxContainsTermLength: 64,
    maxContainsTerms: 3,
    handleRetentionMinutes: 60,
};
export const AUDIT_SEARCH_CEILINGS = {
    maxQueryWindowDays: 366,
    maxRows: 10000,
    maxConcurrentQueries: 20,
    queryDeadlineSeconds: 900,
    // The long-poll wait is at most this and at most the API timeout minus AUDIT_SEARCH_POLL_HEADROOM_SECONDS.
    longPollWaitSeconds: 25,
    maxContainsTermLength: 128,
    maxContainsTerms: 5,
    handleRetentionMinutes: 1440,
};
export const AUDIT_SEARCH_MIN_HANDLE_RETENTION_MINUTES = 5;

// Run-time bucket registration (`app.assetBuckets.runtimeRegistration.maxBuckets`): the default and the
// ceiling of the most registrations. getConfig() assigns the default, and the bucket registration
// Lambda reads the value from its environment (lib/lambdaBuilder/bucketFunctions.ts).
export const RUNTIME_BUCKETS_DEFAULT_MAX = 25;
export const RUNTIME_BUCKETS_MAX_LIMIT = 250;
export const AUDIT_SEARCH_POLL_HEADROOM_SECONDS = 4;

// Upload sessions (`app.uploadSessions.*`, #1528): defaults and bounds of each key. getConfig() validates
// the block; an absent block or key takes its default, and the defaults reproduce today's behaviour
// (the lifecycle values at expiryDays 7 equal the values the asset buckets carry without the feature).
// The backend reads the limits from the upload session routes' environment and falls back to the same values.
export const UPLOAD_SESSIONS_DEFAULTS = {
    enabled: true,
    expiryDays: 7,
    maxOpenSessionsPerUser: 25,
    defaultPartSizeMiB: 32,
    maxFilesPerSession: 10000,
    // 10 TiB declared bytes per session and 50 TiB across one user's open sessions.
    maxSessionBytesGiB: 10240,
    maxOpenBytesPerUserGiB: 51200,
    urlExpirySeconds: 3600,
    clientRequestsPerSecond: 5,
    moveMaxConcurrency: 10,
};
/** Inclusive integer bounds of each numeric app.uploadSessions key. */
export const UPLOAD_SESSIONS_BOUNDS: Record<
    Exclude<keyof typeof UPLOAD_SESSIONS_DEFAULTS, "enabled">,
    { min: number; max: number; unit: string }
> = {
    expiryDays: { min: 1, max: 30, unit: "days" },
    maxOpenSessionsPerUser: { min: 1, max: 200, unit: "sessions" },
    defaultPartSizeMiB: { min: 5, max: 512, unit: "MiB" },
    maxFilesPerSession: { min: 1, max: 100000, unit: "files" },
    maxSessionBytesGiB: { min: 1, max: 1048576, unit: "GiB" },
    maxOpenBytesPerUserGiB: { min: 1, max: 5242880, unit: "GiB" },
    urlExpirySeconds: { min: 300, max: 86400, unit: "seconds" },
    clientRequestsPerSecond: { min: 1, max: 10, unit: "requests per second" },
    moveMaxConcurrency: { min: 2, max: 20, unit: "concurrent moves" },
};
/** Days a session record outlives its logical expiry before DynamoDB time to live may delete it. */
export const UPLOAD_SESSIONS_TTL_GRACE_DAYS = 7;

// GPUs each NVIDIA Cosmos 3 job reserves, and therefore the minimum its tier's instance types must
// carry. The container shards the checkpoint's parameters across the devices the job holds, so the
// reservation is what makes a multi-GPU instance's memory usable; a tier pointed at a smaller
// instance leaves the job RUNNABLE indefinitely, because AWS Batch has nowhere to place it and
// reports no error.
//
// COSMOS3_NANO_GPU_COUNT and COSMOS3_EDGE_GPU_COUNT are the reservations the cosmos3 construct passes
// to the job definitions of the Nano and Edge tiers (the reasoning registrations share their tier's).
// COSMOS3_SUPER_GPU_COUNT is referenced only by the getConfig() instance-type checks below.
export const COSMOS3_NANO_GPU_COUNT = 4;
export const COSMOS3_SUPER_GPU_COUNT = 8;
export const COSMOS3_EDGE_GPU_COUNT = 1;
// vCPUs and memory (MiB) one Cosmos3-Edge job asks for. They fit the smallest instance of the shipped
// Edge list, g6e.2xlarge (8 vCPUs, 64 GiB, about 63,500 MiB registered with Amazon ECS), and getConfig()
// refuses a configured Edge type too small to hold them.
export const COSMOS3_EDGE_JOB_VCPUS = 6;
export const COSMOS3_EDGE_JOB_MEMORY_MIB = 52000;

// The Cosmos 2.x model keys deprecated in v2.8.0 (upstream NVIDIA moved Cosmos-Predict2.5,
// Cosmos-Transfer2.5 and Cosmos-Reason2 to maintenance and points users to Cosmos 3), with the Cosmos 3
// key that replaces each. getConfig() warns for each enabled one, and the Cosmos nested stack adds a
// synth warning for it. They still deploy and run; removal is planned for v2.9.0.
export const COSMOS2_DEPRECATED_MODEL_KEYS: ReadonlyArray<{ key: string; replacement: string }> = [
    {
        key: "modelsPredict.text2world2B_v2",
        replacement: "useNvidiaCosmos3.modelsOmni.edge4B (or nano16B)",
    },
    {
        key: "modelsPredict.text2world14B_v2",
        replacement: "useNvidiaCosmos3.modelsOmni.nano16B (or super64B)",
    },
    {
        key: "modelsPredict.video2world2B_v2",
        replacement:
            "the Image-to-Video template of useNvidiaCosmos3.modelsOmni.edge4B or the Video-to-Video template of nano16B",
    },
    {
        key: "modelsPredict.video2world14B_v2",
        replacement:
            "the Video-to-Video template of useNvidiaCosmos3.modelsOmni.nano16B (or superImage2Video64B)",
    },
    {
        key: "modelsTransfer.transfer2B",
        replacement: "the Control-Signal Transfer template of useNvidiaCosmos3.modelsOmni.nano16B",
    },
    {
        key: "modelsReason.reason2B",
        replacement: "useNvidiaCosmos3.modelsOmni.edgeReason4B",
    },
    {
        key: "modelsReason.reason8B",
        replacement: "useNvidiaCosmos3.modelsOmni.nanoReason16B",
    },
];

// What one Isaac Lab Batch job reserves, and so what every instance type in its compute environment
// must offer. The isaacLabTraining construct passes these to the job definition, and
// validateIsaacLabInstanceTypes() checks each configured instance type against them: AWS Batch accepts
// a compute environment whose types cannot hold the job, then leaves the job RUNNABLE with no error.
export const ISAAC_LAB_JOB_VCPUS = 8;
export const ISAAC_LAB_JOB_MEMORY_MIB = 32768;
export const ISAAC_LAB_JOB_GPUS = 1;

// What one NVIDIA FoundationFlow pair job reserves. The foundationFlow construct passes these to the job
// definition, and validateFoundationFlowConfig() refuses a configured type too small to hold them:
// g5.xlarge and g6.xlarge have the 4 vCPUs but register about 15,860 MiB with Amazon ECS, and AWS Batch
// accepts such a compute environment and leaves the job RUNNABLE with no error.
export const FOUNDATIONFLOW_JOB_GPUS = 1;
export const FOUNDATIONFLOW_JOB_VCPUS = 4;
export const FOUNDATIONFLOW_JOB_MEMORY_MIB = 16384;

// The instance types the Isaac Lab compute environment uses when app.pipelines.useIsaacLabTraining
// names none (GovCloud and EU Sovereign: RESTRICTED_PARTITION_ISAAC_LAB_INSTANCE_TYPES). Every one carries one NVIDIA RT-core GPU with 24 GB or more of video memory (L4, A10G
// or L40S; Isaac Sim needs RT cores and 16 GB), at least ISAAC_LAB_JOB_VCPUS vCPUs, and more
// registered memory than ISAAC_LAB_JOB_MEMORY_MIB. g5.2xlarge and g6.2xlarge are left out: their
// 32 GiB of installed memory registers below the 32,768 MiB the job asks for. The list is wide on
// purpose, because AWS Batch can only find capacity among the types it is given.
export const DEFAULT_ISAAC_LAB_INSTANCE_TYPES: readonly string[] = [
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
];

// The Isaac Lab instance types when app.pipelines.useIsaacLabTraining names none in the AWS GovCloud
// (US) (aws-us-gov) and AWS European Sovereign Cloud (aws-eusc) partitions, the lists their templates
// ship: the G6 and Gr6 sizes of DEFAULT_ISAAC_LAB_INSTANCE_TYPES in GovCloud, and the G6 sizes alone in
// the EU Sovereign Cloud, whose only accelerated family is G6. Neither partition offers G5 or G6e.
export const RESTRICTED_PARTITION_ISAAC_LAB_INSTANCE_TYPES: Readonly<
    Record<string, readonly string[]>
> = {
    "aws-us-gov": ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge", "gr6.4xlarge", "gr6.8xlarge"],
    "aws-eusc": ["g6.4xlarge", "g6.8xlarge", "g6.16xlarge"],
};

// The Gaussian splat toolbox's GPU instance types. The pipeline has no instanceTypes key: its compute
// environment takes this list, without the types the deployment Region does not offer
// (splatToolboxInstanceTypes).
export const DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES: readonly string[] = [
    "g5.4xlarge",
    "g5.8xlarge",
    "g6.4xlarge",
    "g6.8xlarge",
];

// The Gaussian splat toolbox's GPU instance types in the AWS GovCloud (US) and AWS European Sovereign
// Cloud partitions: the G6 sizes of DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES, because neither partition offers G5.
export const RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES: readonly string[] = [
    "g6.4xlarge",
    "g6.8xlarge",
];

// The instance types, in the AWS GovCloud (US) and AWS European Sovereign Cloud partitions, of a Cosmos
// compute environment that no enabled model uses: the Cosmos Predict environment of a deployment that
// enables only Transfer or Reason models, and the Cosmos 3 Nano environment of one that enables only
// Super models. Elsewhere they take G6e and G5 types, which neither partition offers, so the environment
// would list no type its Region offers. g6.12xlarge has the 48 vCPUs the Predict warm-instance floor
// counts per instance.
export const RESTRICTED_PARTITION_UNUSED_COSMOS_INSTANCE_TYPES: readonly string[] = ["g6.12xlarge"];

// Amazon Bedrock embedding model the vector index is built from when config.json names none, and the
// vector width that model emits by default. Both reach infrastructure: the model id is handed to the
// embedding Lambdas, and the width is an immutable property of the DynamoDB vector index.
export const VECTOR_SEARCH_DEFAULT_EMBEDDING_MODEL_ID = "amazon.titan-embed-text-v2:0";
export const VECTOR_SEARCH_DEFAULT_EMBEDDING_DIMENSIONS = 1024;
// Event-source MaximumConcurrency of the system-workflow launcher, which paces a reindex.
export const VECTOR_SEARCH_DEFAULT_INDEXING_CONCURRENCY = 5;

// Lambda-renderer ceilings of the system GenAI metadata pipeline: a file above the size, or a point
// cloud above the point count, is analysed from its attributes alone unless useFargateRenderer is on.
export const SYSTEM_GENAI_DEFAULT_MAX_INPUT_FILE_SIZE_MB = 2048;
export const SYSTEM_GENAI_DEFAULT_MAX_POINT_CLOUD_POINTS = 20000000;

// Inference settings of the system GenAI metadata pipeline's analysis requests. The defaults are the
// values those requests have always carried; a null temperature leaves the parameter out of the
// request, for models that reject it. The bounds getConfig() holds maxTokens to are in the checks
// section (SYSTEM_GENAI_MIN_MAX_TOKENS, SYSTEM_GENAI_MAX_MAX_TOKENS).
export const SYSTEM_GENAI_DEFAULT_MAX_TOKENS = 2048;
export const SYSTEM_GENAI_DEFAULT_TEMPERATURE = 0.2;

/**
 * The geographic prefixes of Amazon Bedrock's system-defined cross-Region inference profiles, and the
 * partitions each is offered in, from the Geo and Global inference ids on the Amazon Bedrock model
 * cards. `us.` is also listed for the AWS GovCloud (US) source Regions of some models, so it is let
 * through there with a warning (`warnIn`). The IAM grant of a profile id is derived by removing the
 * prefix, so a prefix missing here would be granted as a model id that does not exist.
 */
export const BEDROCK_INFERENCE_PROFILE_PREFIXES: Readonly<
    Record<string, { partitions: readonly string[]; warnIn?: readonly string[] }>
> = {
    global: { partitions: ["aws"] },
    us: { partitions: ["aws"], warnIn: ["aws-us-gov"] },
    "us-gov": { partitions: ["aws-us-gov"] },
    eu: { partitions: ["aws"] },
    apac: { partitions: ["aws"] },
    au: { partitions: ["aws"] },
    jp: { partitions: ["aws"] },
    in: { partitions: ["aws"] },
    ca: { partitions: ["aws"] },
};

/** Matches the leading cross-Region inference-profile prefix of a model id, and only a leading one. */
export const BEDROCK_INFERENCE_PROFILE_PREFIX = new RegExp(
    `^(${Object.keys(BEDROCK_INFERENCE_PROFILE_PREFIXES).join("|")})\\.`
);

/**
 * Amazon Bedrock foundation models that refuse a request carrying a sampling temperature
 * (`ValidationException: ... \`temperature\` is deprecated for this model`), each seen refusing it in a
 * Converse call through its `global.` profile in us-east-1 on 2026-12-11. The same call without a
 * temperature succeeded for each; Claude Haiku 4.5, Opus 4.5, Opus 4.6 and Sonnet 4.6 accepted 0.2. Add
 * a model only after such a refusal is seen.
 */
export const BEDROCK_MODELS_WITHOUT_TEMPERATURE: readonly string[] = [
    "anthropic.claude-haiku-5-5",
    "anthropic.claude-opus-4-7",
    "anthropic.claude-opus-4-8",
    "anthropic.claude-opus-5",
    "anthropic.claude-opus-5-5",
    "anthropic.claude-sonnet-5",
    "anthropic.claude-sonnet-5-5",
];

// CloudWatch log-group name patterns the executionLogs Lambda (the execution logs view) may read
// registered sub-process logs from when app.pipelines.executionLogReadPrefixes is absent. Each entry is
// used verbatim as an IAM log-group resource name (a trailing `*` is a prefix match; none is an exact
// group). IAM matching is case-sensitive, so both state-machine casings the pipeline constructs use are
// listed. The shared workflow log group and the config-name pattern are granted by the builder
// regardless of this list.
export const DEFAULT_EXECUTION_LOG_READ_PREFIXES: readonly string[] = [
    "/aws/vendedlogs/VAMSStateMachine-*",
    "/aws/vendedlogs/VAMSstateMachine-*",
    "/aws/vendedlogs/Pipelines/*",
    "/aws/batch/job",
    "/aws/sagemaker/TrainingJobs",
];

// Input caps of the Video SOP/BOM Extraction pipeline that are tied to its compute sizing rather than
// being operator cost levers. The Fargate job's ephemeral volume has to hold every input video plus
// the audio and key frames extracted from them, so the byte caps are fixed alongside the volume size
// and getConfig() rejects a pair the volume cannot hold (assertVideoSopBomCapsFitVolume). The per-run
// count and duration caps are deployment configuration (app.pipelines.useGenAiVideoSopBom.limits).
// The key-frame ceiling bounds the MAX_KEY_FRAMES template tag. The pipeline's constructs read all
// four: the volume size into the job definition, the caps into its Lambda environments.
export const VIDEO_SOP_BOM_MAX_VIDEO_FILE_SIZE_MB = 4096;
export const VIDEO_SOP_BOM_MAX_TOTAL_INPUT_SIZE_MB = 16384;
export const VIDEO_SOP_BOM_EPHEMERAL_STORAGE_GIB = 100;
export const VIDEO_SOP_BOM_MAX_KEY_FRAMES_CEILING = 200;

// The Amazon Bedrock model the commercial partition uses when the GenAI CAD STEP agent pipeline names
// none. It is a commercial cross-Region inference profile, so the GovCloud template ships its own
// us-gov. profile and the EU Sovereign Cloud template ships the model id empty. Bedrock refuses a model whose lifecycle status is LEGACY to an account
// that has not called it for 30 days, so this names an ACTIVE model; the config templates and the
// ConfigBuilder presets carry the same id.
export const GENAI_DEFAULT_BEDROCK_MODEL_ID = "global.anthropic.claude-opus-5-5";

// The RapidPipeline EKS timeout chain. Three clocks bound a run, each enforced by a different service,
// and they must nest so that the parent workflow is still waiting when the run reports its outcome:
//
//   longest run useEks.jobTimeout allows  <=  state machine timeout  <  bundle taskTimeout
//
// `useEks.jobTimeout` is the Kubernetes job's activeDeadlineSeconds and sets the poll ceiling; the run
// around the job adds ConstructPipeline, RunJob, the poll's margin and CheckJob calls, and PipelineEnd
// (rapidPipelineEksWorstCaseRunSeconds). The bundle's taskTimeout, declared in
// backendPipelines/multi/rapidPipelineEKS/vamsSchema/pipeline.json, is how long the parent workflow's
// pipeline task waits for the callback. That task starts before the state machine does (vamsExecute
// and openPipeline run first, five minutes each at most), so the taskTimeout is 30 minutes longer than
// the state machine timeout. An execution-level States.Timeout bypasses every Catch, so PipelineEnd
// does not run and the parent is released by its own taskTimeout.
//
// The construct reads the state machine timeout, the ConstructPipeline timeout, the poll interval and
// the poll ceiling from here. RunJob's timeout (the consolidated handler's 15 minutes plus one minute)
// and PipelineEnd's are set in the construct, so the values below are the budget getConfig() counts
// for them, and infra/test/pipelines/eksTimeoutHeadroom.test.ts fails if the emitted states exceed it.
// The maximum and the CheckJob allowance are read only by getConfig(); the bundle taskTimeout is what
// the tests compare pipeline.json and the state machine timeout with.
export const RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS = 14400;
export const RAPID_PIPELINE_EKS_STATE_MACHINE_TIMEOUT_SECONDS = 21600;
export const RAPID_PIPELINE_EKS_BUNDLE_TASK_TIMEOUT_SECONDS = 23400;
export const RAPID_PIPELINE_EKS_CONSTRUCT_PIPELINE_TIMEOUT_SECONDS = 300;
export const RAPID_PIPELINE_EKS_RUN_JOB_TIMEOUT_SECONDS = 960;
export const RAPID_PIPELINE_EKS_PIPELINE_END_TIMEOUT_SECONDS = 300;
export const RAPID_PIPELINE_EKS_JOB_CHECK_INTERVAL_SECONDS = 10;

// The auxiliary-bucket prefix where the ModelOps constructPipeline copies a non-current input
// version for the handler (STAGED_INPUT_PREFIX in backendPipelines/multi/modelOps/lambda). Its
// pipelineEnd deletes the copy; the bucket's lifecycle rule for the prefix expires what a crashed
// run leaves.
export const MODELOPS_STAGED_INPUT_PREFIX = "pipelines/modelops.staged-inputs/";

// The longest lifetime AWS Signature Version 4 allows a presigned URL: 7 days, in seconds. Amazon S3
// answers AuthorizationQueryParametersError for a URL signed for longer, so a larger
// app.authProvider.presignedUrlTimeoutSeconds would deploy and then fail every download, and
// getConfig() warns about it at synthesis. The export staging expiry below is derived from it.
export const PRESIGNED_URL_MAX_TIMEOUT_SECONDS = 604800;
// The ID and access token lifetimes an Amazon Cognito app client accepts, in seconds (5 minutes to
// 1 day, in whole minutes). app.authProvider.useCognito.credTokenTimeoutSeconds sets both on the web
// app client; getConfig() warns about a value outside this range at synthesis.
export const COGNITO_TOKEN_MIN_VALIDITY_SECONDS = 300;
export const COGNITO_TOKEN_MAX_VALIDITY_SECONDS = 86400;
// The auxiliary-bucket prefix where the asset export service stages an over-size export payload
// before returning a presigned URL for it (EXPORT_STAGING_PREFIX in
// backend/backend/handlers/assets/assetExportService.py). The export function's S3 grant and the
// bucket's lifecycle rules for staged payloads are both scoped to it, so the values move together.
// The bucket's preview and viewer data is keyed under {databaseId}/, so the prefix carries a dot, a
// character no database ID can contain: the expiry on it never reaches a database's data.
export const ASSET_EXPORT_STAGING_PREFIX = "vams.assetExports/";
// The asset bucket prefix an upload stages its files under until it is completed
// (TEMPORARY_UPLOAD_PREFIX in backend/backend/common/s3PathPatterns.py). The asset bucket's lifecycle
// rule for staged objects that were never finalized is scoped to it, so the values move together.
export const UPLOAD_STAGING_PREFIX = "temp-uploads/";
// Days after which the auxiliary bucket expires a staged export payload. The payload is read through
// its presigned URL, possibly more than once, until that URL expires, so nothing deletes it on read.
// Derived from the longest lifetime any presigned URL can have rather than the configured
// presignedUrlTimeoutSeconds, so no setting of that value can make a payload expire while a URL
// signed for it still works: whole days rounded up, plus one day of margin. Amazon S3 adds the days to
// the object's creation time and rounds up to the next midnight UTC, so a payload lives at least that
// long.
export const ASSET_EXPORT_STAGING_EXPIRATION_DAYS =
    Math.ceil(PRESIGNED_URL_MAX_TIMEOUT_SECONDS / 86400) + 1;
// The poll outlives the pod deadline by this much, so it observes the terminated pod and reports the
// pod's own failure rather than a poll timeout.
export const RAPID_PIPELINE_EKS_POLL_MARGIN_SECONDS = 60;
// CheckJob's own run time per poll attempt, as an average over the run. A CHECK_JOB invocation builds
// a Kubernetes client and reads the job's status, plus a pod listing once the job has run two hours: a
// handful of in-Region API requests. Three seconds is the largest whole second at which the maximum
// job timeout fits the state machine timeout, and budgets 4341 s for the 1447 calls a run at the
// maximum makes. The CheckJob task timeout is not used as the bound: a call that reaches it ends the
// run through PipelineEnd, and 180 s for each of 1447 calls would budget more than 72 hours.
export const RAPID_PIPELINE_EKS_CHECK_JOB_ALLOWANCE_SECONDS = 3;

// The RapidPipeline (Amazon ECS) timeout chain. The same three clocks bound a run and must nest the
// same way, so that the parent workflow is still waiting when the run reports its outcome:
//
//   ConstructPipeline + Fargate task + PipelineEnd  <=  state machine timeout  <  bundle taskTimeout
//
// The Fargate task is a `.sync` ECS RunTask, which waits for the task to stop however long it runs,
// so the construct gives that state a task-level timeout. A task-level States.Timeout is a state error
// that the task's Catch routes to PipelineEnd, which reports the failure to the parent workflow; an
// execution-level States.Timeout bypasses every Catch, so PipelineEnd would not run. ConstructPipeline
// and PipelineEnd are bounded by their Lambda functions' timeouts, set in the pipeline's lambda
// builder, so the CONSTRUCT_PIPELINE and PIPELINE_END values below are the budget counted for them,
// and infra/test/pipelines/ecsTimeoutHeadroom.test.ts fails if the emitted functions exceed it. The
// 17040 s task bound leaves 360 s of the 18000 s state machine timeout after both Lambda steps. That
// covers the stop route below (54 s at worst) and the backoff of the two Lambda steps'
// service-exception retries (126 s each, 252 s together), with 54 s to spare. The bundle's
// taskTimeout, declared in backendPipelines/multi/rapidPipeline/vamsSchema/pipeline.json, is 30
// minutes longer than the state machine timeout, because the parent's task starts before the state
// machine does: vamsExecute invokes openPipeline and waits for it, openPipeline starts the
// execution, and vamsExecute's five-minute timeout bounds both.
//
// The stop route. A task-level States.Timeout fails the state, and Step Functions stops the Fargate
// task as it ends the state. Its documentation does not list that case, so the timeout's Catch also
// runs up to three AWS SDK calls before PipelineEnd to stop a task still running. The Fargate task is
// started with its group set to the execution name, and ecs:ListTasks cannot filter by group, so
// ecs:ListTasks lists the cluster's running tasks (one page of STOP_ROUTE_PAGE_SIZE, the most
// ListTasks returns and DescribeTasks accepts), ecs:DescribeTasks keeps the one whose group is the
// execution name, and a Map calls ecs:StopTask on it. Each call is bounded by the STOP_CALL timeout
// and retried STOP_CALL_RETRIES times on throttling and server errors (1 s, then 2 s), so one call
// takes at most (1 + 2) x 5 + 1 + 2 = 18 s. The Map's iterations run concurrently, and the group is
// unique to the execution, so the route takes at most three calls in sequence: 54 s. Any call's
// failure is caught and goes on to PipelineEnd, so the parent workflow is told of the timeout
// whether or not the stop succeeds.
//
// The construct reads the state machine timeout, the Fargate task timeout and the stop-call bounds
// from here; the bundle taskTimeout is what the tests compare pipeline.json and the state machine
// timeout with.
export const RAPID_PIPELINE_ECS_STATE_MACHINE_TIMEOUT_SECONDS = 18000;
export const RAPID_PIPELINE_ECS_FARGATE_TASK_TIMEOUT_SECONDS = 17040;
export const RAPID_PIPELINE_ECS_BUNDLE_TASK_TIMEOUT_SECONDS = 19800;
export const RAPID_PIPELINE_ECS_CONSTRUCT_PIPELINE_TIMEOUT_SECONDS = 300;
export const RAPID_PIPELINE_ECS_PIPELINE_END_TIMEOUT_SECONDS = 300;
export const RAPID_PIPELINE_ECS_STOP_CALL_TIMEOUT_SECONDS = 5;
export const RAPID_PIPELINE_ECS_STOP_CALL_RETRIES = 2;
export const RAPID_PIPELINE_ECS_STOP_ROUTE_PAGE_SIZE = 100;

const MIB = 1024 * 1024;

/**
 * Defaults of app.workflows.executionQueue (the workflow execution run cap and fair queue). An absent block is
 * disabled, so a config.json written before the block deploys exactly what it did; the shipped commercial
 * templates set enabled to true. The caps mirror backend common/workflows/executionQueue.py.
 */
export const EXECUTION_QUEUE_DEFAULTS = {
    enabled: false,
    maxInFlight: 100,
    systemMaxInFlight: 25,
    maxQueued: 5000,
    maxQueueWaitHours: 24,
    fairness: "perAsset",
} as const;
export const EXECUTION_QUEUE_FAIRNESS_MODES = ["perAsset", "perWorkflow", "none"] as const;
/**
 * Defaults of app.pipelines.useZipDownloads (Download as Zip). The backend reads the limits from the zip download
 * service's environment and falls back to the same values.
 */
export const ZIP_DOWNLOADS_DEFAULTS = {
    enabled: false,
    maxFilesPerRequest: 100000,
    // 5 TiB, the largest single Amazon S3 object.
    maxTotalBytesPerRequest: 5 * 1024 * 1024 * MIB,
    maxActiveRequestsPerUser: 5,
    computeVcpu: 16,
    computeMemoryGiB: 32,
    // Build the zipArchive container image with AWS CodeBuild instead of local Docker.
    useCodeBuild: false,
};

// The folder layouts of new assets under an asset bucket registration's baseAssetsPrefix (#1979). A
// registration the deployment creates gets its entry's assetLayout, or ASSET_LAYOUT_DEFAULT when the
// entry sets none; a registration row that exists keeps its stored layout, and a row without one (every
// registration from an earlier version) is "{assetId}". The populator custom resource and the backend
// (common/bucketRegistrations.py) use the same strings.
export const ASSET_LAYOUT_ASSET_ID = "{assetId}";
export const ASSET_LAYOUT_DATABASE_ASSET_ID = "{databaseId}/{assetId}";
export const ASSET_LAYOUTS: readonly string[] = [
    ASSET_LAYOUT_ASSET_ID,
    ASSET_LAYOUT_DATABASE_ASSET_ID,
];
export const ASSET_LAYOUT_DEFAULT = ASSET_LAYOUT_DATABASE_ASSET_ID;

// External OAuth: the token claims the authorizer compares with lambdaAuthorizorJWTAudience and
// additionalTokenAudiences when lambdaAuthorizorJWTAudienceClaims is not set. getConfig() assigns
// it and the authorizer environment reads it.
export const EXTERNAL_OAUTH_DEFAULT_JWT_AUDIENCE_CLAIMS = ["aud"];

/** The jobs of the 3D Basic Conversion Batch tier: 4 vCPU / 30 GiB, 8 / 60, 16 / 120 (Fargate-valid pairs). */
export const CONVERSION_3D_BASIC_BATCH_TIER_JOB_SIZES: ReadonlyArray<{
    vcpu: number;
    memoryGiB: number;
}> = [
    { vcpu: 4, memoryGiB: 30 },
    { vcpu: 8, memoryGiB: 60 },
    { vcpu: 16, memoryGiB: 120 },
];

/**
 * The instance types of the NVIDIA converter's GPU compute environment when the config names none. Each
 * is a single-GPU NVIDIA instance whose memory covers one rung of the job ladder
 * (CONVERSION_3D_BASIC_BATCH_TIER_JOB_SIZES): 32 GiB (2xlarge), 64 GiB (4xlarge), 128 GiB (8xlarge) and
 * 256 GiB (16xlarge, the fallback when an instance's usable memory falls just short of a rung). AWS
 * Batch picks the cheapest listed type that fits a job. The AWS GovCloud (US) and AWS European Sovereign
 * Cloud partitions take RESTRICTED_PARTITION_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES instead.
 */
export const DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES: readonly string[] = [
    "g5.2xlarge",
    "g5.4xlarge",
    "g5.8xlarge",
    "g5.16xlarge",
    "g6.2xlarge",
    "g6.4xlarge",
    "g6.8xlarge",
    "g6.16xlarge",
];

/**
 * The converter's instance types when the config names none in the AWS GovCloud (US) (`aws-us-gov`) and
 * AWS European Sovereign Cloud (`aws-eusc`) partitions, the same list their templates ship: g6 4xlarge and
 * larger. The Amazon EC2 instance types by Region page lists no G5 in either GovCloud Region or in the EU
 * Sovereign Cloud, and the 2xlarge sizes are not verified there.
 */
export const RESTRICTED_PARTITION_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES: readonly string[] = [
    "g6.4xlarge",
    "g6.8xlarge",
    "g6.16xlarge",
];

/**
 * Nominal memory in GiB of the accelerated instance types the native CAD converter can plausibly use. Used
 * only to check that a configured list can run the largest job rung (see
 * validateNvidiaCadConverterInstanceFitness). A g or p family type missing here is accepted with a warning.
 * Mirrored in documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts.
 */
export const NVIDIA_CAD_CONVERTER_MEMORY_GIB_BY_INSTANCE_TYPE: Record<string, number> = {
    "g4dn.xlarge": 16,
    "g4dn.2xlarge": 32,
    "g4dn.4xlarge": 64,
    "g4dn.8xlarge": 128,
    "g4dn.12xlarge": 192,
    "g4dn.16xlarge": 256,
    "g5.xlarge": 16,
    "g5.2xlarge": 32,
    "g5.4xlarge": 64,
    "g5.8xlarge": 128,
    "g5.12xlarge": 192,
    "g5.16xlarge": 256,
    "g5.24xlarge": 384,
    "g5.48xlarge": 768,
    "g6.xlarge": 16,
    "g6.2xlarge": 32,
    "g6.4xlarge": 64,
    "g6.8xlarge": 128,
    "g6.12xlarge": 192,
    "g6.16xlarge": 256,
    "g6.24xlarge": 384,
    "g6.48xlarge": 768,
    "g6e.xlarge": 32,
    "g6e.2xlarge": 64,
    "g6e.4xlarge": 128,
    "g6e.8xlarge": 256,
    "g6e.12xlarge": 384,
    "g6e.16xlarge": 512,
    "g6e.24xlarge": 768,
    "g6e.48xlarge": 1536,
};

/** ECS registers about this share of an instance's nominal memory; the job ladder is sized to it. */
export const NVIDIA_CAD_CONVERTER_REGISTERED_MEMORY_SHARE = 0.9375;

/** The shape of an EC2 instance type name (family, a dot and a size), checked at synth. */
export const NVIDIA_CAD_CONVERTER_INSTANCE_TYPE_PATTERN =
    /^[a-z][a-z0-9-]*\d[a-z0-9-]*\.[a-z0-9]+$/;

// ============================================================================================
// Constants used only to check configuration
//
// Nothing here reaches synthesized infrastructure. Each one exists so getConfig() can reject a bad
// configuration at synth, where the error names the offending field, rather than letting the
// deployment fail partway through and roll back.
// ============================================================================================

// VAMS' own ceiling on the REST API integration timeout, matching the practical upper bound for a
// synchronous request/response API. Compared against, never assigned.
export const API_GATEWAY_MAX_TIMEOUT_SECONDS = 300;

// The shapes Amazon Bedrock gives a guardrail id (the 12-character `guardrailId` of CreateGuardrail, not
// an ARN or a name) and a guardrail version (`DRAFT` or a published version number). The IAM grant
// composes the guardrail ARN from the id, so any other shape is a malformed resource.
export const SYSTEM_GENAI_GUARDRAIL_IDENTIFIER_PATTERN = /^[a-z0-9]{12}$/;
export const SYSTEM_GENAI_GUARDRAIL_VERSION_PATTERN = /^(DRAFT|[1-9][0-9]{0,7})$/;

// The strengths Amazon Bedrock Guardrails accepts for a content filter's input side, and the three
// sensitive-information treatments the created guardrail offers. Each is the closed set the CDK
// guardrail definition renders from, so a value outside it is rejected at synth.
export const SYSTEM_GENAI_GUARDRAIL_PROMPT_ATTACK_STRENGTHS = ["LOW", "MEDIUM", "HIGH"] as const;
export const SYSTEM_GENAI_GUARDRAIL_PII_FILTERS = ["off", "anonymize", "block"] as const;

/**
 * Region names accepted for an external bucket's bucketRegion: a partition prefix
 * (us, eu, ap, cn, eusc, ...), one or more area words (east, gov-west, iso-east,
 * de-east, ...) and a digit. Rejects Availability Zone names and other malformed values
 * without pinning the list of Regions, which grows.
 */
export const AWS_REGION_NAME_PATTERN = /^[a-z]{2,4}(-[a-z]+)+-\d{1,2}$/;

/**
 * An external asset bucket ARN that names one bucket: `arn:<partition>:s3:::<name>` with nothing after
 * the name. The name rules are the ones `s3.Bucket.fromBucketAttributes()` applies to an imported bucket
 * (legacy naming: 3 to 63 characters of letters, digits, `.`, `_` and `-`, a letter or digit at both
 * ends, no `..`, `.-` or `-.`, not shaped like an IPv4 address), so a name the import would refuse fails
 * here with the configuration message instead. Mirrored in the ConfigBuilder `validation.ts`.
 */
export const EXTERNAL_BUCKET_ARN_PATTERN =
    /^arn:[a-z-]+:s3:::(?!\d{1,3}(\.\d{1,3}){3}$)(?!.*(\.\.|\.-|-\.))[A-Za-z0-9][A-Za-z0-9._-]{1,61}[A-Za-z0-9]$/;

// Partitions in which VAMS creates a Regional API Gateway custom domain name for the REST API
// (`app.api.apiGatewayRest.customDomain`). Amazon API Gateway offers Regional custom domain names in
// the commercial and AWS GovCloud (US) partitions; any other partition is rejected until its support
// has been confirmed.
export const API_CUSTOM_DOMAIN_PARTITIONS = ["aws", "aws-us-gov"];

/**
 * Whether `presignedUrlNetworkRestrictions.allowedIpRanges` may be combined with S3 Transfer
 * Acceleration (#1610, decision D6). True only if a live test shows that the `aws:SourceIp` condition of
 * the presigned-URL deny statement sees the client's own address for requests that arrive through the
 * accelerate endpoint; otherwise every accelerated URL would be denied. The ConfigBuilder carries the
 * same constant in validation.ts: change both together (a test asserts they agree).
 */
export const ACCELERATE_ALLOWS_IP_RANGE_RESTRICTION = true;

// A REST API custom domain host: lowercase labels separated by dots, no scheme, port or path. API
// Gateway does not accept uppercase letters in a custom domain name.
export const API_CUSTOM_DOMAIN_HOST_PATTERN =
    /^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

// An ACM certificate ARN, with the partition and Region captured.
export const ACM_CERTIFICATE_ARN_PATTERN =
    /^arn:(aws[a-z-]*):acm:([a-z0-9-]+):\d{12}:certificate\/[a-f0-9-]+$/;

// An Amazon Route 53 hosted zone ID as the Route 53 API returns it, without the `/hostedzone/`
// prefix: `Z` followed by uppercase letters and digits, at most 32 characters in total.
export const ROUTE53_HOSTED_ZONE_ID_PATTERN = /^Z[A-Z0-9]{1,31}$/;

// Amazon Cognito's username limit. Used to reject an over-long app.adminUserId at synthesis rather
// than letting CreateUser fail mid-deploy and roll the core stack back.
export const COGNITO_USERNAME_MAX_LENGTH = 128;

// DynamoDB vector index bounds: the widest vector the service stores, and the range AWS Lambda accepts
// for an SQS event-source MaximumConcurrency. Compared against, never assigned.
export const VECTOR_SEARCH_MAX_EMBEDDING_DIMENSIONS = 4096;
export const VECTOR_SEARCH_MIN_INDEXING_CONCURRENCY = 2;
export const VECTOR_SEARCH_MAX_INDEXING_CONCURRENCY = 1000;
// The partitions vector search may be enabled in: DynamoDB vector search and the Amazon Bedrock embedding
// models are offered in both. Any other partition is refused in getConfig() until its support is verified.
export const VECTOR_SEARCH_PARTITIONS = ["aws", "aws-us-gov"];

// The range getConfig() accepts for the system GenAI metadata pipeline's maxTokens. Compared
// against, never assigned.
export const SYSTEM_GENAI_MIN_MAX_TOKENS = 256;
export const SYSTEM_GENAI_MAX_MAX_TOKENS = 8192;

/**
 * The embedding model families, read from the table the adapter itself reads at import
 * (`backend/backend/common/vectorsearch/embeddingModels.json`), so a model or width it cannot embed
 * is refused at synthesis rather than at the first embedding call. In table order.
 */
export const EMBEDDING_MODEL_FAMILIES: readonly EmbeddingModelFamily[] =
    embeddingModelTable.families;

/**
 * A foundation-model id (`provider.model[:version[:variant]]`), with or without a profile prefix: lower
 * case letters, digits, `.`, `-` and `_`. Anything else, an ARN included, is refused, because the id is
 * both the `modelId` of every request and the resource of the function's `bedrock:InvokeModel` grant.
 */
export const BEDROCK_MODEL_ID_PATTERN = /^[a-z0-9-]+\.[a-z0-9][a-z0-9._-]*(:[a-z0-9]+)*$/;
export const BEDROCK_MODEL_ID_MAX_LENGTH = 128;

// How validateSystemGenAiModelId's messages name a partition and its accounts.
const PARTITION_LABELS: Record<string, string> = {
    aws: "commercial partition",
    "aws-us-gov": "AWS GovCloud (US) partition",
    "aws-eusc": "AWS European Sovereign Cloud partition",
};
const PARTITION_ACCOUNT_LABELS: Record<string, string> = {
    aws: "commercial",
    "aws-us-gov": "GovCloud",
    "aws-eusc": "European Sovereign Cloud",
};

// External OAuth: the token claims the authorizer may compare with lambdaAuthorizorJWTAudience
// (lambdaAuthorizorJWTAudienceClaims); the default list is declared in the deployment section above.
// An Amazon Cognito user pool access token,
// for one, carries client_id and no aud. Mirrored by SUPPORTED_JWT_AUDIENCE_CLAIMS in
// backend/backend/common/auth/authorizerCore.py.
export const EXTERNAL_OAUTH_JWT_AUDIENCE_CLAIMS = ["aud", "client_id"];

// External OAuth: a token claim name for lambdaAuthorizorJWTUserIdClaim, not under the reserved
// `vams:` prefix (the authorizer ignores every such token claim). Mirrored by
// JWT_USER_ID_CLAIM_PATTERN in backend/backend/common/auth/authorizerCore.py.
export const EXTERNAL_OAUTH_USER_ID_CLAIM_PATTERN = /^(?!vams:)[A-Za-z0-9_:.-]+$/i;

// The taskTimeout the Video SOP/BOM Extraction pipeline's vamsSchema declares
// (backendPipelines/genAi/videoSopBom/vamsSchema/pipeline.json). The parent workflow waits this long
// for the pipeline's task-token callback.
export const VIDEO_SOP_BOM_BUNDLE_TASK_TIMEOUT_SECONDS = 30600;

// The 3D preview thumbnail compute tiers when app.pipelines.usePreview3dThumbnail sets none: each
// tier's AWS Fargate vCPU and memory, and the input size (GiB) at or above which a run takes the
// large tier.
export const PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS = {
    standard: { vcpu: 4, memoryGiB: 16 },
    large: { vcpu: 16, memoryGiB: 120 },
} as const;
export const PREVIEW_3D_THUMBNAIL_DEFAULT_LARGE_TIER_THRESHOLD_GIB = 2;

// The app.pipelines.useMediaPreviews block when the config sets none: every key off, so a deployment
// upgraded from a release without media previews keeps its behaviour.
export const PREVIEW_MEDIA_PREVIEWS_DEFAULTS = {
    enabled: false,
    autoRegisterAutoTriggerOnFileUpload: false,
    downscaleSelfPreviewableImages: false,
} as const;

// Launch limits a deployment sets for a shipped (system) workflow, in `launchRate` of the pipeline's config
// block (usePreview3dThumbnail, useMediaPreviews, useSystemGenAiMetadata). Each field is the most runs a
// file-upload trigger starts per minute, for one asset and for the whole workflow; 0 (or a missing key or
// block) is unlimited, which is the behaviour without the setting. A system workflow is read-only through
// the API, so this is the only way to limit one: the registration sends it to the import on every deploy.
// MAX_LAUNCH_RATE equals the backend's `launchThrottle.MAX_LAUNCH_RATE`.
export const MAX_LAUNCH_RATE = 6000;

/** `minGiB`..`maxGiB` in `stepGiB` increments, as MiB. */
const mibRange = (minGiB: number, maxGiB: number, stepGiB: number): number[] => {
    const values: number[] = [];
    for (let gib = minGiB; gib <= maxGiB; gib += stepGiB) values.push(gib * 1024);
    return values;
};

// The memory sizes (MiB) AWS Fargate accepts for each Linux task vCPU size.
export const FARGATE_MEMORY_MIB_BY_VCPU: ReadonlyMap<number, readonly number[]> = new Map([
    [0.25, [512, 1024, 2048]],
    [0.5, mibRange(1, 4, 1)],
    [1, mibRange(2, 8, 1)],
    [2, mibRange(4, 16, 1)],
    [4, mibRange(8, 30, 1)],
    [8, mibRange(16, 60, 4)],
    [16, mibRange(32, 120, 8)],
]);

// GPUs per accelerated Amazon EC2 instance type, for the families the NVIDIA pipelines are deployed
// on. The count is NOT derivable from the size: g6e.16xlarge carries one GPU while the nominally
// smaller g6e.12xlarge carries four, so the mapping is explicit. An instance type absent from this
// table is not rejected — it is reported as unverified, because a new accelerated family should not
// be blocked by a table that has not caught up with it.
export const GPU_COUNT_BY_INSTANCE_TYPE: Record<string, number> = {
    "g4dn.xlarge": 1,
    "g4dn.2xlarge": 1,
    "g4dn.4xlarge": 1,
    "g4dn.8xlarge": 1,
    "g4dn.16xlarge": 1,
    "g4dn.12xlarge": 4,
    "g4dn.metal": 8,
    "g5.xlarge": 1,
    "g5.2xlarge": 1,
    "g5.4xlarge": 1,
    "g5.8xlarge": 1,
    "g5.16xlarge": 1,
    "g5.12xlarge": 4,
    "g5.24xlarge": 4,
    "g5.48xlarge": 8,
    "g6.xlarge": 1,
    "g6.2xlarge": 1,
    "g6.4xlarge": 1,
    "g6.8xlarge": 1,
    "g6.16xlarge": 1,
    "g6.12xlarge": 4,
    "g6.24xlarge": 4,
    "g6.48xlarge": 8,
    "gr6.4xlarge": 1,
    "gr6.8xlarge": 1,
    "g6e.xlarge": 1,
    "g6e.2xlarge": 1,
    "g6e.4xlarge": 1,
    "g6e.8xlarge": 1,
    "g6e.16xlarge": 1,
    "g6e.12xlarge": 4,
    "g6e.24xlarge": 4,
    "g6e.48xlarge": 8,
    "p3.2xlarge": 1,
    "p3.8xlarge": 4,
    "p3.16xlarge": 8,
    "p3dn.24xlarge": 8,
    "p4d.24xlarge": 8,
    "p4de.24xlarge": 8,
    "p5.48xlarge": 8,
    "p5e.48xlarge": 8,
    "p5en.48xlarge": 8,
};

// vCPUs and installed memory (MiB) of the accelerated instance types whose GPU has RT cores and 16 GB
// or more of video memory: g5 (A10G, 24 GB), g6 and gr6 (L4, 24 GB) and g6e (L40S, 48 GB). The names
// that also appear in GPU_COUNT_BY_INSTANCE_TYPE carry their GPU count there. A type outside this
// table is not rejected on size alone; see validateIsaacLabInstanceTypes().
export const ISAAC_LAB_CAPABLE_INSTANCE_SPECS: Record<
    string,
    { vcpus: number; memoryMiB: number }
> = {
    "g5.xlarge": { vcpus: 4, memoryMiB: 16384 },
    "g5.2xlarge": { vcpus: 8, memoryMiB: 32768 },
    "g5.4xlarge": { vcpus: 16, memoryMiB: 65536 },
    "g5.8xlarge": { vcpus: 32, memoryMiB: 131072 },
    "g5.16xlarge": { vcpus: 64, memoryMiB: 262144 },
    "g5.12xlarge": { vcpus: 48, memoryMiB: 196608 },
    "g5.24xlarge": { vcpus: 96, memoryMiB: 393216 },
    "g5.48xlarge": { vcpus: 192, memoryMiB: 786432 },
    "g6.xlarge": { vcpus: 4, memoryMiB: 16384 },
    "g6.2xlarge": { vcpus: 8, memoryMiB: 32768 },
    "g6.4xlarge": { vcpus: 16, memoryMiB: 65536 },
    "g6.8xlarge": { vcpus: 32, memoryMiB: 131072 },
    "g6.16xlarge": { vcpus: 64, memoryMiB: 262144 },
    "g6.12xlarge": { vcpus: 48, memoryMiB: 196608 },
    "g6.24xlarge": { vcpus: 96, memoryMiB: 393216 },
    "g6.48xlarge": { vcpus: 192, memoryMiB: 786432 },
    "gr6.4xlarge": { vcpus: 16, memoryMiB: 131072 },
    "gr6.8xlarge": { vcpus: 32, memoryMiB: 262144 },
    "g6e.xlarge": { vcpus: 4, memoryMiB: 32768 },
    "g6e.2xlarge": { vcpus: 8, memoryMiB: 65536 },
    "g6e.4xlarge": { vcpus: 16, memoryMiB: 131072 },
    "g6e.8xlarge": { vcpus: 32, memoryMiB: 262144 },
    "g6e.16xlarge": { vcpus: 64, memoryMiB: 524288 },
    "g6e.12xlarge": { vcpus: 48, memoryMiB: 393216 },
    "g6e.24xlarge": { vcpus: 96, memoryMiB: 786432 },
    "g6e.48xlarge": { vcpus: 192, memoryMiB: 1572864 },
};

// Instance families Isaac Sim cannot use, with the reason. GPUs without RT cores cannot run its
// renderer (A100, H100, V100), and the T4 in g4dn reports about 15 GiB, under the 16 GB it needs.
const ISAAC_LAB_UNSUPPORTED_FAMILIES: Record<string, string> = {
    g4dn: "its NVIDIA T4 GPU reports about 15 GiB of video memory, under the 16 GB Isaac Sim needs",
    p3: "its NVIDIA V100 GPU has no RT cores, which Isaac Sim needs",
    p3dn: "its NVIDIA V100 GPU has no RT cores, which Isaac Sim needs",
    p4d: "its NVIDIA A100 GPU has no RT cores, which Isaac Sim needs",
    p4de: "its NVIDIA A100 GPU has no RT cores, which Isaac Sim needs",
    p5: "its NVIDIA H100 GPU has no RT cores, which Isaac Sim needs",
    p5e: "its NVIDIA H200 GPU has no RT cores, which Isaac Sim needs",
    p5en: "its NVIDIA H200 GPU has no RT cores, which Isaac Sim needs",
};

// The modelsFinetune key of GR00T N1.5, replaced by GR00T N1.7 (gr00tN1_7_3B) in v2.8.0. getConfig() refuses the key
// when its block and app.pipelines.useNvidiaGr00t are both enabled, and drops the block otherwise. Mirrored in
// documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts.
export const RETIRED_GR00T_MODEL_KEY = "gr00tN1_5_3B";
export const GR00T_N1_5_REMOVED_ERROR =
    "Configuration Error: app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B is enabled, and it is not a " +
    "supported configuration option: VAMS v2.8.0 replaced GR00T N1.5 fine-tuning with GR00T N1.7. Enable " +
    "app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B instead, and set gr00tN1_5_3B.enabled to false or remove " +
    "the block. GR00T N1.7 cannot load a GR00T N1.5 checkpoint, so fine-tune your datasets again on N1.7. See " +
    "pipelines/nvidia-gr00t-finetune.md#upgrading-from-gr00t-n15.";

// The GPU instance families a GR00T-N1.7-3B fine-tune cannot run on, with the reason. N1.7 needs one NVIDIA GPU of
// the Ampere generation or newer with 40 GB of memory or more: Isaac-GR00T's hardware recommendation for the default
// fine-tune (projector, diffusion model and VL layer norm tuned) is 40 GB or more, and the image's prebuilt
// flash-attn 2.8.3 wheel runs on Ampere (sm80) and newer GPUs only. getConfig() refuses an enabled gr00tN1_7_3B list
// that names one of these: AWS Batch could place a job there, and the job would fail after its instance start. A
// family outside the table (g6e, p4d, p4de, p5) is not refused. Mirrored in
// documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts.
export const GR00T_N1_7_UNSUITED_GPU_FAMILIES: Record<string, string> = {
    g3: "NVIDIA M60, 8 GB",
    g4ad: "AMD Radeon Pro V520, not an NVIDIA GPU",
    g4dn: "NVIDIA T4, 16 GB",
    g5: "NVIDIA A10G, 24 GB",
    g5g: "NVIDIA T4G, 16 GB",
    g6: "NVIDIA L4, 24 GB",
    g6f: "a fraction of an NVIDIA L4",
    gr6: "NVIDIA L4, 24 GB",
    gr6f: "a fraction of an NVIDIA L4",
    p2: "NVIDIA K80, 12 GB",
    p3: "NVIDIA V100, 16 GB",
    p3dn: "NVIDIA V100, 32 GB, older than Ampere",
};

// The instance families NVIDIA FoundationFlow cannot run on, with their GPU. Its model card supports
// the Ampere, Ada Lovelace and Hopper architectures only, and the image compiles its correlation
// kernel for those (compute capability 8.0 to 9.0), so a Turing or Volta GPU would leave the job
// without its kernel and without bf16. Mirrored in
// documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts.
export const FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES: Record<string, string> = {
    g4dn: "NVIDIA T4 (Turing)",
    p3: "NVIDIA V100 (Volta)",
    p3dn: "NVIDIA V100 (Volta)",
};

// FoundationFlow's shipped instance types, in preference order: one 24 GB L4, one 24 GB A10G, one
// 48 GB L40S. Each holds a pair job (FOUNDATIONFLOW_JOB_GPUS, FOUNDATIONFLOW_JOB_VCPUS and
// FOUNDATIONFLOW_JOB_MEMORY_MIB).
export const FOUNDATIONFLOW_DEFAULT_INSTANCE_TYPES: readonly string[] = [
    "g6.2xlarge",
    "g5.2xlarge",
    "g6e.xlarge",
];

// FoundationFlow's instance types when the config names none in the AWS GovCloud (US) and AWS European
// Sovereign Cloud partitions, the lists their templates ship: G6 only, the accelerated family both offer
// (neither offers G5 or G6e).
export const RESTRICTED_PARTITION_FOUNDATIONFLOW_INSTANCE_TYPES: Readonly<
    Record<string, readonly string[]>
> = {
    "aws-us-gov": ["g6.2xlarge", "g6.4xlarge"],
    "aws-eusc": ["g6.2xlarge", "g6.4xlarge"],
};

// The partitions in which checkGpuInstanceTypeOfferings() refuses a list that names no type the Region offers
// and keeps a partly offered list as given. In the commercial partition the first is used as given and the
// second loses its unoffered types, each with a warning.
const RESTRICTED_GPU_PARTITIONS: readonly string[] = ["aws-us-gov", "aws-eusc"];

// The GPU instance families (a type name's part before the dot) AWS offers in each Region, for
// checkGpuInstanceTypeOfferings() and offeredDefaultInstanceTypes(). Sources:
// - Commercial Regions: `aws ec2 describe-instance-type-offerings --location-type region --filters
//   Name=instance-type,Values=g*,p*` in each Region enabled in one account, read 2026-12-24. Opt-in Regions
//   that account has not enabled were not read and are not listed.
// - GovCloud: the same read in each Region, 2026-12-24 (neither Region offers G5, G6e, P5e or P4de).
// - European Sovereign Cloud: the Amazon EC2 instance types by Region page, which lists G6 as its only
//   accelerated family.
// A Region missing here is not checked, and VAMS's default lists keep every type there. Every Region that offers
// a family offered each size the shipped lists use. To update the table, follow "GPU instance types by Region"
// in documentation/docusaurus-site/docs/developer/cdk.md. Mirrored in
// documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts.
export const GPU_FAMILIES_OFFERED_BY_REGION: Readonly<Record<string, readonly string[]>> = {
    "ap-northeast-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5en",
        "p6-b300",
    ],
    "ap-northeast-2": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5en",
        "p6-b300",
    ],
    "ap-northeast-3": ["g4dn", "g6e"],
    "ap-south-1": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "ap-southeast-1": ["g4dn", "g5g", "p4de"],
    "ap-southeast-2": ["g4dn", "g5", "g6", "g6f", "g7", "g7e", "gr6", "gr6f", "p4d", "p5", "p5e"],
    "ca-central-1": ["g4dn", "g5", "g6", "g6f", "g7", "g7e", "gr6", "gr6f", "p4d", "p5", "p5en"],
    "eu-central-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p4de",
        "p5",
    ],
    "eu-north-1": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "eu-west-1": ["g4dn", "g5", "p3dn", "p4d"],
    "eu-west-2": [
        "g4dn",
        "g5",
        "g6",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p6-b300",
    ],
    "eu-west-3": ["g4dn", "g5", "g6", "gr6", "p5", "p6-b200"],
    "sa-east-1": ["g4dn", "g5", "g6", "g6f", "g7", "gr6", "gr6f", "p4d", "p5", "p5e", "p6-b300"],
    "us-east-1": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
        "p6-b300",
    ],
    "us-east-2": [
        "g4dn",
        "g5",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p4d",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
    ],
    "us-west-1": ["g4dn", "p5", "p5en"],
    "us-west-2": [
        "g4dn",
        "g5",
        "g5g",
        "g6",
        "g6e",
        "g6f",
        "g7",
        "g7e",
        "gr6",
        "gr6f",
        "p3dn",
        "p4d",
        "p4de",
        "p5",
        "p5e",
        "p5en",
        "p6-b200",
        "p6-b300",
        "p7-rubin",
    ],
    "us-gov-west-1": ["g4dn", "g6", "g7", "gr6", "p3dn", "p4d", "p5", "p5en", "p6-b200"],
    "us-gov-east-1": ["g4dn", "g6", "gr6", "p3dn", "p6-b200", "p6-b300"],
    "eusc-de-east-1": ["g6"],
};

// Every GPU instance type list under app.pipelines that becomes an AWS Batch compute environment, as the
// block whose `instanceTypes` it is, the switches under app.pipelines that must all be on for the environment
// to exist, a switch that moves the work off the GPU, and, for an NVIDIA model tier, the GPU families its
// shipped lists are drawn from (the ones it has been run on). Mirrored in
// documentation/docusaurus-site/src/components/ConfigBuilder/validation.ts.
export const GPU_INSTANCE_TYPE_LISTS: ReadonlyArray<{
    block: string;
    switches: readonly string[];
    offSwitch?: string;
    sizedFor?: readonly string[];
}> = [
    {
        block: "useConversion3dBasic.nvidiaCadConverter",
        switches: [
            "useConversion3dBasic.enabled",
            "useConversion3dBasic.nvidiaCadConverter.enabled",
        ],
        offSwitch: "useConversion3dBasic.nvidiaCadConverter.cpuOnlyWithLicense",
    },
    { block: "useIsaacLabTraining", switches: ["useIsaacLabTraining.enabled"] },
    { block: "useImageTo3d", switches: ["useImageTo3d.enabled"] },
    ...(
        [
            ["useNvidiaCosmos", "modelsPredict.text2world2B_v2", ["g6e", "g5"]],
            ["useNvidiaCosmos", "modelsPredict.video2world2B_v2", ["g6e", "g5"]],
            ["useNvidiaCosmos", "modelsPredict.text2world14B_v2", ["g6e", "p5"]],
            ["useNvidiaCosmos", "modelsPredict.video2world14B_v2", ["g6e", "p5"]],
            ["useNvidiaCosmos", "modelsTransfer.transfer2B", ["g6e", "p5"]],
            ["useNvidiaCosmos", "modelsReason.reason2B", ["g6e", "g5"]],
            ["useNvidiaCosmos", "modelsReason.reason8B", ["g6e"]],
            ["useNvidiaCosmos3", "modelsOmni.nano16B", ["g6e"]],
            ["useNvidiaCosmos3", "modelsOmni.super64B", ["p5", "p5e", "p4de"]],
            ["useNvidiaCosmos3", "modelsOmni.superText2Image64B", ["p5", "p5e"]],
            ["useNvidiaCosmos3", "modelsOmni.superImage2Video64B", ["p5", "p5e", "p4de"]],
            ["useNvidiaCosmos3", "modelsOmni.edge4B", ["g6e", "g5"]],
            ["useNvidiaCosmos3", "modelsOmni.edgeReason4B", ["g6e", "g5"]],
            ["useNvidiaCosmos3", "modelsOmni.nanoReason16B", ["g6e"]],
            ["useNvidiaGr00t", "modelsFinetune.gr00tN1_7_3B", ["g6e"]],
        ] as const
    ).map(([pipeline, tier, sizedFor]) => ({
        block: `${pipeline}.${tier}`,
        switches: [`${pipeline}.enabled`, `${pipeline}.${tier}.enabled`],
        sizedFor,
    })),
    // One model, so the block is the tier: its shipped lists are drawn from G6, G5 and G6e.
    {
        block: "useNvidiaFoundationFlow",
        switches: ["useNvidiaFoundationFlow.enabled"],
        sizedFor: ["g6", "g5", "g6e"],
    },
];

/** Strings a CDK context value or environment variable may use to mean true. */
const TRUTHY_STRINGS = ["true", "1", "yes", "on"];
/** Strings that mean false. Listed rather than inferred, so anything else can be reported. */
const FALSY_STRINGS = ["false", "0", "no", "off", ""];

// A role ARN pattern: the deployment partition, the entry's own account, and a role path or name made
// of the characters IAM permits, with at most one trailing `*`. A bare `role/*` (every role in the
// account) is rejected separately.
const BRIDGE_ROLE_NAME_CHARS = "[A-Za-z0-9+=,.@_\\-/]+";

// A log-group name under `/aws/`: a service segment, then at least one further segment, with at most
// one trailing `*`. Rejects `*`, `/`, `/aws/`, `/aws/*`, `/aws/<service>/*` and anything outside
// `/aws/`, so the grant can never widen to the whole vended-log namespace.
const EXECUTION_LOG_READ_PREFIX_PATTERN =
    /^\/aws\/[A-Za-z0-9\-._#]+\/[A-Za-z0-9\-._#][A-Za-z0-9\-._/#]*\*?$/;
// CloudWatch Logs caps a log-group name at 512 characters.
const EXECUTION_LOG_READ_PREFIX_MAX_LENGTH = 512;

/**
 * Most additional token audiences one provider may list. The list is meant for a handful
 * of named clients (a remote MCP server, an integration), and every entry widens the set of tokens
 * the API accepts, so it is bounded.
 */
export const MAX_ADDITIONAL_TOKEN_AUDIENCES = 10;
/** Longest additional token audience accepted (an external IdP audience may be a URI). */
export const ADDITIONAL_TOKEN_AUDIENCE_MAX_LENGTH = 512;
/** An Amazon Cognito app client id: 1-128 characters of [\w+] (the CreateUserPoolClient ClientId pattern). */
export const COGNITO_APP_CLIENT_ID_PATTERN = /^[\w+]{1,128}$/;

// An IAM managed policy ARN, with the partition captured: an account id (customer managed) or `aws`
// (AWS managed), an optional path, and the policy name.
export const IAM_MANAGED_POLICY_ARN_PATTERN =
    /^arn:(aws[a-z-]*):iam::(?:\d{12}|aws):policy\/(?:[\w+=,.@-]+\/)*[\w+=,.@-]{1,128}$/;

/** Bounds of each numeric app.pipelines.useZipDownloads key (inclusive integers). */
export const ZIP_DOWNLOADS_BOUNDS: Record<
    Exclude<keyof typeof ZIP_DOWNLOADS_DEFAULTS, "enabled" | "useCodeBuild">,
    { min: number; max: number; unit: string }
> = {
    maxFilesPerRequest: { min: 1, max: 1000000, unit: "files" },
    maxTotalBytesPerRequest: { min: 1, max: 5 * 1024 * 1024 * MIB, unit: "bytes" },
    maxActiveRequestsPerUser: { min: 1, max: 100, unit: "jobs" },
    computeVcpu: { min: 4, max: 16, unit: "vCPU" },
    computeMemoryGiB: { min: 8, max: 120, unit: "GiB" },
};

/** The zipArchive job's AWS Fargate vCPU sizes. Memory must be one Fargate accepts for the size
 * (`isFargateCpuMemory`): 4 vCPU 8-30 GiB, 8 vCPU 16-60 GiB in 4 GiB steps, 16 vCPU 32-120 GiB in
 * 8 GiB steps. */
export const ZIP_DOWNLOADS_COMPUTE_VCPUS: readonly number[] = [4, 8, 16];

/** FoundationFlow's default instance types in a partition. */
export function defaultFoundationFlowInstanceTypes(partition: string | undefined): string[] {
    return [
        ...(RESTRICTED_PARTITION_FOUNDATIONFLOW_INSTANCE_TYPES[partition ?? ""] ??
            FOUNDATIONFLOW_DEFAULT_INSTANCE_TYPES),
    ];
}

/**
 * Checks NVIDIA FoundationFlow's settings (`app.pipelines.useNvidiaFoundationFlow`) when it is enabled: the
 * licence acknowledgement, the instance types (non-empty, strings, one GPU or more, no Turing or Volta
 * family, room for the pair job's vCPUs and memory), maxVCpus and the upload trigger. Warns in the AWS
 * GovCloud (US) and AWS European Sovereign Cloud partitions, where the DINOv3 License's trade-control
 * terms need the operator's attention.
 */
export function validateFoundationFlowConfig(model: unknown, partition: string): void {
    const path = "useNvidiaFoundationFlow";
    const m = (model ?? {}) as Record<string, unknown>;
    if (m.acceptNvidiaNonCommercialLicense !== true) {
        throw new Error(
            `Configuration Error: ${path} is enabled, but ${path}.acceptNvidiaNonCommercialLicense is ` +
                "not true. FoundationFlow code and weights are licensed under the NVIDIA License for " +
                "non-commercial research or evaluation use only, and its checkpoint carries Meta's DINOv3 " +
                "weights under the DINOv3 License. Read both licences, then set " +
                `${path}.acceptNvidiaNonCommercialLicense to true to confirm that this deployment's use ` +
                `complies, or set ${path}.enabled to false.`
        );
    }
    const instanceTypes = m.instanceTypes;
    if (
        !Array.isArray(instanceTypes) ||
        instanceTypes.length === 0 ||
        instanceTypes.some((t) => typeof t !== "string" || t.trim() === "")
    ) {
        throw new Error(
            `Configuration Error: ${path}.instanceTypes must be a non-empty list of EC2 instance type ` +
                "names (for example g6.2xlarge). AWS Batch cannot run the FoundationFlow job without one."
        );
    }
    for (const instanceType of instanceTypes as string[]) {
        const gpu = FOUNDATIONFLOW_UNSUPPORTED_GPU_FAMILIES[instanceType.split(".")[0]];
        if (gpu !== undefined) {
            throw new Error(
                `Configuration Error: ${path}.instanceTypes includes ${instanceType}, whose ${gpu} GPU ` +
                    "FoundationFlow does not support: it runs on NVIDIA Ampere, Ada Lovelace and Hopper " +
                    "GPUs, and its correlation kernel is built for those only. Use a G5, G6, G6e or P4/P5 " +
                    "type (for example g6.2xlarge)."
            );
        }
    }
    validateInstanceTypeGpuCount(
        instanceTypes as string[],
        FOUNDATIONFLOW_JOB_GPUS,
        `${path}.instanceTypes`
    );
    // A type the size table (ISAAC_LAB_CAPABLE_INSTANCE_SPECS: g5, g6, gr6, g6e) does not list is not
    // checked here.
    for (const instanceType of instanceTypes as string[]) {
        const spec = ISAAC_LAB_CAPABLE_INSTANCE_SPECS[instanceType];
        if (spec === undefined) continue;
        const registeredMiB = estimatedRegisteredMemoryMiB(spec.memoryMiB);
        if (
            spec.vcpus < FOUNDATIONFLOW_JOB_VCPUS ||
            registeredMiB < FOUNDATIONFLOW_JOB_MEMORY_MIB
        ) {
            throw new Error(
                `Configuration Error: ${path}.instanceTypes includes ${instanceType} (${spec.vcpus} ` +
                    `vCPUs, about ${registeredMiB} MiB registered with Amazon ECS). A FoundationFlow pair ` +
                    `job asks for ${FOUNDATIONFLOW_JOB_VCPUS} vCPUs and ${FOUNDATIONFLOW_JOB_MEMORY_MIB} ` +
                    "MiB, so AWS Batch can never place it there. Use g6.2xlarge, g5.2xlarge, g6e.xlarge " +
                    "or a larger size."
            );
        }
    }
    if (typeof m.maxVCpus !== "number" || !Number.isInteger(m.maxVCpus) || m.maxVCpus < 1) {
        throw new Error(
            `Configuration Error: ${path}.maxVCpus must be a positive whole number (the default is 32).`
        );
    }
    if (
        m.autoTriggerOnFileExtensionsUpload !== undefined &&
        typeof m.autoTriggerOnFileExtensionsUpload !== "string"
    ) {
        throw new Error(
            `Configuration Error: ${path}.autoTriggerOnFileExtensionsUpload must be a string ` +
                '(empty for no upload trigger, for example ".zip").'
        );
    }
    if (partition === "aws-us-gov" || partition === "aws-eusc") {
        console.warn(
            `Configuration Warning: ${path} is enabled in the ${
                PARTITION_LABELS[partition] ?? partition
            }. The FoundationFlow checkpoint carries Meta's DINOv3 weights, whose DINOv3 License bars use ` +
                "that is subject to the International Traffic in Arms Regulations (ITAR) and military, " +
                "warfare, nuclear, espionage or weapons end uses. Confirm that this deployment's workload " +
                "is outside those terms before you run the pipeline."
        );
    }
}

/**
 * The shipped defaults of the Cosmos 3 Edge tier and the reasoning registrations, all disabled. Edge
 * runs on one GPU (L40S or A10G); the reasoning registrations use their tier's instance types.
 */
export function defaultCosmos3EdgeAndReasoningModels() {
    return {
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
    };
}

/** The message of the v2.8.0 deprecation warning for one enabled Cosmos 2.x model key. */
export function cosmos2DeprecationMessage(key: string, replacement: string): string {
    return (
        `app.pipelines.useNvidiaCosmos.${key} is deprecated in v2.8.0 and is planned for removal in ` +
        `v2.9.0: NVIDIA no longer actively develops the Cosmos 2.5 and Reason 2 models and points users ` +
        `to Cosmos 3. It still deploys and runs. Replace it with ${replacement}; the NVIDIA Cosmos ` +
        `migration page of the documentation lists what changes.`
    );
}

/**
 * The deprecated Cosmos 2.x model keys whose pipeline a configuration deploys, with their replacements.
 * Mirrors the Cosmos nested stack's family gate (#3171): each key deploys only with
 * `useNvidiaCosmos.enabled` and its own `enabled` flag, so with the family off no key warns, whatever
 * its model flag says and whether or not Cosmos 3 builds the nested stack.
 */
export function enabledDeprecatedCosmos2Keys(
    pipelines: { useNvidiaCosmos?: { enabled?: boolean } } | undefined
): Array<{ key: string; replacement: string }> {
    const cosmos: any = pipelines?.useNvidiaCosmos;
    if (!cosmos || cosmos.enabled !== true) {
        return [];
    }
    const at = (path: string): any =>
        path.split(".").reduce<any>((node, part) => node?.[part], cosmos);
    return COSMOS2_DEPRECATED_MODEL_KEYS.filter((entry) => at(`${entry.key}.enabled`) === true);
}

/** One embedding model family the backend's embedding adapter serves. */
export interface EmbeddingModelFamily {
    family: string;
    displayName: string;
    exampleModelId: string;
    modelIdPattern: string;
    dimensions: number[];
    maxInputChars: number;
}

// The guardrail settings' value types, from the closed sets in the checks section.
export type SystemGenAiGuardrailPromptAttackStrength =
    (typeof SYSTEM_GENAI_GUARDRAIL_PROMPT_ATTACK_STRENGTHS)[number];
export type SystemGenAiGuardrailPiiFilter = (typeof SYSTEM_GENAI_GUARDRAIL_PII_FILTERS)[number];

/** The family of an embedding model id: the first whose pattern matches, as the adapter decides it. */
export function embeddingModelFamily(modelId: string): EmbeddingModelFamily | undefined {
    return EMBEDDING_MODEL_FAMILIES.find((entry) => new RegExp(entry.modelIdPattern).test(modelId));
}

/**
 * Refuses a Bedrock model id of the system GenAI metadata pipeline that VAMS cannot call or grant: an
 * ARN, a value outside the id format, or a cross-Region inference-profile prefix not offered in the
 * deployment's partition. Warns instead where the prefix is listed for the partition by some model
 * cards only. `fieldPath` is the `pipelines....` path the messages name.
 */
export function validateSystemGenAiModelId(
    fieldPath: string,
    modelId: string,
    partition: string
): void {
    if (modelId.startsWith("arn:")) {
        throw new Error(
            `Configuration Error: ${fieldPath} is an ARN ("${modelId}"). Set the foundation-model id or ` +
                "the system-defined cross-Region inference-profile id instead (for example " +
                '"global.anthropic.claude-haiku-4-5-20251001-v1:0" or ' +
                '"amazon.titan-embed-text-v2:0"): each function is granted the model it names, so an ' +
                "application inference profile, provisioned throughput or imported model ARN is not " +
                "supported."
        );
    }
    if (modelId.length > BEDROCK_MODEL_ID_MAX_LENGTH || !BEDROCK_MODEL_ID_PATTERN.test(modelId)) {
        throw new Error(
            `Configuration Error: ${fieldPath} is ${JSON.stringify(
                modelId
            )}, which is not an Amazon ` +
                "Bedrock model id: expected provider.model with an optional :version, in lower case " +
                "letters, digits, '.', '-' and '_', optionally behind a cross-Region inference-profile " +
                `prefix (${Object.keys(BEDROCK_INFERENCE_PROFILE_PREFIXES)
                    .map((prefix) => `"${prefix}."`)
                    .join(", ")}), at most ${BEDROCK_MODEL_ID_MAX_LENGTH} characters.`
        );
    }
    validateBedrockProfilePrefix(fieldPath, modelId, partition);
}

/**
 * Refuses a Bedrock model id whose cross-Region inference-profile prefix (the
 * `BEDROCK_INFERENCE_PROFILE_PREFIXES` table) is not offered in the deployment's partition, and warns
 * where the prefix is listed for the partition by some model cards only (`warnIn`). A bare model id
 * passes. Every GenAI pipeline's model-id check calls it, so they refuse the same ids: in AWS GovCloud
 * (US) `us-gov.` is offered and `us.` warns; in the AWS European Sovereign Cloud no prefix is offered;
 * in the commercial partition every prefix but `us-gov.` is. `fieldPath` is the path the messages name.
 */
export function validateBedrockProfilePrefix(
    fieldPath: string,
    modelId: string,
    partition: string
): void {
    const prefix = BEDROCK_INFERENCE_PROFILE_PREFIX.exec(modelId)?.[1];
    if (prefix === undefined) return;
    const offered = BEDROCK_INFERENCE_PROFILE_PREFIXES[prefix];
    if (offered.warnIn?.includes(partition)) {
        console.warn(
            `Configuration Warning: ${fieldPath} is "${modelId}", whose "${prefix}." cross-Region ` +
                "inference-profile prefix is the commercial one; verify that this inference profile " +
                `exists in your ${
                    PARTITION_ACCOUNT_LABELS[partition] ?? partition
                } account before ` +
                "deploying" +
                (partition === "aws-us-gov"
                    ? ' (AWS GovCloud (US) names its own profiles with the "us-gov." prefix).'
                    : ".")
        );
        return;
    }
    if (!offered.partitions.includes(partition)) {
        throw new Error(
            `Configuration Error: ${fieldPath} is "${modelId}", whose "${prefix}." cross-Region ` +
                `inference-profile prefix exists only in the ${offered.partitions
                    .map((p) => PARTITION_LABELS[p] ?? p)
                    .join(" and ")}. This deployment targets ${partition}. Use a model id or ` +
                "inference profile offered there."
        );
    }
}

/**
 * Whether a model id or system-defined inference-profile id names a model in
 * BEDROCK_MODELS_WITHOUT_TEMPERATURE: its profile prefix removed, the id equals a listed model or adds
 * only `:version` parts to it.
 */
export function bedrockModelRejectsTemperature(modelId: unknown): boolean {
    if (typeof modelId !== "string") return false;
    const model = modelId.trim().replace(BEDROCK_INFERENCE_PROFILE_PREFIX, "");
    return BEDROCK_MODELS_WITHOUT_TEMPERATURE.some(
        (listed) => model === listed || model.startsWith(`${listed}:`)
    );
}

// The DynamoDB vector index is named from the embedding model and width that produced its vectors, so
// a model change is a differently named index rather than an edit of an immutable index property.
export function slugModelId(modelId: string): string {
    return modelId
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "");
}

export function deriveVectorIndexName(
    embeddingModelId: string,
    embeddingDimensions: number
): string {
    return `vec-${slugModelId(embeddingModelId)}-${embeddingDimensions}`;
}

/**
 * Whether a Region sits outside the Territory the Tencent Hunyuan 3D 2.0 Community License Agreement
 * grants any licence in. The agreement defines the Territory as "the worldwide territory, excluding the
 * territory of the European Union, United Kingdom and South Korea" and states that "any such use outside
 * the Territory is unlicensed and unauthorized", so `getConfig()` refuses to enable that model here.
 *
 * A Region is a PROXY for where the use happens rather than a decision of it: a deployment in a permitted
 * Region can still serve users inside the excluded territory, which nothing at synthesis time can see. So
 * this catches the unambiguous case and the licence still has to be read.
 *
 * European Regions are matched by prefix rather than enumerated, so a newly launched one is excluded by
 * default rather than silently permitted. Zurich (`eu-central-2`) carries the `eu-` prefix and is in
 * neither the European Union nor the United Kingdom, so it is named as the exception.
 */
export function isOutsideHunyuan3dLicenceTerritory(region: string | undefined): boolean {
    const name = region ?? "";
    const switzerland = ["eu-central-2"];
    const southKorea = ["ap-northeast-2"];
    if (switzerland.includes(name)) return false;
    return name.startsWith("eu-") || name.startsWith("eusc-") || southKorea.includes(name);
}

/** Status checks the RapidPipeline EKS poll makes before giving up on a job: its ceiling. */
export function rapidPipelineEksJobCheckAttempts(jobTimeoutSeconds: number): number {
    return Math.ceil(
        (jobTimeoutSeconds + RAPID_PIPELINE_EKS_POLL_MARGIN_SECONDS) /
            RAPID_PIPELINE_EKS_JOB_CHECK_INTERVAL_SECONDS
    );
}

/**
 * The longest a RapidPipeline EKS state machine run can take for `jobTimeoutSeconds`, without Lambda
 * retries: ConstructPipeline, RunJob, a poll that reaches its ceiling (one wait per attempt and one
 * more CheckJob call than waits, since the first check runs before the first wait), and PipelineEnd.
 */
export function rapidPipelineEksWorstCaseRunSeconds(jobTimeoutSeconds: number): number {
    const attempts = rapidPipelineEksJobCheckAttempts(jobTimeoutSeconds);
    return (
        RAPID_PIPELINE_EKS_CONSTRUCT_PIPELINE_TIMEOUT_SECONDS +
        RAPID_PIPELINE_EKS_RUN_JOB_TIMEOUT_SECONDS +
        attempts * RAPID_PIPELINE_EKS_JOB_CHECK_INTERVAL_SECONDS +
        (attempts + 1) * RAPID_PIPELINE_EKS_CHECK_JOB_ALLOWANCE_SECONDS +
        RAPID_PIPELINE_EKS_PIPELINE_END_TIMEOUT_SECONDS
    );
}

/**
 * Ephemeral storage, in GiB, that a total input size requires: the inputs, a 1.5x working factor for
 * the audio and frames extracted from them, and 2 GiB for the image and scratch space.
 */
export function videoSopBomWorkingSetGib(totalInputSizeMb: number): number {
    return Math.ceil((totalInputSizeMb * 1.5) / 1024) + 2;
}

/**
 * Refuses a byte-cap pair the Fargate job's ephemeral volume cannot hold. The caps are constants sized
 * together with the volume, so a failing pair is a code error; getConfig() calls this on every load,
 * so a constant edit cannot ship without the matching volume.
 */
export function assertVideoSopBomCapsFitVolume(
    fileMb: number,
    totalMb: number,
    volumeGib: number
): void {
    if (fileMb > totalMb) {
        throw new Error(
            `Configuration Error: VIDEO_SOP_BOM_MAX_VIDEO_FILE_SIZE_MB (${fileMb}) exceeds ` +
                `VIDEO_SOP_BOM_MAX_TOTAL_INPUT_SIZE_MB (${totalMb}) in infra/config/config.ts.`
        );
    }
    const requiredGib = videoSopBomWorkingSetGib(totalMb);
    if (requiredGib > volumeGib) {
        throw new Error(
            `Configuration Error: VIDEO_SOP_BOM_MAX_TOTAL_INPUT_SIZE_MB (${totalMb} MB) needs ` +
                `${requiredGib} GiB of ephemeral storage but VIDEO_SOP_BOM_EPHEMERAL_STORAGE_GIB is ` +
                `${volumeGib}. Raise the volume or lower the cap in infra/config/config.ts.`
        );
    }
}

/** A memory size in GiB as the MiB value a Fargate resource requirement carries. */
export function fargateMemoryMiB(memoryGiB: number): number {
    return Math.round(memoryGiB * 1024);
}

/** True when AWS Fargate runs a Linux task of `vcpu` vCPU with `memoryGiB` of memory. */
export function isFargateCpuMemory(vcpu: unknown, memoryGiB: unknown): boolean {
    if (typeof vcpu !== "number" || typeof memoryGiB !== "number") return false;
    const memoryMiB = memoryGiB * 1024;
    return (
        Number.isInteger(memoryMiB) &&
        (FARGATE_MEMORY_MIB_BY_VCPU.get(vcpu) ?? []).includes(memoryMiB)
    );
}

/**
 * Interprets one boolean-ish configuration value.
 *
 * `app.node.tryGetContext()` and `process.env` both yield STRINGS, and every non-empty string is
 * truthy in JavaScript — so `-c useWaf=false` and `AWS_USE_WAF=false` both read as true, and the
 * `<boolean>` cast that used to wrap these expressions is erased at compile time and checks nothing.
 * The operator's flag then enables the feature they set it to disable.
 *
 * An unrecognised non-empty string warns rather than being silently taken either way: it used to mean
 * true purely because it was a non-empty string, so reading it as false without saying so would be a
 * second silent reversal.
 */
function coerceConfigBool(value: unknown, name: string): boolean {
    if (typeof value === "boolean") return value;
    if (value === undefined || value === null) return false;
    if (typeof value === "string") {
        const normalized = value.trim().toLowerCase();
        if (TRUTHY_STRINGS.includes(normalized)) return true;
        if (FALSY_STRINGS.includes(normalized)) return false;
        console.warn(
            `Configuration Warning: ${name} was given the value "${value}", which is not a boolean. ` +
                `Reading it as false. Use ${TRUTHY_STRINGS.join("/")} or ${FALSY_STRINGS.filter(
                    (s) => s !== ""
                ).join("/")}.`
        );
        return false;
    }
    return Boolean(value);
}

/**
 * Resolves a boolean from its sources in precedence order: CDK context, then `config.json`, then the
 * environment variable.
 *
 * The FIRST source that resolves to true wins, which is the behaviour the `||` chains this replaces
 * had — a source holding false falls through to the next one rather than settling the question. That
 * ordering is preserved deliberately: changing it would alter how existing deployments resolve a flag
 * set in more than one place, which is a separate decision from reading a string correctly.
 */
function resolveConfigBool(name: string, ...sources: unknown[]): boolean {
    for (const source of sources) {
        if (coerceConfigBool(source, name)) return true;
    }
    return false;
}

/**
 * Requires an enabled GenAI pipeline's Amazon Bedrock model id to be set and to exist in the
 * deployment's partition.
 *
 * The id may carry a cross-Region inference-profile prefix, and the prefixes are partition-specific
 * (`BEDROCK_INFERENCE_PROFILE_PREFIXES`). The value is passed through to the pipeline unvalidated, and
 * the IAM grant is derived by stripping the prefix, so a profile id from another partition produces
 * both a model that does not exist and a grant that does not match it; `validateBedrockProfilePrefix`
 * refuses it. `flagPath` is the `pipelines.<flag>` path the message names.
 */
export function validateBedrockModelId(flagPath: string, modelId: string, partition: string): void {
    if (modelId.trim() === "") {
        throw new Error(
            `Configuration Error: ${flagPath} is enabled but bedrockModelId is empty. Set a model id ` +
                "available in this partition and Region (the restricted-partition templates ship it " +
                "empty because the commercial cross-Region inference profiles do not exist there)."
        );
    }
    validateBedrockProfilePrefix(`${flagPath}.bedrockModelId`, modelId.trim(), partition);
}

/**
 * Rejects instance types that are known to carry fewer GPUs than a job reserves.
 *
 * Throws for a type present in `GPU_COUNT_BY_INSTANCE_TYPE` with too few GPUs — the case worth
 * failing at synth, since AWS Batch would otherwise accept the configuration and leave every job
 * RUNNABLE with no error. Warns, rather than throwing, for a type the table does not know, so a
 * newly released accelerated family can still be used.
 */
function validateInstanceTypeGpuCount(
    instanceTypes: string[] | undefined,
    requiredGpus: number,
    configPath: string
) {
    for (const instanceType of instanceTypes || []) {
        const gpus = GPU_COUNT_BY_INSTANCE_TYPE[instanceType];
        if (gpus === undefined) {
            console.warn(
                `Configuration Warning: ${configPath} includes ${instanceType}, whose GPU count ` +
                    `VAMS cannot verify. This tier's jobs reserve ${requiredGpus} GPUs and AWS Batch ` +
                    `cannot place them on a smaller instance; confirm the type carries at least ` +
                    `${requiredGpus}.`
            );
            continue;
        }
        if (gpus < requiredGpus) {
            throw new Error(
                `Configuration Error: ${configPath} includes ${instanceType}, which has ${gpus} ` +
                    `GPU(s). This tier's jobs reserve ${requiredGpus} GPUs, so AWS Batch can never ` +
                    `place them on it and they stay RUNNABLE without reporting an error. Use an ` +
                    `instance type with at least ${requiredGpus} GPUs (for example g6e.12xlarge).`
            );
        }
    }
}

/**
 * Rejects Cosmos3-Edge instance types too small for the Edge job's vCPU and memory request. A type the
 * size table (ISAAC_LAB_CAPABLE_INSTANCE_SPECS: g5, g6, gr6, g6e) does not list is not checked here.
 */
function validateCosmos3EdgeInstanceTypeSize(
    instanceTypes: string[] | undefined,
    configPath: string
) {
    for (const instanceType of instanceTypes || []) {
        const spec = ISAAC_LAB_CAPABLE_INSTANCE_SPECS[instanceType];
        if (spec === undefined) continue;
        const registeredMiB = estimatedRegisteredMemoryMiB(spec.memoryMiB);
        if (spec.vcpus < COSMOS3_EDGE_JOB_VCPUS || registeredMiB < COSMOS3_EDGE_JOB_MEMORY_MIB) {
            throw new Error(
                `Configuration Error: ${configPath} includes ${instanceType} (${spec.vcpus} vCPUs, about ` +
                    `${registeredMiB} MiB registered with Amazon ECS). A Cosmos3-Edge job asks for ` +
                    `${COSMOS3_EDGE_JOB_VCPUS} vCPUs and ${COSMOS3_EDGE_JOB_MEMORY_MIB} MiB, so AWS Batch can ` +
                    `never place it there. Use g6e.2xlarge, g5.4xlarge or a larger size.`
            );
        }
    }
}

/**
 * Memory (MiB) the Amazon ECS agent registers for an instance with the given installed memory, as a
 * conservative estimate. The agent registers what the operating system reports, which is less than
 * the installed amount (AWS documents 7,985 MiB for an 8 GiB m4.large, 97.5%), and the Batch AMI holds
 * back a further 32 MiB. 97% less 32 MiB stays under both, so a type that clears the job's memory by
 * this estimate clears it in practice. A 32 GiB type registers about 31.5 GiB and never fits a job
 * that asks for 32,768 MiB.
 */
export function estimatedRegisteredMemoryMiB(installedMiB: number): number {
    return Math.floor(installedMiB * 0.97) - 32;
}

/**
 * Checks the instance types of the Isaac Lab compute environment against the job they must run.
 *
 * Throws for a type that the Isaac Lab job can never run on, because AWS Batch accepts the compute
 * environment and then leaves the job RUNNABLE without an error:
 *  - an empty list, or an entry that is not a string;
 *  - a family with no RT-core GPU or too little video memory (g4dn, P-series);
 *  - a type with a GPU count other than the job's one (a larger one idles the rest and bills for it);
 *  - a type with fewer vCPUs than the job asks for, or too little registered memory.
 * Warns, rather than throwing, for a type this table does not know, so a newly released family can be
 * tried, and says that the deployer must confirm it.
 */
export function validateIsaacLabInstanceTypes(instanceTypes: unknown, configPath: string) {
    if (
        !Array.isArray(instanceTypes) ||
        instanceTypes.length === 0 ||
        instanceTypes.some((t) => typeof t !== "string" || t.trim() === "")
    ) {
        throw new Error(
            `Configuration Error: ${configPath} must be a non-empty list of EC2 instance type names ` +
                `(for example g6e.2xlarge). AWS Batch cannot run the Isaac Lab job without one.`
        );
    }
    for (const instanceType of instanceTypes as string[]) {
        const family = instanceType.split(".")[0];
        const unsupportedReason = ISAAC_LAB_UNSUPPORTED_FAMILIES[family];
        if (unsupportedReason) {
            throw new Error(
                `Configuration Error: ${configPath} includes ${instanceType}, which Isaac Lab cannot ` +
                    `use: ${unsupportedReason}. Use a G5, G6, GR6 or G6e instance type with one GPU ` +
                    `(for example g6e.2xlarge).`
            );
        }
        const spec = ISAAC_LAB_CAPABLE_INSTANCE_SPECS[instanceType];
        if (spec === undefined) {
            console.warn(
                `Configuration Warning: ${configPath} includes ${instanceType}, whose size and GPU VAMS ` +
                    `cannot verify. The Isaac Lab job needs ${ISAAC_LAB_JOB_VCPUS} vCPUs, ` +
                    `${ISAAC_LAB_JOB_MEMORY_MIB} MiB of registered memory, ${ISAAC_LAB_JOB_GPUS} GPU and an ` +
                    `NVIDIA GPU with RT cores and 16 GB of video memory. Confirm the type offers them, ` +
                    `because AWS Batch leaves the job RUNNABLE on a type that does not.`
            );
            continue;
        }
        const gpus = GPU_COUNT_BY_INSTANCE_TYPE[instanceType];
        if (gpus !== ISAAC_LAB_JOB_GPUS) {
            throw new Error(
                `Configuration Error: ${configPath} includes ${instanceType}, which has ${gpus} GPUs. ` +
                    `The Isaac Lab job uses ${ISAAC_LAB_JOB_GPUS}, so a type with more leaves the others ` +
                    `idle and billed. Use a single-GPU type (for example g6e.4xlarge).`
            );
        }
        if (spec.vcpus < ISAAC_LAB_JOB_VCPUS) {
            throw new Error(
                `Configuration Error: ${configPath} includes ${instanceType}, which has ${spec.vcpus} ` +
                    `vCPUs. The Isaac Lab job needs ${ISAAC_LAB_JOB_VCPUS}, so AWS Batch can never place it ` +
                    `there. Use a type with at least ${ISAAC_LAB_JOB_VCPUS} vCPUs.`
            );
        }
        const registeredMiB = estimatedRegisteredMemoryMiB(spec.memoryMiB);
        if (registeredMiB < ISAAC_LAB_JOB_MEMORY_MIB) {
            throw new Error(
                `Configuration Error: ${configPath} includes ${instanceType}, which has ${spec.memoryMiB} ` +
                    `MiB of installed memory and registers about ${registeredMiB} MiB with Amazon ECS. The ` +
                    `Isaac Lab job asks for ${ISAAC_LAB_JOB_MEMORY_MIB} MiB, so AWS Batch can never place ` +
                    `it there. Use a type with more memory (for example g6e.2xlarge or g6.4xlarge).`
            );
        }
    }
}

/**
 * The instance types that EVERY enabled model in a shared compute environment permits.
 *
 * Several Cosmos 3 model variants share one AWS Batch compute environment and one job queue. Batch has
 * no notion of which variant a job belongs to, so it may place any job in that queue on any instance
 * type in the environment's pool. The pool must therefore be the INTERSECTION of the enabled variants'
 * lists:
 *
 * -   The **union** would let a job run on hardware its own model excludes. The shipped defaults differ
 *     exactly that way — `superText2Image64B` omits `p4de.24xlarge` (the A100 family) while `super64B`
 *     allows it, and the configuration reference states different GPU requirements for the two.
 * -   **First-wins** silently discards the other variants' values, which `getConfig()` has already
 *     validated per variant — enforcing a setting and then dropping it.
 *
 * Order follows the first list, which is the preference order Batch reads for `BEST_FIT_PROGRESSIVE`.
 *
 * Exported so the construct and the validation share one implementation: if they computed the pool
 * separately, a validation that accepted a configuration the construct then rendered differently would
 * be worse than no validation.
 */
export function intersectInstanceTypes(lists: (string[] | undefined)[]): string[] {
    const present = lists.filter(
        (list): list is string[] => Array.isArray(list) && list.length > 0
    );
    if (present.length === 0) {
        return [];
    }
    return present.reduce((common, list) => common.filter((type) => list.includes(type)));
}

/**
 * Reject a WAF policy file that would produce a Web ACL protecting nothing.
 *
 * Every failure this catches is otherwise SILENT: `wafv2-basic-construct.ts` renders whatever the file
 * contains, and a rule with a missing `vendorName` or a duplicate `priority` is rejected by AWS WAF at
 * deploy time (rolling the stack back) while a policy with no rules at all, or with every group set to
 * `block: false`, deploys cleanly and counts instead of blocking. The deployment still reports WAF as
 * enabled either way, so the only visible symptom is a change in Amazon CloudWatch WAF metrics.
 *
 * Structure is an error; a policy that is structurally valid but non-blocking is a warning, because
 * count-only is a legitimate way to evaluate a new rule group before enforcing it.
 */
function validateWafPolicy(policy: any) {
    const where = "config/policy/wafPolicyConfig.json";
    if (!policy || typeof policy !== "object" || Array.isArray(policy)) {
        throw new Error(`Configuration Error: ${where} must contain a JSON object.`);
    }

    const groups = policy.managedRuleGroups ?? [];
    const rateRules = policy.rateBasedRules ?? [];
    if (!Array.isArray(groups) || !Array.isArray(rateRules)) {
        throw new Error(
            `Configuration Error: ${where} managedRuleGroups and rateBasedRules must be arrays ` +
                `when present.`
        );
    }
    if (groups.length === 0 && rateRules.length === 0) {
        throw new Error(
            `Configuration Error: ${where} declares no rules. An empty policy produces a Web ACL ` +
                `that inspects nothing while the deployment still reports WAF as enabled. Remove the ` +
                `file to fall back to the default rules, or set app.useWaf to false.`
        );
    }

    // A duplicate or missing priority is rejected by AWS WAF mid-deploy, which rolls back the whole
    // core stack; naming the offending rule here costs a synth instead.
    const priorities = new Map<number, string>();
    const claimPriority = (priority: any, label: string) => {
        if (typeof priority !== "number" || !Number.isInteger(priority) || priority < 0) {
            throw new Error(
                `Configuration Error: ${where} rule '${label}' needs an integer priority of 0 or more.`
            );
        }
        const held = priorities.get(priority);
        if (held !== undefined) {
            throw new Error(
                `Configuration Error: ${where} rules '${held}' and '${label}' both use priority ` +
                    `${priority}. AWS WAF requires priorities to be unique within a Web ACL and ` +
                    `rejects the ACL at deploy time.`
            );
        }
        priorities.set(priority, label);
    };

    groups.forEach((group: any, index: number) => {
        const label = String(group?.name ?? `managedRuleGroups[${index}]`);
        for (const field of ["name", "vendorName", "managedRuleGroupName"]) {
            if (typeof group?.[field] !== "string" || group[field].trim() === "") {
                throw new Error(
                    `Configuration Error: ${where} managed rule group '${label}' is missing ` +
                        `'${field}'.`
                );
            }
        }
        claimPriority(group.priority, label);
        for (const override of group.ruleActionOverrides ?? []) {
            if (typeof override?.name !== "string" || override.name.trim() === "") {
                throw new Error(
                    `Configuration Error: ${where} managed rule group '${label}' has a ` +
                        `ruleActionOverrides entry with no 'name'.`
                );
            }
            if (!["count", "block", "allow"].includes(String(override?.action))) {
                throw new Error(
                    `Configuration Error: ${where} managed rule group '${label}' override ` +
                        `'${override.name}' has action '${override?.action}'; expected count, ` +
                        `block, or allow.`
                );
            }
        }
    });

    rateRules.forEach((rule: any, index: number) => {
        const label = String(rule?.name ?? `rateBasedRules[${index}]`);
        if (typeof rule?.name !== "string" || rule.name.trim() === "") {
            throw new Error(
                `Configuration Error: ${where} rate-based rule at index ${index} is missing 'name'.`
            );
        }
        claimPriority(rule.priority, label);
        if (typeof rule?.limit !== "number" || !Number.isInteger(rule.limit) || rule.limit <= 0) {
            throw new Error(
                `Configuration Error: ${where} rate-based rule '${label}' needs a positive integer ` +
                    `'limit' (requests per five-minute window).`
            );
        }
    });

    // Structurally fine but enforcing nothing. Not an error: counting a group before enforcing it is a
    // deliberate way to measure its false-positive rate on real traffic first.
    const blocking = groups.filter((group: any) => group.block !== false);
    if (groups.length > 0 && blocking.length === 0) {
        console.warn(
            `Configuration Warning: every managed rule group in ${where} sets block: false, so the ` +
                `Web ACL counts matches instead of blocking them. This is correct for evaluating a ` +
                `rule group and wrong for protecting a deployment.`
        );
    }
}

/**
 * Requires `environments.aws.PermissionBoundaryArn` in infra/cdk.json, when set, to be an IAM managed
 * policy ARN in the deployment's partition. The boundary is set on every IAM role VAMS creates, so a
 * malformed or other-partition ARN would otherwise fail every role at deploy time. An empty or absent
 * value means no boundary. An empty `partition` (unrecognized Region) skips the partition comparison.
 */
export function validatePermissionBoundaryArn(value: unknown, partition: string): void {
    if (value === undefined || value === null || value === "") {
        return;
    }
    const where = "environments.aws.PermissionBoundaryArn in infra/cdk.json";
    const match = typeof value === "string" ? IAM_MANAGED_POLICY_ARN_PATTERN.exec(value) : null;
    if (!match) {
        throw new Error(
            `Configuration Error: ${where} must be empty or an IAM managed policy ARN, for example ` +
                `arn:${partition || "aws"}:iam::123456789012:policy/MyBoundary. Got: ${String(
                    value
                )}`
        );
    }
    if (partition !== "" && match[1] !== partition) {
        throw new Error(
            `Configuration Error: ${where} is in the '${match[1]}' partition, but this deployment ` +
                `targets the '${partition}' partition. Use the ARN of a managed policy in the ` +
                `deployment's partition (arn:${partition}:iam::...). Got: ${value}`
        );
    }
}

/**
 * The Download as Zip block moved from app.zipDownloads to app.pipelines.useZipDownloads before its
 * first release. A config that still carries the old key would otherwise deploy with the feature off
 * (an absent block is all defaults), so it stops here instead. Exported for the config tests.
 */
export function rejectRenamedZipDownloadsKey(config: ConfigPublic): void {
    if ((config.app as unknown as Record<string, unknown>).zipDownloads !== undefined) {
        throw new Error(
            "Configuration Error: app.zipDownloads was renamed to app.pipelines.useZipDownloads. Move " +
                "the block, with the same keys, under app.pipelines."
        );
    }
}

/** Fill each unset app.pipelines.useZipDownloads key with its default (an absent block is all defaults). */
export function applyZipDownloadsDefaults(config: ConfigPublic): void {
    const block = (config.app.pipelines.useZipDownloads ?? {}) as Partial<
        ConfigPublic["app"]["pipelines"]["useZipDownloads"]
    >;
    const filled = { ...ZIP_DOWNLOADS_DEFAULTS };
    for (const key of Object.keys(ZIP_DOWNLOADS_DEFAULTS) as Array<
        keyof typeof ZIP_DOWNLOADS_DEFAULTS
    >) {
        if (block[key] !== undefined && block[key] !== null) {
            (filled as Record<string, unknown>)[key] = block[key];
        }
    }
    config.app.pipelines.useZipDownloads = filled;
}

export type ExecutionQueueConfig = {
    enabled: boolean;
    maxInFlight: number;
    systemMaxInFlight: number;
    maxQueued: number;
    maxQueueWaitHours: number;
    fairness: (typeof EXECUTION_QUEUE_FAIRNESS_MODES)[number];
};

/**
 * Fill each unset app.workflows.executionQueue key with its default and refuse a bad value: `enabled` is a JSON
 * boolean, the two caps are whole numbers of 0 or more (0 is unlimited), maxQueued and maxQueueWaitHours are whole
 * numbers of 1 or more, fairness is one of EXECUTION_QUEUE_FAIRNESS_MODES, and no other key is accepted.
 */
export function resolveExecutionQueueConfig(config: { app: any }): void {
    const block = (config.app.workflows?.executionQueue ?? {}) as Record<string, unknown>;
    for (const key of Object.keys(block)) {
        if (!(key in EXECUTION_QUEUE_DEFAULTS)) {
            throw new Error(
                `Configuration Error: app.workflows.executionQueue.${key} is not a setting. Use ` +
                    `${Object.keys(EXECUTION_QUEUE_DEFAULTS).join(", ")}.`
            );
        }
    }
    const filled: Record<string, unknown> = { ...EXECUTION_QUEUE_DEFAULTS };
    for (const key of Object.keys(EXECUTION_QUEUE_DEFAULTS)) {
        if (block[key] !== undefined && block[key] !== null) filled[key] = block[key];
    }
    const whole = (key: string, minimum: number) => {
        const value = filled[key];
        if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) {
            throw new Error(
                `Configuration Error: app.workflows.executionQueue.${key} must be a whole number of ` +
                    `${minimum} or more, not ${JSON.stringify(value)}.`
            );
        }
    };
    if (typeof filled.enabled !== "boolean") {
        throw new Error(
            "Configuration Error: app.workflows.executionQueue.enabled must be true or false (a JSON boolean)."
        );
    }
    whole("maxInFlight", 0);
    whole("systemMaxInFlight", 0);
    whole("maxQueued", 1);
    whole("maxQueueWaitHours", 1);
    if (!(EXECUTION_QUEUE_FAIRNESS_MODES as readonly unknown[]).includes(filled.fairness)) {
        throw new Error(
            `Configuration Error: app.workflows.executionQueue.fairness must be one of ` +
                `${EXECUTION_QUEUE_FAIRNESS_MODES.join(", ")}, not ${JSON.stringify(
                    filled.fairness
                )}.`
        );
    }
    config.app.workflows = { ...(config.app.workflows ?? {}), executionQueue: filled };
}

/**
 * Reject an app.pipelines.useImageTo3d.modelCacheGeneration that is not a whole number of 0 or more. The
 * value becomes a path segment of the model cache's EFS directory and S3 prefix (`hf_cache/g<N>/<model>`),
 * which the container composes by the same rule and refuses to run when they disagree.
 */
export function validateImageTo3dModelCacheGeneration(
    block: ConfigPublic["app"]["pipelines"]["useImageTo3d"]
): void {
    const generation = block.modelCacheGeneration;
    if (typeof generation !== "number" || !Number.isSafeInteger(generation) || generation < 0) {
        const shown = JSON.stringify(generation);
        throw new Error(
            `Configuration Error: useImageTo3d.modelCacheGeneration must be a whole number of 0 or ` +
                `more, not ${shown}. Raise it by one to start every model on an empty weight cache.`
        );
    }
}

/**
 * app.pipelines.useConversion3dBasic.enableStepInput: absent or null is false, so a config.json written
 * before the key keeps an image without Open CASCADE; any other value must be a JSON boolean.
 */
export function resolveConversion3dBasicStepInput(config: { app: any }): void {
    const block = config.app.pipelines.useConversion3dBasic;
    const value = block.enableStepInput;
    if (value === undefined || value === null) {
        block.enableStepInput = false;
        return;
    }
    if (typeof value !== "boolean") {
        throw new Error(
            "Configuration Error: app.pipelines.useConversion3dBasic.enableStepInput must be true or false (a JSON boolean). Leave it out to keep STEP input off."
        );
    }
}

/**
 * app.pipelines.useConversion3dBasic.batchTier: absent or null is `{ enabled: false, maxMemoryGiB: 120 }`,
 * so a config.json written before the key deploys exactly what it did. `enabled` must be a JSON boolean and
 * `maxMemoryGiB` one of the job sizes (30, 60, 120); no vCPU/memory pair is user-supplied. The VPC
 * requirement is checked with the other VPC-requiring features.
 */
export function resolveConversion3dBasicBatchTier(config: { app: any }): void {
    const block = config.app.pipelines.useConversion3dBasic;
    if (block.batchTier === undefined || block.batchTier === null) {
        block.batchTier = { enabled: false, maxMemoryGiB: 120 };
        return;
    }
    const tier = block.batchTier;
    if (typeof tier !== "object" || Array.isArray(tier)) {
        throw new Error(
            "Configuration Error: app.pipelines.useConversion3dBasic.batchTier must be an object with enabled and maxMemoryGiB."
        );
    }
    if (tier.enabled === undefined || tier.enabled === null) {
        tier.enabled = false;
    } else if (typeof tier.enabled !== "boolean") {
        throw new Error(
            "Configuration Error: app.pipelines.useConversion3dBasic.batchTier.enabled must be true or false (a JSON boolean). Leave it out to keep the Batch tier off."
        );
    }
    if (tier.maxMemoryGiB === undefined || tier.maxMemoryGiB === null) {
        tier.maxMemoryGiB = 120;
    }
    const sizes = CONVERSION_3D_BASIC_BATCH_TIER_JOB_SIZES.map((size) => size.memoryGiB);
    if (!sizes.includes(tier.maxMemoryGiB)) {
        throw new Error(
            "Configuration Error: app.pipelines.useConversion3dBasic.batchTier.maxMemoryGiB must be one of " +
                sizes.join(", ") +
                " (the memory in GiB of the largest job the tier may start); got " +
                JSON.stringify(tier.maxMemoryGiB) +
                "."
        );
    }
}

/** Where a GPU check deploys, as its messages name it: `eu-west-1 (commercial partition)`. */
function gpuRegionLabel(env: { partition?: string; region?: string } | undefined): string {
    const partition = env?.partition ?? "";
    return `${env?.region} (${PARTITION_LABELS[partition] ?? `'${partition}' partition`})`;
}

/**
 * Who takes a VAMS default GPU list, for offeredDefaultInstanceTypes(): the compute environment the warnings
 * name, the pipeline block, and the key that sets the list (absent for a pipeline that has none).
 */
export interface GpuDefaultListUse {
    environment: string;
    block: string;
    key?: string;
}

/**
 * VAMS's own default GPU list `defaults` (one the config does not name) for `env`'s Region: the types whose
 * family GPU_FAMILIES_OFFERED_BY_REGION lists for the Region, in their order, because AWS Batch can set a
 * compute environment that lists a type its Region does not offer to INVALID, and then it starts no job on
 * any of its types. A Region missing from the table keeps the whole list. `use`, given while the pipeline is
 * on, prints one warning per type left out, and refuses a Region that offers none of the types, naming the
 * key to set. Without `use` (the pipeline is off, or the caller reports it) such a Region keeps the list.
 */
export function offeredDefaultInstanceTypes(
    defaults: readonly string[],
    env: { partition?: string; region?: string } | undefined,
    use?: GpuDefaultListUse
): string[] {
    const offered = GPU_FAMILIES_OFFERED_BY_REGION[env?.region ?? ""];
    if (!offered) return [...defaults];
    const kept = defaults.filter((type) => offered.includes(type.split(".")[0]));
    if (!use) return kept.length > 0 ? kept : [...defaults];
    const where = gpuRegionLabel(env);
    if (kept.length === 0) {
        throw new Error(
            `Configuration Error: ${use.block} is enabled while deploying to ${where}, which offers none ` +
                `of VAMS's default GPU instance types for it (${defaults.join(
                    ", "
                )}), so AWS Batch could ` +
                `never start its jobs there. ${
                    use.key ? `Set ${use.key} to GPU types the Region offers, or set` : "Set"
                } ${use.block}.enabled to false.`
        );
    }
    for (const type of defaults.filter((t) => !kept.includes(t))) {
        console.warn(
            `Configuration Warning: ${use.environment} leaves ${type} out of VAMS's default GPU ` +
                `instance types, because ${where} does not offer it.`
        );
    }
    return kept;
}

/**
 * The converter's default instance types for the deployment's `env` (an unknown or absent partition takes
 * the commercial list), without the types its Region does not offer (offeredDefaultInstanceTypes).
 */
export function defaultNvidiaCadConverterInstanceTypes(
    env: { partition?: string; region?: string } | undefined,
    use?: GpuDefaultListUse
): string[] {
    const partition = env?.partition;
    return offeredDefaultInstanceTypes(
        partition === "aws-us-gov" || partition === "aws-eusc"
            ? RESTRICTED_PARTITION_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES
            : DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES,
        env,
        use
    );
}

/**
 * Isaac Lab's default instance types for the deployment's `env` (an unknown or absent partition takes the
 * commercial list), without the types its Region does not offer (offeredDefaultInstanceTypes).
 */
export function defaultIsaacLabInstanceTypes(
    env: { partition?: string; region?: string } | undefined,
    use?: GpuDefaultListUse
): string[] {
    return offeredDefaultInstanceTypes(
        RESTRICTED_PARTITION_ISAAC_LAB_INSTANCE_TYPES[env?.partition ?? ""] ??
            DEFAULT_ISAAC_LAB_INSTANCE_TYPES,
        env,
        use
    );
}

/** The Gaussian splat toolbox's list for `partition` before the Region filter: G6 alone where AWS offers no G5. */
function splatToolboxPartitionInstanceTypes(partition: string | undefined): readonly string[] {
    return partition === "aws-us-gov" || partition === "aws-eusc"
        ? RESTRICTED_PARTITION_SPLAT_TOOLBOX_INSTANCE_TYPES
        : DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES;
}

/**
 * The Gaussian splat toolbox's instance types for the deployment's `env`: the G6 list in the AWS GovCloud (US)
 * and AWS European Sovereign Cloud partitions and DEFAULT_SPLAT_TOOLBOX_INSTANCE_TYPES elsewhere, without the
 * types the Region does not offer. checkGpuInstanceTypeOfferings() warns about each type left out, and refuses
 * the pipeline in a Region that offers none of them.
 */
export function splatToolboxInstanceTypes(
    env: { partition?: string; region?: string } | undefined
): string[] {
    return offeredDefaultInstanceTypes(splatToolboxPartitionInstanceTypes(env?.partition), env);
}

/**
 * The instance types of a Cosmos compute environment that no enabled model uses: `commercial` (the
 * construct's own fallback) outside the AWS GovCloud (US) and AWS European Sovereign Cloud partitions, without
 * the types the Region does not offer, and RESTRICTED_PARTITION_UNUSED_COSMOS_INSTANCE_TYPES in them. No warning
 * names the types left out, because no key sets this list.
 */
export function unusedCosmosInstanceTypes(
    env: { partition?: string; region?: string } | undefined,
    commercial: string[]
): string[] {
    const partition = env?.partition;
    // shortcut: a Region that offers none of `commercial` keeps it whole, because this environment receives
    // no job. Pick an offered type here if it ever takes jobs.
    return partition === "aws-us-gov" || partition === "aws-eusc"
        ? [...RESTRICTED_PARTITION_UNUSED_COSMOS_INSTANCE_TYPES]
        : offeredDefaultInstanceTypes(commercial, env);
}

/** A GPU family as AWS writes it: `g6e` is G6e, `gr6` Gr6, `p6-b200` P6-B200. */
function gpuFamilyName(family: string): string {
    return (
        family.charAt(0).toUpperCase() +
        family.slice(1).replace(/-([a-z])/g, (m) => m.toUpperCase())
    );
}

/** `a`, `a and b`, `a, b and c`. */
function joinAnd(items: readonly string[]): string {
    return items.length < 2
        ? items.join("")
        : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/**
 * Checks each GPU instance type list that becomes a compute environment (GPU_INSTANCE_TYPE_LISTS, when its
 * switches are on) against the GPU families the deployment Region offers (GPU_FAMILIES_OFFERED_BY_REGION; a
 * Region not listed there is not checked). A list that names no type the Region offers is an error, because
 * AWS Batch could never start its jobs there; every such list is reported in one error. In the commercial
 * partition such a list is used as given, with a warning, because AWS may offer the types there by now. A list
 * that also names types the Region does not offer is a warning; in the commercial partition its compute
 * environment leaves those types out (one warning per type), and in the restricted partitions the list is used
 * as given. In the restricted partitions only, a model tier's list that names only families other than
 * those the tier is sized for is also a warning. The Gaussian splat toolbox, which has no list key, is
 * refused where the Region offers none of its types, and each type its compute environment leaves out is a
 * warning. Keyed on the resolved Region, not on app.govCloud.enabled, and
 * run before the pipelines' token and instance-list checks, so an operator is told first that a tier cannot
 * run there. Returns the types it left out of each list, keyed by the block under app.pipelines, so a later
 * check of a rewritten list can say so.
 */
export function checkGpuInstanceTypeOfferings(config: {
    env: { partition?: string; region?: string };
    app: { pipelines: unknown };
}): Record<string, string[]> {
    const dropped: Record<string, string[]> = {};
    const region = config.env.region ?? "";
    const offered = GPU_FAMILIES_OFFERED_BY_REGION[region];
    if (!offered) return dropped;
    const partition = config.env.partition ?? "";
    const where = `${region} (${PARTITION_LABELS[partition] ?? `'${partition}' partition`})`;
    const at = (path: string): any =>
        path.split(".").reduce<any>((node, key) => node?.[key], config.app.pipelines);
    const familyOf = (type: string) => type.split(".")[0];
    const errors: string[] = [];
    for (const entry of GPU_INSTANCE_TYPE_LISTS) {
        if (
            !entry.switches.every((s) => !!at(s)) ||
            (entry.offSwitch && at(entry.offSwitch) === true)
        ) {
            continue;
        }
        const list = at(`${entry.block}.instanceTypes`);
        // An empty or malformed list is reported by the pipeline's own check.
        if (!Array.isArray(list) || list.length === 0) continue;
        const types = list.filter((t): t is string => typeof t === "string");
        const listed = types.filter((t) => offered.includes(familyOf(t)));
        const unoffered = types.filter((t) => !offered.includes(familyOf(t)));
        const block = `app.pipelines.${entry.block}`;
        const enabledPath = `app.pipelines.${entry.switches[entry.switches.length - 1]}`;
        const sizedFor = entry.sizedFor ? joinAnd(entry.sizedFor.map(gpuFamilyName)) : "";
        // A commercial Region's list that names no type the table shows is used as given, with a warning:
        // AWS may have started to offer the types there since the table was read.
        if (listed.length === 0 && !RESTRICTED_GPU_PARTITIONS.includes(partition)) {
            console.warn(
                `Configuration Warning: ${block}.instanceTypes (${types.join(
                    ", "
                )}) names no type that ` +
                    `${where} offers in VAMS's Region table, and is used as given. If AWS does not offer ` +
                    `them there, AWS Batch can never start its jobs: list types of the GPU families the ` +
                    `Region offers (${joinAnd(
                        offered.map(gpuFamilyName)
                    )}), or set ${enabledPath} to false.`
            );
            continue;
        }
        if (listed.length === 0) {
            if (entry.sizedFor && !entry.sizedFor.some((f) => offered.includes(f))) {
                const elsewhere = Object.keys(GPU_FAMILIES_OFFERED_BY_REGION).filter(
                    (r) =>
                        r !== region &&
                        region_info.RegionInfo.get(r).partition === partition &&
                        entry.sizedFor!.some((f) => GPU_FAMILIES_OFFERED_BY_REGION[r].includes(f))
                );
                errors.push(
                    `Configuration Error: ${block} is enabled while deploying to ${where}. AWS does not ` +
                        `offer the ${sizedFor} GPU instances this model tier is sized for there${
                            elsewhere.length ? ` (${joinAnd(elsewhere)} offers them)` : ""
                        }, and its instanceTypes (${types.join(
                            ", "
                        )}) name no type the Region offers, ` +
                        `so AWS Batch could never start its jobs there. Set ${enabledPath} to false` +
                        `${
                            elsewhere.length ? `, or deploy to ${elsewhere.join(" or ")}` : ""
                        }. A list ` +
                        `that names a GPU type the Region offers is accepted with a warning, because VAMS ` +
                        `has not run this tier on one.`
                );
            } else {
                errors.push(
                    `Configuration Error: ${block}.instanceTypes (${types.join(
                        ", "
                    )}) names no type ` +
                        `that ${where} offers, so AWS Batch could never start its jobs there. List types ` +
                        `of the GPU families the Region offers (${joinAnd(
                            offered.map(gpuFamilyName)
                        )}), ` +
                        `or set ${enabledPath} to false.`
                );
            }
            continue;
        }
        if (unoffered.length > 0 && !RESTRICTED_GPU_PARTITIONS.includes(partition)) {
            // In the commercial partition the compute environment leaves out the types the table does not show
            // for the Region: one of them would make the whole environment INVALID at its first job, and the
            // list still names a type the Region offers. A stale table can cost only a newly offered type.
            at(entry.block).instanceTypes = listed;
            dropped[entry.block] = unoffered;
            // resolveConversion3dBasicNvidiaCadConverter checked the converter's memory on the list as written;
            // check it again on the list the compute environment gets, in case only a left-out type had it.
            if (
                entry.block === "useConversion3dBasic.nvidiaCadConverter" &&
                at("useConversion3dBasic.batchTier.enabled") === true
            ) {
                try {
                    validateNvidiaCadConverterInstanceFitness(
                        listed,
                        at("useConversion3dBasic.batchTier.maxMemoryGiB"),
                        `${block}.instanceTypes, without the types ${where} does not offer (${unoffered.join(
                            ", "
                        )}),`
                    );
                } catch (e) {
                    errors.push((e as Error).message);
                }
            }
            for (const type of unoffered) {
                console.warn(
                    `Configuration Warning: ${block}.instanceTypes names ${type}, which ${where} does not ` +
                        `offer, so its compute environment leaves it out. AWS Batch sets a compute environment ` +
                        `that lists a type its Region does not offer to INVALID, and then it starts no job on ` +
                        `any of its types.`
                );
            }
        } else if (unoffered.length > 0) {
            console.warn(
                `Configuration Warning: ${block}.instanceTypes names ${unoffered.join(
                    ", "
                )}, which ` +
                    `${where} does not offer. AWS Batch can set a compute environment that lists a type ` +
                    `its Region does not offer to INVALID, and then it starts no job on any of its types. ` +
                    `Remove them.`
            );
        }
        // Only in AWS GovCloud (US) and the AWS European Sovereign Cloud, whose templates list types outside
        // the families a tier is sized for (#3081); the commercial Regions of the table do not get it.
        if (
            RESTRICTED_GPU_PARTITIONS.includes(partition) &&
            entry.sizedFor &&
            !listed.some((t) => entry.sizedFor!.includes(familyOf(t)))
        ) {
            console.warn(
                `Configuration Warning: ${block}.instanceTypes names ${listed.join(
                    ", "
                )}, outside the ` +
                    `${sizedFor} GPU families this model tier is sized for. VAMS has not run the tier on ` +
                    `them: check that each carries the GPU count and memory the tier needs, and evaluate ` +
                    `the tier in a non-production deployment.`
            );
        }
    }
    // The Gaussian splat toolbox has no instanceTypes key: its compute environment takes VAMS's list without
    // the types the Region does not offer (splatToolboxInstanceTypes).
    if (at("useSplatToolbox.enabled") === true) {
        try {
            offeredDefaultInstanceTypes(splatToolboxPartitionInstanceTypes(partition), config.env, {
                environment:
                    "The Gaussian splat toolbox compute environment (app.pipelines.useSplatToolbox)",
                block: "app.pipelines.useSplatToolbox",
            });
        } catch (e) {
            errors.push((e as Error).message);
        }
    }
    if (errors.length > 0) throw new Error(errors.join("\n"));
    return dropped;
}

/**
 * Checks that the converter's GPU instance list can run the largest job `batchTier.maxMemoryGiB` allows.
 * Throws when no listed type has the memory for that rung (jobs would wait in RUNNABLE until the state
 * timeout) and for a type outside the g and p accelerated families (it cannot satisfy the one-GPU
 * request). A g or p type missing from the memory table is accepted with a warning.
 */
export function validateNvidiaCadConverterInstanceFitness(
    instanceTypes: string[],
    maxMemoryGiB: number,
    configPath: string
): void {
    const accelerated = /^(g|p)\d/;
    const outside = instanceTypes.filter((type) => !accelerated.test(type));
    if (outside.length > 0) {
        throw new Error(
            `Configuration Error: ${configPath} includes ${outside.join(
                ", "
            )}, which is outside the g and p GPU instance families. The converter job reserves one GPU, so AWS Batch can never place it there.`
        );
    }
    const needed = maxMemoryGiB / NVIDIA_CAD_CONVERTER_REGISTERED_MEMORY_SHARE;
    let fits = false;
    for (const type of instanceTypes) {
        const memory = NVIDIA_CAD_CONVERTER_MEMORY_GIB_BY_INSTANCE_TYPE[type];
        if (memory === undefined) {
            console.warn(
                `Configuration Warning: ${configPath} includes ${type}, whose memory VAMS cannot verify. The largest job (${maxMemoryGiB} GiB) needs an instance of at least ${needed} GiB.`
            );
            fits = true;
        } else if (memory >= needed) {
            fits = true;
        }
    }
    if (!fits) {
        throw new Error(
            `Configuration Error: ${configPath} has no instance type with the memory for the largest job (${maxMemoryGiB} GiB, batchTier.maxMemoryGiB), which needs an instance of at least ${needed} GiB. Add a larger type such as g5.8xlarge or lower batchTier.maxMemoryGiB; otherwise those jobs wait in RUNNABLE until the state timeout.`
        );
    }
}

/**
 * The NVIDIA converter of the 3D Basic Conversion pipeline (issue 2852), the block
 * `app.pipelines.useConversion3dBasic.nvidiaCadConverter`:
 *
 * - `enabled`: absent or null is false; any other value must be a JSON boolean. On, the pipeline gets AWS
 *   Batch job definitions for the `batch-cad` image, which reads kernel and interchange CAD formats. It
 *   runs only on the Batch tier, so it requires `batchTier.enabled`.
 * - `enableAutoCadRevitInput`: absent or null is false; a JSON boolean otherwise. It extends the converter
 *   with DWG, DXF and Revit, so it requires `enabled`.
 * - `cpuOnlyWithLicense`: absent or null is false; a JSON boolean otherwise. Off, the converter runs on an
 *   AWS Batch EC2 compute environment of NVIDIA GPU instances, because NVIDIA's terms license Omniverse
 *   components to run on NVIDIA Platforms. On, it runs on CPU-only Fargate, which may need a licence from
 *   NVIDIA (in VAMS's reading an enterprise licence), procured by the customer before this is turned on.
 *   VAMS neither checks nor supplies the licence.
 * - `useCodeBuild`: absent or null is false; a JSON boolean otherwise. On, the `batch-cad` image (about
 *   2.4 GB) is built in AWS CodeBuild instead of on the deploying host.
 * - `instanceTypes`: absent or null takes `defaultNvidiaCadConverterInstanceTypes(config.env)`
 *   (g6 4xlarge and larger in `aws-us-gov` and `aws-eusc`, DEFAULT_NVIDIA_CAD_CONVERTER_INSTANCE_TYPES
 *   elsewhere, without the types the Region does not offer); otherwise a
 *   non-empty array of instance type names for the GPU compute environment. Ignored with `cpuOnlyWithLicense`.
 *   With the converter enabled in GPU mode, at least one type must have the memory for the largest job
 *   `batchTier.maxMemoryGiB` allows, and every type must be in the g or p families (an unlisted g or p type
 *   is accepted with a warning).
 *
 * An absent block is all defaults. Every key is validated whatever `useConversion3dBasic.enabled` says, and
 * has no effect while the pipeline is off. The block replaced the keys `enableNativeCadInput`,
 * `enableAutoCadRevitInput` and `nativeCad` before any release: a config that still has one fails here and
 * names the new key. There is no option to use a pre-built image repository for the `batch-cad` image.
 *
 * Call after resolveConversion3dBasicBatchTier, which supplies `batchTier`.
 */
export function resolveConversion3dBasicNvidiaCadConverter(config: {
    app: any;
    env?: { partition?: string; region?: string };
}): void {
    const block = config.app.pipelines.useConversion3dBasic;
    const prefix = "app.pipelines.useConversion3dBasic.";
    const renamed: Array<[string, string]> = [
        ["enableNativeCadInput", "nvidiaCadConverter.enabled"],
        ["enableAutoCadRevitInput", "nvidiaCadConverter.enableAutoCadRevitInput"],
        ["nativeCad", "nvidiaCadConverter.useCodeBuild"],
    ];
    for (const [oldKey, newKey] of renamed) {
        if (block[oldKey] !== undefined) {
            throw new Error(
                `Configuration Error: ${prefix}${oldKey} was replaced by ${prefix}${newKey}, ` +
                    `inside the new ${prefix}nvidiaCadConverter block. Move the value and remove ${oldKey}.`
            );
        }
    }
    if (block.nvidiaCadConverter === undefined || block.nvidiaCadConverter === null) {
        block.nvidiaCadConverter = {};
    } else if (
        typeof block.nvidiaCadConverter !== "object" ||
        Array.isArray(block.nvidiaCadConverter)
    ) {
        throw new Error(
            `Configuration Error: ${prefix}nvidiaCadConverter must be an object with enabled, enableAutoCadRevitInput, cpuOnlyWithLicense, useCodeBuild and instanceTypes. Leave it out to keep the converter off.`
        );
    }
    const converter = block.nvidiaCadConverter;
    const readBoolean = (key: string): boolean => {
        const value = converter[key];
        if (value === undefined || value === null) {
            converter[key] = false;
            return false;
        }
        if (typeof value !== "boolean") {
            throw new Error(
                `Configuration Error: ${prefix}nvidiaCadConverter.${key} must be true or false (a JSON boolean). Leave it out to keep it off.`
            );
        }
        return value;
    };
    const enabled = readBoolean("enabled");
    const autoCadRevitInput = readBoolean("enableAutoCadRevitInput");
    const cpuOnly = readBoolean("cpuOnlyWithLicense");
    readBoolean("useCodeBuild");
    if (converter.instanceTypes === undefined || converter.instanceTypes === null) {
        converter.instanceTypes = defaultNvidiaCadConverterInstanceTypes(
            config.env,
            enabled && !cpuOnly && block.enabled === true
                ? {
                      environment: `The native CAD converter compute environment (${prefix}nvidiaCadConverter.instanceTypes is not set)`,
                      block: `${prefix}nvidiaCadConverter`,
                      key: `${prefix}nvidiaCadConverter.instanceTypes`,
                  }
                : undefined
        );
    } else if (
        !Array.isArray(converter.instanceTypes) ||
        converter.instanceTypes.length === 0 ||
        converter.instanceTypes.some(
            (type: unknown) =>
                typeof type !== "string" || !NVIDIA_CAD_CONVERTER_INSTANCE_TYPE_PATTERN.test(type)
        )
    ) {
        throw new Error(
            `Configuration Error: ${prefix}nvidiaCadConverter.instanceTypes must be a non-empty array of EC2 instance type names such as g5.4xlarge; got ${JSON.stringify(
                converter.instanceTypes
            )}.`
        );
    }
    if (enabled && !cpuOnly && block.batchTier.enabled === true) {
        validateNvidiaCadConverterInstanceFitness(
            converter.instanceTypes,
            block.batchTier.maxMemoryGiB,
            `${prefix}nvidiaCadConverter.instanceTypes`
        );
    }
    if (enabled && block.batchTier.enabled !== true) {
        throw new Error(
            `Configuration Error: ${prefix}nvidiaCadConverter.enabled requires ${prefix}batchTier.enabled to be true, because native CAD files are converted only on AWS Batch. Enable the Batch tier (which needs app.useGlobalVpc.enabled) or set nvidiaCadConverter.enabled to false.`
        );
    }
    if (autoCadRevitInput && !enabled) {
        throw new Error(
            `Configuration Error: ${prefix}nvidiaCadConverter.enableAutoCadRevitInput requires ${prefix}nvidiaCadConverter.enabled to be true, because DWG, DXF and Revit input uses the NVIDIA converter. Set nvidiaCadConverter.enabled to true or set enableAutoCadRevitInput to false.`
        );
    }
}

/** Reject an app.pipelines.useZipDownloads value outside its type or bounds, and an invalid Fargate size. */
export function validateZipDownloadsConfig(config: ConfigPublic): void {
    const block = config.app.pipelines.useZipDownloads;
    if (typeof block.enabled !== "boolean") {
        throw new Error(
            "Configuration Error: app.pipelines.useZipDownloads.enabled must be true or false."
        );
    }
    if (typeof block.useCodeBuild !== "boolean") {
        throw new Error(
            "Configuration Error: app.pipelines.useZipDownloads.useCodeBuild must be true or false."
        );
    }
    for (const [key, bound] of Object.entries(ZIP_DOWNLOADS_BOUNDS)) {
        const value = (block as Record<string, unknown>)[key];
        if (
            typeof value !== "number" ||
            !Number.isInteger(value) ||
            value < bound.min ||
            value > bound.max
        ) {
            throw new Error(
                `Configuration Error: app.pipelines.useZipDownloads.${key} must be a whole number of ` +
                    `${bound.unit} between ${bound.min} and ${bound.max}.`
            );
        }
    }
    if (!ZIP_DOWNLOADS_COMPUTE_VCPUS.includes(block.computeVcpu)) {
        throw new Error(
            "Configuration Error: app.pipelines.useZipDownloads.computeVcpu must be 4, 8 or 16."
        );
    }
    if (!isFargateCpuMemory(block.computeVcpu, block.computeMemoryGiB)) {
        throw new Error(
            `Configuration Error: app.pipelines.useZipDownloads.computeMemoryGiB (${block.computeMemoryGiB}) is ` +
                `not an AWS Fargate memory size for ${block.computeVcpu} vCPU. 4 vCPU takes 8-30 GiB, ` +
                `8 vCPU 16-60 GiB in 4 GiB steps, 16 vCPU 32-120 GiB in 8 GiB steps.`
        );
    }
}

/**
 * Defaults and validates `app.auditLogging`: an absent block or `recordReads` key means `true`; any
 * value that is not a JSON boolean is a configuration error rather than being read as truthy. The
 * `search` block fills each absent key with its default (`enabled` is `true` when absent, `false` in aws-eusc:
 * audit log search is deployed unless a deployment turns it off); a value that is not an integer in range, or
 * an `enabled` that is not a boolean, is a configuration error. `enabled: true` in the `aws-eusc`
 * partition is refused because Amazon CloudWatch Logs Insights is not available there. Exported for the config tests.
 */
export function resolveAuditLoggingConfig(config: ConfigPublic): void {
    const app = config.app as unknown as { auditLogging?: unknown };
    if (app.auditLogging === undefined || app.auditLogging === null) {
        // `search` is filled with its defaults below.
        app.auditLogging = { recordReads: true };
    } else if (typeof app.auditLogging !== "object" || Array.isArray(app.auditLogging)) {
        throw new Error(
            "Configuration Error: app.auditLogging must be an object, for example " +
                '{"recordReads": true}.'
        );
    }
    const block = app.auditLogging as { recordReads?: unknown; search?: unknown };
    if (block.recordReads === undefined || block.recordReads === null) {
        block.recordReads = true;
    } else if (typeof block.recordReads !== "boolean") {
        throw new Error(
            "Configuration Error: app.auditLogging.recordReads must be true or false (a JSON " +
                `boolean), not ${JSON.stringify(block.recordReads)}.`
        );
    }
    resolveAuditSearchConfig(block, config);
}

function auditSearchInteger(
    search: Record<string, unknown>,
    key: keyof typeof AUDIT_SEARCH_DEFAULTS,
    min: number,
    max: number
): number {
    const value = search[key];
    if (value === undefined || value === null) {
        return AUDIT_SEARCH_DEFAULTS[key];
    }
    if (typeof value !== "number" || !Number.isInteger(value) || value < min || value > max) {
        throw new Error(
            `Configuration Error: app.auditLogging.search.${key} must be an integer from ${min} to ` +
                `${max}, not ${JSON.stringify(value)}.`
        );
    }
    return value;
}

function resolveAuditSearchConfig(block: { search?: unknown }, config: ConfigPublic): void {
    if (block.search === undefined || block.search === null) {
        block.search = {};
    } else if (typeof block.search !== "object" || Array.isArray(block.search)) {
        throw new Error(
            "Configuration Error: app.auditLogging.search must be an object of search limits, for " +
                'example {"maxRows": 1000}.'
        );
    }
    const search = block.search as Record<string, unknown>;
    const known = new Set(Object.keys(AUDIT_SEARCH_DEFAULTS));
    for (const key of Object.keys(search)) {
        if (key !== "enabled" && !known.has(key)) {
            throw new Error(
                `Configuration Error: app.auditLogging.search.${key} is not a known setting. ` +
                    `Known settings: enabled, ${Array.from(known).join(", ")}.`
            );
        }
    }
    // On/off switch for the search capability only (routes, Lambda, query table, web page, CLI and MCP
    // tools). Recording of audit events is not affected. Absent = on (off in aws-eusc). The EU Sovereign Cloud has no
    // CloudWatch Logs Insights, so a search deployment there cannot work and is refused.
    // An absent key is on everywhere except aws-eusc, where it is off so that a configuration written
    // before this key existed still synthesizes there; an explicit true in aws-eusc is refused.
    let enabled = config.env?.partition !== "aws-eusc";
    if (search.enabled !== undefined && search.enabled !== null) {
        if (typeof search.enabled !== "boolean") {
            throw new Error(
                "Configuration Error: app.auditLogging.search.enabled must be true or false (a JSON " +
                    `boolean), not ${JSON.stringify(search.enabled)}.`
            );
        }
        enabled = search.enabled;
    }
    if (enabled && config.env?.partition === "aws-eusc") {
        throw new Error(
            "Configuration Error: app.auditLogging.search.enabled is true, but audit log search needs " +
                "Amazon CloudWatch Logs Insights, which is not available in the 'aws-eusc' partition " +
                "(AWS European Sovereign Cloud). Set app.auditLogging.search.enabled to false there; " +
                "the recording of audit events is not affected."
        );
    }
    const resolved = {
        enabled,
        maxQueryWindowDays: auditSearchInteger(
            search,
            "maxQueryWindowDays",
            1,
            AUDIT_SEARCH_CEILINGS.maxQueryWindowDays
        ),
        maxRows: auditSearchInteger(search, "maxRows", 1, AUDIT_SEARCH_CEILINGS.maxRows),
        maxConcurrentQueries: auditSearchInteger(
            search,
            "maxConcurrentQueries",
            1,
            AUDIT_SEARCH_CEILINGS.maxConcurrentQueries
        ),
        maxConcurrentQueriesPerUser: 0,
        queryDeadlineSeconds: auditSearchInteger(
            search,
            "queryDeadlineSeconds",
            10,
            AUDIT_SEARCH_CEILINGS.queryDeadlineSeconds
        ),
        longPollWaitSeconds: 0,
        handleRetentionMinutes: 0,
        maxContainsTermLength: auditSearchInteger(
            search,
            "maxContainsTermLength",
            3,
            AUDIT_SEARCH_CEILINGS.maxContainsTermLength
        ),
        maxContainsTerms: auditSearchInteger(
            search,
            "maxContainsTerms",
            1,
            AUDIT_SEARCH_CEILINGS.maxContainsTerms
        ),
    };
    // The per-user cap can never exceed the VAMS-wide cap. A default per-user cap larger than a
    // lowered VAMS-wide cap follows the VAMS-wide cap; an explicit one above it is an error.
    const perUserExplicit = search.maxConcurrentQueriesPerUser;
    resolved.maxConcurrentQueriesPerUser = auditSearchInteger(
        search,
        "maxConcurrentQueriesPerUser",
        1,
        resolved.maxConcurrentQueries
    );
    if (perUserExplicit === undefined || perUserExplicit === null) {
        resolved.maxConcurrentQueriesPerUser = Math.min(
            AUDIT_SEARCH_DEFAULTS.maxConcurrentQueriesPerUser,
            resolved.maxConcurrentQueries
        );
    }
    // The long poll holds one API request, so it stays below the API integration timeout.
    const apiTimeout =
        config.app.api?.apiGatewayRest?.apiGatewayTimeoutTime ??
        API_GATEWAY_DEFAULT_TIMEOUT_SECONDS;
    const longPollMax = Math.min(
        AUDIT_SEARCH_CEILINGS.longPollWaitSeconds,
        apiTimeout - AUDIT_SEARCH_POLL_HEADROOM_SECONDS
    );
    resolved.longPollWaitSeconds = auditSearchInteger(
        search,
        "longPollWaitSeconds",
        0,
        longPollMax
    );
    resolved.handleRetentionMinutes = auditSearchInteger(
        search,
        "handleRetentionMinutes",
        AUDIT_SEARCH_MIN_HANDLE_RETENTION_MINUTES,
        AUDIT_SEARCH_CEILINGS.handleRetentionMinutes
    );
    block.search = resolved;
}

// Retention rules driven by app.uploadSessions.expiryDays. The next two functions feed both the record
// expiry (session heads and file items, via the Lambda environment) and the asset bucket lifecycle
// rules, so the two cannot drift; infra/test pins them equal. At the default 7 days they return today's
// values (abort incomplete multipart uploads after 7 days, expire temp-uploads/ after 30 days).
/** Days after which an incomplete multipart upload is aborted on a VAMS-created asset bucket. */
export function uploadSessionsMultipartAbortDays(expiryDays: number): number {
    return Math.max(7, expiryDays);
}
/** Days after which a staged object under temp-uploads/ expires on a VAMS-created asset bucket. */
export function uploadSessionsStagedExpiryDays(expiryDays: number): number {
    return Math.max(30, expiryDays + 7);
}
/**
 * Defaults and validates `app.uploadSessions`: an absent block or key takes its default, so a config.json
 * from before the feature keeps today's behaviour. An unknown key, a value that is not a whole number in
 * range, or an `enabled` that is not a JSON boolean is a configuration error. The per-session byte limit
 * cannot exceed the per-user open byte limit. Exported for the config tests.
 */
export function resolveUploadSessionsConfig(config: ConfigPublic): void {
    const app = config.app as unknown as { uploadSessions?: unknown };
    if (app.uploadSessions === undefined || app.uploadSessions === null) {
        app.uploadSessions = {};
    } else if (typeof app.uploadSessions !== "object" || Array.isArray(app.uploadSessions)) {
        throw new Error(
            "Configuration Error: app.uploadSessions must be an object, for example " +
                '{"enabled": true, "expiryDays": 7}.'
        );
    }
    const block = app.uploadSessions as Record<string, unknown>;
    const known = Object.keys(UPLOAD_SESSIONS_DEFAULTS);
    for (const key of Object.keys(block)) {
        if (!known.includes(key)) {
            throw new Error(
                `Configuration Error: app.uploadSessions.${key} is not a known setting. ` +
                    `Known settings: ${known.join(", ")}.`
            );
        }
    }
    const resolved: Record<string, unknown> = { ...UPLOAD_SESSIONS_DEFAULTS };
    if (block.enabled !== undefined && block.enabled !== null) {
        if (typeof block.enabled !== "boolean") {
            throw new Error(
                "Configuration Error: app.uploadSessions.enabled must be true or false (a JSON " +
                    `boolean), not ${JSON.stringify(block.enabled)}.`
            );
        }
        resolved.enabled = block.enabled;
    }
    for (const [key, bound] of Object.entries(UPLOAD_SESSIONS_BOUNDS)) {
        const value = block[key];
        if (value === undefined || value === null) {
            continue;
        }
        if (
            typeof value !== "number" ||
            !Number.isInteger(value) ||
            value < bound.min ||
            value > bound.max
        ) {
            throw new Error(
                `Configuration Error: app.uploadSessions.${key} must be a whole number of ` +
                    `${bound.unit} between ${bound.min} and ${bound.max}, not ${JSON.stringify(
                        value
                    )}.`
            );
        }
        resolved[key] = value;
    }
    if ((resolved.maxSessionBytesGiB as number) > (resolved.maxOpenBytesPerUserGiB as number)) {
        // A default per-session limit above a lowered per-user limit follows the per-user limit; an
        // explicit one above it is an error.
        if (block.maxSessionBytesGiB === undefined || block.maxSessionBytesGiB === null) {
            resolved.maxSessionBytesGiB = resolved.maxOpenBytesPerUserGiB;
        }
    }
    if ((resolved.maxSessionBytesGiB as number) > (resolved.maxOpenBytesPerUserGiB as number)) {
        throw new Error(
            `Configuration Error: app.uploadSessions.maxSessionBytesGiB (${resolved.maxSessionBytesGiB}) ` +
                `cannot exceed app.uploadSessions.maxOpenBytesPerUserGiB (${resolved.maxOpenBytesPerUserGiB}).`
        );
    }
    app.uploadSessions = resolved;
}

/**
 * Whether upload sessions are deployed: `app.uploadSessions.enabled`, which getConfig() always resolves.
 * A config that skipped getConfig() (a unit-test harness) and has no value gets the default, on.
 */
export function isUploadSessionsEnabled(config: ConfigPublic): boolean {
    const value = (config.app as unknown as { uploadSessions?: { enabled?: unknown } })
        .uploadSessions?.enabled;
    return typeof value === "boolean" ? value : UPLOAD_SESSIONS_DEFAULTS.enabled;
}

/**
 * Whether audit log search is deployed: `app.auditLogging.search.enabled`, which getConfig() always
 * resolves. A config that skipped getConfig() (a unit-test harness) and has no value gets the same
 * default getConfig() applies: on, except off in aws-eusc.
 */
export function isAuditSearchEnabled(config: ConfigPublic): boolean {
    const value = (config.app as unknown as { auditLogging?: { search?: { enabled?: unknown } } })
        .auditLogging?.search?.enabled;
    return typeof value === "boolean" ? value : config.env?.partition !== "aws-eusc";
}

/**
 * Validate where a pipeline's HuggingFace token comes from: the literal `huggingFaceToken` or an
 * existing secret named by `huggingFaceTokenSecretArn`. Never both. When the pipeline needs a token
 * (`tokenRequired`), exactly one of the two must be set.
 */
export function validateHuggingFaceTokenSource(
    pipelineKey: string,
    cfg: { huggingFaceToken?: string; huggingFaceTokenSecretArn?: string },
    tokenRequired: boolean
): void {
    const hasLiteral =
        typeof cfg.huggingFaceToken === "string" && cfg.huggingFaceToken.trim() !== "";
    const arn =
        typeof cfg.huggingFaceTokenSecretArn === "string" // pragma: allowlist secret - constant, a type name, not a value
            ? cfg.huggingFaceTokenSecretArn.trim()
            : "";
    const hasArn = arn !== "";
    if (hasLiteral && hasArn) {
        throw new Error(
            `Configuration Error: ${pipelineKey} sets both huggingFaceToken and huggingFaceTokenSecretArn. ` +
                "Set exactly one: the token value itself, or the ARN of an existing Secrets Manager secret that holds it."
        );
    }
    if (hasArn && !HUGGING_FACE_TOKEN_SECRET_ARN_PATTERN.test(arn)) {
        throw new Error(
            `Configuration Error: ${pipelineKey}.huggingFaceTokenSecretArn must be the complete ARN of a Secrets Manager secret ` +
                "(arn:<partition>:secretsmanager:<region>:<account>:secret:<name>-<6 characters>)."
        );
    }
    if (tokenRequired && !hasLiteral && !hasArn) {
        throw new Error(
            `Configuration Error: ${pipelineKey} requires a HuggingFace token for model downloads. ` +
                "Set huggingFaceToken (the token value itself) or huggingFaceTokenSecretArn " +
                "(the ARN of an existing Secrets Manager secret that holds the token as plain text), not both."
        );
    }
    //The literal keeps working; the ARN is the recommended source. The literal is written into the code
    //asset of the custom resource that fills the secret (populateHuggingFaceTokenSecret.ts), so it is
    //readable through lambda:GetFunction and stays in the CDK assets bucket after a rotation.
    if (hasLiteral) {
        console.warn(
            `Configuration Warning: ${pipelineKey}.huggingFaceToken holds the HuggingFace token value. ` +
                "Deployment packages the value into a Lambda function's code to store it in Secrets Manager, so " +
                "anyone allowed lambda:GetFunction on that function can read it, and it stays in the CDK assets " +
                "bucket after you rotate it. Create a Secrets Manager secret that holds the token and set " +
                `${pipelineKey}.huggingFaceTokenSecretArn to its ARN instead (leave huggingFaceToken empty). ` +
                "The token value is still accepted, for example for a test deployment."
        );
    }
}

/**
 * Fills a pipeline block's `launchRate` (each field 0 when missing) and refuses a value that is not a whole
 * number from 0 to MAX_LAUNCH_RATE, or a key other than the two limits.
 */
export function normalizeLaunchRate(block: Record<string, unknown>, path: string): void {
    if (block.launchRate == undefined) {
        block.launchRate = { perAssetPerMinute: 0, perWorkflowPerMinute: 0 };
    }
    const rate = block.launchRate as Record<string, unknown>;
    if (typeof rate !== "object" || rate === null || Array.isArray(rate)) {
        throw new Error(
            `Configuration Error: ${path}.launchRate must be an object with perAssetPerMinute and ` +
                `perWorkflowPerMinute. Received: ${JSON.stringify(rate)}`
        );
    }
    for (const key of Object.keys(rate)) {
        if (key !== "perAssetPerMinute" && key !== "perWorkflowPerMinute") {
            throw new Error(
                `Configuration Error: ${path}.launchRate.${key} is not a launch limit. Use ` +
                    "perAssetPerMinute and perWorkflowPerMinute."
            );
        }
    }
    for (const key of ["perAssetPerMinute", "perWorkflowPerMinute"]) {
        if (rate[key] == undefined) {
            rate[key] = 0;
        }
        const value = rate[key];
        if (
            typeof value !== "number" ||
            !Number.isInteger(value) ||
            value < 0 ||
            value > MAX_LAUNCH_RATE
        ) {
            throw new Error(
                `Configuration Error: ${path}.launchRate.${key} must be a whole number from 0 ` +
                    `(unlimited) to ${MAX_LAUNCH_RATE}. Received: ${JSON.stringify(value)}`
            );
        }
    }
}

export function getConfig(app: cdk.App): Config {
    // CDK context `configFile` names the file (`-c configFile=config.staging.json`); default config.json.
    const configFilePath = resolveConfigFilePath(app.node.tryGetContext(CONFIG_FILE_CONTEXT_KEY));
    let file: string;
    try {
        file = readFileSync(configFilePath, {
            encoding: "utf8",
            flag: "r",
        });
    } catch (error) {
        const reason = (error as Error).message;
        throw new Error(
            `Configuration Error: cannot read the configuration file ${configFilePath} (${reason}). ` +
                `Set CDK context \`${CONFIG_FILE_CONTEXT_KEY}\` to a file in infra/config/ or to an ` +
                `absolute path, for example \`-c ${CONFIG_FILE_CONTEXT_KEY}=${DEFAULT_CONFIG_FILE_NAME}\`.`
        );
    }

    let configPublic: ConfigPublic;
    try {
        configPublic = JSON.parse(file);
    } catch (error) {
        throw new Error(
            `Configuration Error: the configuration file ${configFilePath} is not valid JSON ` +
                `(${(error as Error).message}).`
        );
    }
    //Configuration keys of the two retired pipelines that app.pipelines.useSystemGenAiMetadata replaces.
    //A block under either key whose `enabled` is exactly `true` fails validation, because no stack
    //deploys the pipeline it asks for. A block that is not enabled (false, missing, or any other
    //value) is left untouched and never read, so a config.json that still carries the blocks
    //disabled deploys as it is. An absent key needs nothing.
    const retiredPipelineKeys = [
        "useGenAiMetadata3dLabeling",
        "useConversionCadMeshMetadataExtraction",
    ];
    const rawPipelines = (configPublic.app?.pipelines ?? {}) as unknown as Record<string, unknown>;
    for (const key of retiredPipelineKeys) {
        const block = rawPipelines[key] as { enabled?: unknown } | null | undefined;
        if (block?.enabled === true) {
            throw new Error(
                `Configuration Error: app.pipelines.${key} is enabled, and it is not a supported ` +
                    "configuration option: the pipeline it configured is replaced by " +
                    `app.pipelines.useSystemGenAiMetadata. Set app.pipelines.${key}.enabled to false ` +
                    "or remove the block, and follow deployment/update-the-solution.md#v26-to-v27."
            );
        }
    }
    //GR00T N1.5 fine-tuning (app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_5_3B) is replaced by GR00T N1.7
    //(gr00tN1_7_3B) in v2.8.0. While app.pipelines.useNvidiaGr00t.enabled is exactly `true`, an N1.5 block whose
    //`enabled` is exactly `true` fails validation, because no stack deploys N1.5 any more. Otherwise the block deploys
    //nothing: it is removed here and never read, so a config.json that still carries it deploys as it is.
    const rawGr00t = rawPipelines.useNvidiaGr00t as
        | { enabled?: unknown; modelsFinetune?: Record<string, unknown> }
        | null
        | undefined;
    const rawGr00tModels = rawGr00t?.modelsFinetune;
    if (rawGr00tModels && typeof rawGr00tModels === "object") {
        const retiredGr00t = rawGr00tModels[RETIRED_GR00T_MODEL_KEY] as
            | { enabled?: unknown }
            | null
            | undefined;
        if (rawGr00t?.enabled === true && retiredGr00t?.enabled === true) {
            throw new Error(GR00T_N1_5_REMOVED_ERROR);
        }
        delete rawGr00tModels[RETIRED_GR00T_MODEL_KEY];
    }
    const config: Config = <Config>configPublic;

    //Debugging Variables
    config.dockerDefaultPlatform = <string>process.env.DOCKER_DEFAULT_PLATFORM;
    config.enableCdkNag = true;

    console.log("Configuration File: ", configFilePath);
    console.log("Python Version: ", LAMBDA_PYTHON_RUNTIME.name);
    console.log("Node Version: ", LAMBDA_NODE_RUNTIME.name);

    //Main Variables (Parameter fall-back chain: context -> config file -> environment variables -> other fallback)
    config.env.account = <string>(
        (app.node.tryGetContext("account") || config.env.account || process.env.CDK_DEFAULT_ACCOUNT)
    );
    config.env.region = <string>(
        (app.node.tryGetContext("region") ||
            config.env.region ||
            process.env.CDK_DEFAULT_REGION ||
            process.env.REGION ||
            "us-east-1")
    );
    config.env.partition = region_info.RegionInfo.get(config.env.region).partition!;

    // Required: it forms part of every stack name. CDK context `stack-name` and the STACK_NAME
    // environment variable override the config.json value.
    const baseStackName =
        app.node.tryGetContext("stack-name") || config.app.baseStackName || process.env.STACK_NAME;
    if (!baseStackName) {
        throw new Error(
            "Configuration Error: app.baseStackName is required (CDK context `stack-name` or the " +
                "STACK_NAME environment variable may supply it). It forms part of every stack name."
        );
    }
    config.app.baseStackName = baseStackName + "-" + config.env.region;

    config.app.adminEmailAddress = <string>(
        (app.node.tryGetContext("adminEmailAddress") ||
            process.env.ADMIN_EMAIL_ADDRESS ||
            config.app.adminEmailAddress)
    );
    config.app.adminUserId = <string>(app.node.tryGetContext("adminUserId") ||
        app.node.tryGetContext("adminEmailAddress") || //user email in this case for ENV backwards compatibility
        process.env.ADMIN_USER_ID ||
        process.env.ADMIN_EMAIL_ADDRESS || //user email in this case for ENV backwards compatibility
        config.app.adminUserId);

    config.app.authProvider.useCognito.credTokenTimeoutSeconds = <number>(
        (app.node.tryGetContext("credTokenTimeoutSeconds") ||
            config.app.authProvider.useCognito.credTokenTimeoutSeconds ||
            process.env.CRED_TOKEN_TIMEOUT_SECONDS ||
            3600)
    );

    // The Amazon Cognito web app client, which exists only with Amazon Cognito enabled, takes this
    // value as its ID and access token lifetime (cognito-web-native-construct.ts). Amazon Cognito
    // accepts 5 minutes to 1 day, and the CDK UserPoolClient sets the lifetimes in minutes, so it also
    // needs a whole number of minutes. It reads the value as a number, as Number() does (so "3600 "
    // and "3.6e3" are 3600), and any other value stops the synthesis at that client.
    const credTokenTimeout = config.app.authProvider.useCognito.credTokenTimeoutSeconds;
    const credTokenSeconds = Number(credTokenTimeout);
    if (
        config.app.authProvider.useCognito.enabled &&
        (!Number.isInteger(credTokenSeconds) ||
            credTokenSeconds < COGNITO_TOKEN_MIN_VALIDITY_SECONDS ||
            credTokenSeconds > COGNITO_TOKEN_MAX_VALIDITY_SECONDS ||
            credTokenSeconds % 60 !== 0)
    ) {
        console.warn(
            `Configuration Warning: app.authProvider.useCognito.credTokenTimeoutSeconds should be a whole ` +
                `number of minutes, in seconds, from ${COGNITO_TOKEN_MIN_VALIDITY_SECONDS} to ` +
                `${COGNITO_TOKEN_MAX_VALIDITY_SECONDS}: 5 minutes to 1 day (the Amazon Cognito limit), in ` +
                `whole minutes (the VAMS web app client sets the lifetimes in minutes). ` +
                `Got: '${String(credTokenTimeout)}'. ` +
                `With this value the synthesis stops at the web app client.`
        );
    }

    config.app.authProvider.presignedUrlTimeoutSeconds = <number>(
        (app.node.tryGetContext("presignedUrlTimeoutSeconds") ||
            config.app.authProvider.presignedUrlTimeoutSeconds ||
            process.env.PRESIGNED_URL_TIMEOUT_SECONDS ||
            86400)
    );

    // The asset handlers sign presigned URLs with this value as ExpiresIn, most of them through
    // Python int(), so only a plain decimal whole number from 1 to 7 days signs a usable URL.
    const presignedUrlTimeout = String(config.app.authProvider.presignedUrlTimeoutSeconds);
    if (
        !/^\d+$/.test(presignedUrlTimeout) ||
        Number(presignedUrlTimeout) < 1 ||
        Number(presignedUrlTimeout) > PRESIGNED_URL_MAX_TIMEOUT_SECONDS
    ) {
        console.warn(
            `Configuration Warning: app.authProvider.presignedUrlTimeoutSeconds should be a whole number of ` +
                `seconds between 1 and ${PRESIGNED_URL_MAX_TIMEOUT_SECONDS} (7 days, the longest an Amazon S3 ` +
                `presigned URL can be signed for). Got: '${presignedUrlTimeout}'. With this value the asset ` +
                `download, stream, upload and export requests that return a presigned URL fail.`
        );
    }

    config.app.useFips = resolveConfigBool(
        "useFips",
        app.node.tryGetContext("useFips"),
        config.app.useFips,
        process.env.AWS_USE_FIPS_ENDPOINT
    );
    config.app.useWaf = resolveConfigBool(
        "useWaf",
        app.node.tryGetContext("useWaf"),
        config.app.useWaf,
        process.env.AWS_USE_WAF
    );
    config.env.loadContextIgnoreVPCStacks = resolveConfigBool(
        "loadContextIgnoreVPCStacks",
        app.node.tryGetContext("loadContextIgnoreVPCStacks"),
        config.env.loadContextIgnoreVPCStacks
    );

    config.app.openSearch.reindexOnCdkDeploy = resolveConfigBool(
        "reindexOnCdkDeploy",
        app.node.tryGetContext("reindexOnCdkDeploy"),
        config.app.openSearch.reindexOnCdkDeploy
    );

    config.app.openSearch.useServerless.deployDeferredIndexSchema = resolveConfigBool(
        "deployDeferredIndexSchema",
        app.node.tryGetContext("deployDeferredIndexSchema"),
        config.app.openSearch.useServerless.deployDeferredIndexSchema
    );

    //OpenSearch Variables - Dual Index Configuration
    config.openSearchAssetIndexName = "vams-assets-v3";
    config.openSearchFileIndexName = "vams-files-v3";
    config.openSearchAssetIndexNameSSMParam =
        "/" + [config.name + "-" + config.app.baseStackName, "aos", "assetIndexName"].join("/");
    config.openSearchFileIndexNameSSMParam =
        "/" + [config.name + "-" + config.app.baseStackName, "aos", "fileIndexName"].join("/");
    config.openSearchDomainEndpointSSMParam =
        "/" + [config.name + "-" + config.app.baseStackName, "aos", "endPoint"].join("/");

    //Resource name distribution prefix (tables, non-asset buckets, audit log groups)
    config.resourceNamesSSMParamPrefix =
        "/" + [config.name + "-" + config.app.baseStackName, "resourceNames"].join("/");

    //Location Service Variables
    config.locationServiceApiKeyArnSSMParam =
        "/" + [config.name + "-" + config.app.baseStackName, "location", "apiKeyArn"].join("/");

    //Website URL Param Variables
    config.webUrlDeploymentSSMParam =
        "/" + [config.name + "-" + config.app.baseStackName, "web", "deployedUrl"].join("/");

    //Fill in some basic values to false if blank
    //Note: usually added for backwards compatabibility of an old config file that hasn't had the newest elements added
    if (config.app.openSearch.useServerless.enabled == undefined) {
        config.app.openSearch.useServerless.enabled = false;
    }

    //Generation of the OpenSearch Serverless collection group: true uses NEXTGEN (supports scale-to-zero),
    //false uses CLASSIC. Defaults to NEXTGEN for commercial partitions and CLASSIC for GovCloud/EU Sovereign
    //Cloud, where the next-generation generation is not yet available.
    if (config.app.openSearch.useServerless.nextGen == undefined) {
        config.app.openSearch.useServerless.nextGen = !(config.app.govCloud.enabled === true);
    }

    //Whether the Serverless collection accepts public network access. Defaults to true; set to false to
    //place the collection behind a VPC endpoint (recommended for production).
    if (config.app.openSearch.useServerless.allowPublic == undefined) {
        config.app.openSearch.useServerless.allowPublic = true;
    }

    //Whether the collection group uses standby replicas for cross-AZ redundancy. NEXTGEN collection groups
    //require standby replicas, so this defaults to the value of nextGen (enabled for NEXTGEN, disabled for
    //CLASSIC, where it favors lower cost and can be enabled for production high availability).
    if (config.app.openSearch.useServerless.enableStandbyReplicas == undefined) {
        config.app.openSearch.useServerless.enableStandbyReplicas =
            config.app.openSearch.useServerless.nextGen;
    }

    //OCU capacity bounds for the collection group. Allowed OCU values are 0, 2, 4, 8, 16, or any multiple of
    //16. minIndexing/minSearch default to 2; maxIndexing/maxSearch default to 16.
    if (config.app.openSearch.useServerless.minIndexingOcu == undefined) {
        config.app.openSearch.useServerless.minIndexingOcu = 2;
    }
    if (config.app.openSearch.useServerless.maxIndexingOcu == undefined) {
        config.app.openSearch.useServerless.maxIndexingOcu = 16;
    }
    if (config.app.openSearch.useServerless.minSearchOcu == undefined) {
        config.app.openSearch.useServerless.minSearchOcu = 2;
    }
    if (config.app.openSearch.useServerless.maxSearchOcu == undefined) {
        config.app.openSearch.useServerless.maxSearchOcu = 16;
    }

    //When a private next-gen deployment was made with addVpcEndpoints=false, VAMS deferred creating the index
    //schema (the collection was not reachable). After the operator manually creates the VPC endpoint and
    //network policy, set this to true for one deployment to run the schema-deploy and create the indexes; then
    //set it back to false. Ignored when the endpoint is created by VAMS (addVpcEndpoints=true).
    if (config.app.openSearch.useServerless.deployDeferredIndexSchema == undefined) {
        config.app.openSearch.useServerless.deployDeferredIndexSchema = false;
    }

    if (config.app.openSearch.useProvisioned.enabled == undefined) {
        config.app.openSearch.useProvisioned.enabled = false;
    }

    //Number of Availability Zones the provisioned OpenSearch domain (and its VPC subnets) spread across.
    //Defaults to 2; set to 3 for a 3-AZ domain, or keep 2 for regions/partitions that expose only 2 AZs (e.g. EU Sovereign Cloud).
    if (config.app.openSearch.useProvisioned.availabilityZoneCount == undefined) {
        config.app.openSearch.useProvisioned.availabilityZoneCount = 2;
    }

    //Number of primary shards per provisioned OpenSearch index. Defaults to 1. Increase for large indexes (roughly >60 GB / ~3M asset or file records). Changing this
    //requires re-creating the index (disable/re-enable OpenSearch, then reindex).
    if (config.app.openSearch.useProvisioned.numberOfShards == undefined) {
        config.app.openSearch.useProvisioned.numberOfShards = 1;
    }

    if (config.app.openSearch.reindexOnCdkDeploy == undefined) {
        config.app.openSearch.reindexOnCdkDeploy = false;
    }

    if (config.app.pipelines.useSplatToolbox.enabled == undefined) {
        config.app.pipelines.useSplatToolbox.enabled = false;
    }

    if (config.app.pipelines.useSplatToolbox.useCodeBuild == undefined) {
        config.app.pipelines.useSplatToolbox.useCodeBuild = false;
    }

    if (config.app.pipelines.usePreviewPcPotreeViewer.enabled == undefined) {
        config.app.pipelines.usePreviewPcPotreeViewer.enabled = false;
    }

    if (config.app.pipelines.useRapidPipeline.useEcs.enabled == undefined) {
        config.app.pipelines.useRapidPipeline.useEcs.enabled = false;
    }

    if (config.app.pipelines.useRapidPipeline.useEks.enabled == undefined) {
        config.app.pipelines.useRapidPipeline.useEks.enabled = false;
    }

    if (config.app.pipelines.useModelOps.enabled == undefined) {
        config.app.pipelines.useModelOps.enabled = false;
    }

    if (config.app.pipelines.useIsaacLabTraining == undefined) {
        config.app.pipelines.useIsaacLabTraining = {
            enabled: false,
            acceptNvidiaEula: false,
            useCodeBuild: false,
            autoRegisterWithVAMS: true,
            keepWarmInstance: false,
            instanceTypes: defaultIsaacLabInstanceTypes(config.env),
        };
    }

    if (config.app.pipelines.useIsaacLabTraining.enabled == undefined) {
        config.app.pipelines.useIsaacLabTraining.enabled = false;
    }

    if (config.app.pipelines.useIsaacLabTraining.useCodeBuild == undefined) {
        config.app.pipelines.useIsaacLabTraining.useCodeBuild = false;
    }

    if (config.app.pipelines.useIsaacLabTraining.keepWarmInstance == undefined) {
        config.app.pipelines.useIsaacLabTraining.keepWarmInstance = false;
    }

    if (config.app.pipelines.useIsaacLabTraining.instanceTypes == undefined) {
        config.app.pipelines.useIsaacLabTraining.instanceTypes = defaultIsaacLabInstanceTypes(
            config.env,
            config.app.pipelines.useIsaacLabTraining.enabled
                ? {
                      environment:
                          "The Isaac Lab compute environment (app.pipelines.useIsaacLabTraining.instanceTypes is not set)",
                      block: "app.pipelines.useIsaacLabTraining",
                      key: "app.pipelines.useIsaacLabTraining.instanceTypes",
                  }
                : undefined
        );
    }

    // Every instance type must be able to run the job: Batch otherwise accepts the compute
    // environment and leaves the job RUNNABLE without an error.
    if (config.app.pipelines.useIsaacLabTraining.enabled) {
        validateIsaacLabInstanceTypes(
            config.app.pipelines.useIsaacLabTraining.instanceTypes,
            "app.pipelines.useIsaacLabTraining.instanceTypes"
        );
    }

    // Validate NVIDIA EULA acceptance when Isaac Lab Training is enabled
    if (
        config.app.pipelines.useIsaacLabTraining.enabled &&
        !config.app.pipelines.useIsaacLabTraining.acceptNvidiaEula
    ) {
        throw new Error(
            "Configuration Error: Isaac Lab Training requires accepting the NVIDIA EULA. " +
                "Please review the NVIDIA Software License Agreement at " +
                "https://docs.nvidia.com/ngc/gpu-cloud/ngc-catalog-user-guide/index.html#ngc-software-license " +
                "and set 'useIsaacLabTraining.acceptNvidiaEula' to true in your config.json."
        );
    }

    if (config.app.pipelines.usePreview3dThumbnail == undefined) {
        config.app.pipelines.usePreview3dThumbnail = {
            enabled: false,
            autoRegisterWithVAMS: false,
            autoRegisterAutoTriggerOnFileUpload: false,
            computeTiers: {
                standard: { ...PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS.standard },
                large: { ...PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS.large },
            },
            largeTierThresholdGiB: PREVIEW_3D_THUMBNAIL_DEFAULT_LARGE_TIER_THRESHOLD_GIB,
        };
    }
    if (config.app.pipelines.usePreview3dThumbnail.enabled == undefined) {
        config.app.pipelines.usePreview3dThumbnail.enabled = false;
    }
    if (config.app.pipelines.usePreview3dThumbnail.computeTiers == undefined) {
        config.app.pipelines.usePreview3dThumbnail.computeTiers = {
            standard: { ...PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS.standard },
            large: { ...PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS.large },
        };
    }
    for (const tier of ["standard", "large"] as const) {
        const tiers = config.app.pipelines.usePreview3dThumbnail.computeTiers;
        tiers[tier] = { ...PREVIEW_3D_THUMBNAIL_DEFAULT_COMPUTE_TIERS[tier], ...tiers[tier] };
    }
    if (config.app.pipelines.usePreview3dThumbnail.largeTierThresholdGiB == undefined) {
        config.app.pipelines.usePreview3dThumbnail.largeTierThresholdGiB =
            PREVIEW_3D_THUMBNAIL_DEFAULT_LARGE_TIER_THRESHOLD_GIB;
    }

    // Media previews (images, TGA/TIFF and video) share the 3D preview thumbnail container, Batch queue
    // and state machine, which deploy when either usePreview3dThumbnail or useMediaPreviews is enabled;
    // each flag only chooses which workflow is registered. A missing block or key is off, so an upgraded
    // deployment keeps its behaviour. Each key must be a boolean, and the trigger and the downscale
    // option need the block enabled. The feature is unreleased, so the nested key it briefly had under
    // usePreview3dThumbnail is refused rather than read.
    if ((config.app.pipelines.usePreview3dThumbnail as any).mediaPreviews !== undefined) {
        throw new Error(
            "Configuration Error: pipelines.usePreview3dThumbnail.mediaPreviews has been renamed to " +
                "pipelines.useMediaPreviews (a sibling of usePreview3dThumbnail with the same keys). " +
                "Move the block and delete the old key."
        );
    }
    if (config.app.pipelines.useMediaPreviews == undefined) {
        config.app.pipelines.useMediaPreviews = { ...PREVIEW_MEDIA_PREVIEWS_DEFAULTS };
    }
    {
        const media = config.app.pipelines.useMediaPreviews as unknown as Record<string, unknown>;
        if (typeof media !== "object" || media === null || Array.isArray(media)) {
            throw new Error(
                "Configuration Error: pipelines.useMediaPreviews must be an object. " +
                    `Received: ${JSON.stringify(media)}`
            );
        }
        for (const key of Object.keys(PREVIEW_MEDIA_PREVIEWS_DEFAULTS)) {
            if (media[key] == undefined) {
                media[key] = false;
            } else if (typeof media[key] !== "boolean") {
                throw new Error(
                    `Configuration Error: pipelines.useMediaPreviews.${key} must be true or ` +
                        `false. Received: ${JSON.stringify(media[key])}`
                );
            }
        }
        for (const key of [
            "autoRegisterAutoTriggerOnFileUpload",
            "downscaleSelfPreviewableImages",
        ]) {
            if (media[key] === true && media.enabled !== true) {
                throw new Error(
                    `Configuration Error: pipelines.useMediaPreviews.${key} requires ` +
                        "pipelines.useMediaPreviews.enabled to be true. Set " +
                        `useMediaPreviews.enabled to true, or set ${key} to false.`
                );
            }
        }
    }

    // 3D preview thumbnail compute tiers. Each tier's vCPU and memory are the resource overrides of its
    // Batch state, and AWS Batch checks an override against the Fargate task sizes only when a job is
    // submitted -- so an unsupported large-tier pair deploys and then fails every run routed to it.
    // The compute tiers apply when the container deploys for either flag; a media-only deployment
    // takes them from usePreview3dThumbnail (defaults when it names none).
    if (
        config.app.pipelines.usePreview3dThumbnail.enabled ||
        config.app.pipelines.useMediaPreviews.enabled
    ) {
        const thumbnail = config.app.pipelines.usePreview3dThumbnail;
        for (const tier of ["standard", "large"] as const) {
            const { vcpu, memoryGiB } = thumbnail.computeTiers[tier];
            if (!isFargateCpuMemory(vcpu, memoryGiB)) {
                const memoryChoices = FARGATE_MEMORY_MIB_BY_VCPU.get(vcpu as number);
                throw new Error(
                    `Configuration Error: pipelines.usePreview3dThumbnail.computeTiers.${tier} ` +
                        `(vcpu ${JSON.stringify(vcpu)}, memoryGiB ${JSON.stringify(memoryGiB)}) ` +
                        `is not an AWS Fargate task size. ` +
                        (memoryChoices
                            ? `With ${vcpu} vCPU, memoryGiB must be one of ` +
                              `${memoryChoices.map((mib) => mib / 1024).join(", ")}.`
                            : `vcpu must be one of ` +
                              `${Array.from(FARGATE_MEMORY_MIB_BY_VCPU.keys()).join(", ")}.`)
                );
            }
        }
        const threshold = thumbnail.largeTierThresholdGiB;
        if (typeof threshold !== "number" || !Number.isFinite(threshold) || threshold <= 0) {
            throw new Error(
                "Configuration Error: pipelines.usePreview3dThumbnail.largeTierThresholdGiB must be " +
                    `a positive number of GiB. Received: ${JSON.stringify(threshold)}`
            );
        }
    }

    if (config.app.pipelines.useSystemGenAiMetadata == undefined) {
        config.app.pipelines.useSystemGenAiMetadata = {
            enabled: false,
            autoRegisterWithVAMS: true,
            autoRegisterAutoTriggerOnFileUpload: true,
            useFargateRenderer: false,
            useGenAiAnalysis: true,
            bedrockModels: {
                analysisModelId: "",
                textModelId: "",
                analysisModelSupportsImages: true,
                embeddingModelId: VECTOR_SEARCH_DEFAULT_EMBEDDING_MODEL_ID,
                embeddingDimensions: VECTOR_SEARCH_DEFAULT_EMBEDDING_DIMENSIONS,
                inference: {
                    maxTokens: SYSTEM_GENAI_DEFAULT_MAX_TOKENS,
                    temperature: SYSTEM_GENAI_DEFAULT_TEMPERATURE,
                },
            },
            lambdaLimits: {
                maxInputFileSizeMb: SYSTEM_GENAI_DEFAULT_MAX_INPUT_FILE_SIZE_MB,
                maxPointCloudPoints: SYSTEM_GENAI_DEFAULT_MAX_POINT_CLOUD_POINTS,
            },
            bedrockGuardrail: {
                guardrailIdentifier: "",
                guardrailVersion: "",
                create: { enabled: true, promptAttackInputStrength: "LOW", piiFilter: "anonymize" },
            },
        };
    }
    if (config.app.pipelines.useSystemGenAiMetadata.enabled == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.enabled = false;
    }
    // Launch limits of the shipped workflows these three blocks register (3D preview, media preview and
    // GenAI metadata): unlimited unless a block sets them.
    normalizeLaunchRate(
        config.app.pipelines.usePreview3dThumbnail as unknown as Record<string, unknown>,
        "pipelines.usePreview3dThumbnail"
    );
    normalizeLaunchRate(
        config.app.pipelines.useMediaPreviews as unknown as Record<string, unknown>,
        "pipelines.useMediaPreviews"
    );
    normalizeLaunchRate(
        config.app.pipelines.useSystemGenAiMetadata as unknown as Record<string, unknown>,
        "pipelines.useSystemGenAiMetadata"
    );
    if (config.app.pipelines.useSystemGenAiMetadata.useFargateRenderer == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.useFargateRenderer = false;
    }
    //The Bedrock analysis is a layer on top of the extraction, so the pipeline runs without it: with
    //useGenAiAnalysis false every file still gets its extracted attributes, the typed ext_* promotion
    //and the location, and no Converse call is made.
    if (config.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis = true;
    }
    //Every Bedrock model the pipeline and the vector index use is named in one block, so a model is
    //upgraded or swapped in one place.
    {
        const pipeline = config.app.pipelines.useSystemGenAiMetadata as Record<string, any>;
        if (pipeline.bedrockModels == undefined) {
            pipeline.bedrockModels = {};
        }
        const models = pipeline.bedrockModels as Record<string, any>;
        if (models.analysisModelId == undefined) {
            models.analysisModelId = "";
        }
        if (models.embeddingModelId == undefined) {
            models.embeddingModelId = VECTOR_SEARCH_DEFAULT_EMBEDDING_MODEL_ID;
        }
        if (models.embeddingDimensions == undefined) {
            models.embeddingDimensions = VECTOR_SEARCH_DEFAULT_EMBEDDING_DIMENSIONS;
        }
        //The text model answers the text-only requests; unset, those requests go to the analysis model.
        //A null is the ConfigBuilder's cleared text field.
        if (models.textModelId == undefined) {
            models.textModelId = "";
        }
        if (models.analysisModelSupportsImages == undefined) {
            models.analysisModelSupportsImages = true;
        }
        if (models.inference == undefined) {
            models.inference = {};
        }
        if (models.inference.maxTokens == undefined) {
            models.inference.maxTokens = SYSTEM_GENAI_DEFAULT_MAX_TOKENS;
        }
        //null is the operator's "send no temperature", so only an absent key takes a default: none
        //(null) when the analysis or text model refuses the parameter, 0.2 otherwise.
        if (models.inference.temperature === undefined) {
            models.inference.temperature =
                bedrockModelRejectsTemperature(models.analysisModelId) ||
                bedrockModelRejectsTemperature(models.textModelId)
                    ? null
                    : SYSTEM_GENAI_DEFAULT_TEMPERATURE;
        }
    }
    if (config.app.pipelines.useSystemGenAiMetadata.lambdaLimits == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.lambdaLimits = {
            maxInputFileSizeMb: SYSTEM_GENAI_DEFAULT_MAX_INPUT_FILE_SIZE_MB,
            maxPointCloudPoints: SYSTEM_GENAI_DEFAULT_MAX_POINT_CLOUD_POINTS,
        };
    }
    if (config.app.pipelines.useSystemGenAiMetadata.lambdaLimits.maxInputFileSizeMb == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.lambdaLimits.maxInputFileSizeMb =
            SYSTEM_GENAI_DEFAULT_MAX_INPUT_FILE_SIZE_MB;
    }
    if (config.app.pipelines.useSystemGenAiMetadata.lambdaLimits.maxPointCloudPoints == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.lambdaLimits.maxPointCloudPoints =
            SYSTEM_GENAI_DEFAULT_MAX_POINT_CLOUD_POINTS;
    }
    //The Amazon Bedrock guardrail applied to every analysis prompt: either the one the deployment
    //creates (bedrockGuardrail.create) or an operator-owned one named by guardrailIdentifier and
    //guardrailVersion. Both fields of the pair name one guardrail, so a half-set pair is a configuration
    //mistake in either pipeline state.
    if (config.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail == undefined) {
        config.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail = {
            guardrailIdentifier: "",
            guardrailVersion: "",
            create: { enabled: true, promptAttackInputStrength: "LOW", piiFilter: "anonymize" },
        };
    }
    config.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier ??= "";
    config.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion ??= "";
    {
        const guardrail = config.app.pipelines.useSystemGenAiMetadata.bedrockGuardrail;
        const identifierSet = String(guardrail.guardrailIdentifier).trim() !== "";
        const versionSet = String(guardrail.guardrailVersion).trim() !== "";
        if (identifierSet !== versionSet) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail requires both " +
                    "guardrailIdentifier and guardrailVersion, or neither. Received: " +
                    JSON.stringify({
                        guardrailIdentifier: guardrail.guardrailIdentifier,
                        guardrailVersion: guardrail.guardrailVersion,
                    })
            );
        }
        //The identifier is the 12-character guardrail id, not its ARN: the IAM grant composes the ARN
        //from it (Service("BEDROCK").ARN("guardrail", id)), so an ARN here yields a malformed resource
        //and every analysis call is denied. The version is "DRAFT" or a published version number, as
        //Bedrock's ApplyGuardrail contract defines them.
        if (
            identifierSet &&
            !SYSTEM_GENAI_GUARDRAIL_IDENTIFIER_PATTERN.test(guardrail.guardrailIdentifier)
        ) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailIdentifier " +
                    `must be the guardrail's 12-character id (lowercase letters and digits, for example ` +
                    `"kb4v3hkqvi6f"), not its ARN or name. Received: ${JSON.stringify(
                        guardrail.guardrailIdentifier
                    )}`
            );
        }
        if (
            versionSet &&
            !SYSTEM_GENAI_GUARDRAIL_VERSION_PATTERN.test(guardrail.guardrailVersion)
        ) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail.guardrailVersion " +
                    `must be "DRAFT" or a published version number (for example "1"). Received: ` +
                    JSON.stringify(guardrail.guardrailVersion)
            );
        }
        //The guardrail the deployment creates: a PROMPT_ATTACK input filter at the configured strength
        //(output NONE) and, unless piiFilter is "off", sensitive-information filters that anonymize or
        //block PII and credentials in the prompt. Created by default; a configuration written before
        //the block existed that already names an operator-owned guardrail keeps that guardrail, so
        //an absent create.enabled follows the pair rather than replacing it.
        if (guardrail.create == undefined) {
            guardrail.create = {
                enabled: !identifierSet,
                promptAttackInputStrength: "LOW",
                piiFilter: "anonymize",
            };
        }
        guardrail.create.enabled ??= !identifierSet;
        guardrail.create.promptAttackInputStrength ??= "LOW";
        guardrail.create.piiFilter ??= "anonymize";
        if (
            !SYSTEM_GENAI_GUARDRAIL_PROMPT_ATTACK_STRENGTHS.includes(
                guardrail.create.promptAttackInputStrength
            )
        ) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.promptAttackInputStrength " +
                    `must be one of ${JSON.stringify(
                        SYSTEM_GENAI_GUARDRAIL_PROMPT_ATTACK_STRENGTHS
                    )}. Received: ${JSON.stringify(guardrail.create.promptAttackInputStrength)}`
            );
        }
        if (!SYSTEM_GENAI_GUARDRAIL_PII_FILTERS.includes(guardrail.create.piiFilter)) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.piiFilter " +
                    `must be one of ${JSON.stringify(
                        SYSTEM_GENAI_GUARDRAIL_PII_FILTERS
                    )}. Received: ${JSON.stringify(guardrail.create.piiFilter)}`
            );
        }
        //One guardrail per deployment: the created one or the operator's, never both, since the
        //analysis functions carry a single guardrail identifier.
        if (guardrail.create.enabled && identifierSet) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail.create.enabled is " +
                    "true while guardrailIdentifier names an operator-owned guardrail. Set create.enabled " +
                    "to false to use the operator-owned guardrail, or clear guardrailIdentifier and " +
                    "guardrailVersion to use the guardrail the deployment creates."
            );
        }
    }

    //Natural-language file search over the embeddings the system GenAI metadata pipeline produces.
    //Keyed on that pipeline, the restricted-partition flag and the partition allow-list: a config.json
    //without the block (or without its enabled) follows the pipeline outside GovCloud/EU Sovereign, and stays
    //off inside them and in any partition that is not in VECTOR_SEARCH_PARTITIONS (#2364).
    //It turns on only when every setting the vector checks below require is on, as the register flags
    //resolve further down (an absent autoRegisterWithVAMS registers, an absent upload trigger is
    //disarmed); otherwise it resolves to disabled with the warning that names the settings to add,
    //rather than failing on a setting the operator never wrote.
    const vectorSearchEnabledWasUnset =
        config.app.vectorSearch == undefined || config.app.vectorSearch.enabled == undefined;
    const systemPipelineForVector = config.app.pipelines.useSystemGenAiMetadata;
    const vectorSearchDefaultEnabled =
        systemPipelineForVector.enabled === true &&
        (systemPipelineForVector.autoRegisterWithVAMS == undefined ||
            systemPipelineForVector.autoRegisterWithVAMS === true) &&
        systemPipelineForVector.autoRegisterAutoTriggerOnFileUpload === true &&
        !(config.app.govCloud.enabled === true) &&
        VECTOR_SEARCH_PARTITIONS.includes(config.env.partition);
    if (config.app.vectorSearch == undefined) {
        config.app.vectorSearch = {
            enabled: vectorSearchDefaultEnabled,
            indexingConcurrency: VECTOR_SEARCH_DEFAULT_INDEXING_CONCURRENCY,
            reindexOnCdkDeploy: false,
        };
    }
    if (config.app.vectorSearch.enabled == undefined) {
        config.app.vectorSearch.enabled = vectorSearchDefaultEnabled;
    }
    if (config.app.vectorSearch.indexingConcurrency == undefined) {
        config.app.vectorSearch.indexingConcurrency = VECTOR_SEARCH_DEFAULT_INDEXING_CONCURRENCY;
    }
    // Same deploy-time override shape as the OpenSearch flag, under its own context key because the
    // two reindexers rebuild different stores and an operator may want only one of them.
    config.app.vectorSearch.reindexOnCdkDeploy = resolveConfigBool(
        "vectorReindexOnCdkDeploy",
        app.node.tryGetContext("vectorReindexOnCdkDeploy"),
        config.app.vectorSearch.reindexOnCdkDeploy ?? false
    );
    if (
        vectorSearchEnabledWasUnset &&
        !config.app.vectorSearch.enabled &&
        config.env.partition === "aws"
    ) {
        console.warn(
            "Configuration Warning: app.vectorSearch is not set and resolves to disabled. " +
                "Natural-language file search is available in this partition; to enable it add " +
                '"vectorSearch": { "enabled": true, "indexingConcurrency": 5 } under "app", name the ' +
                "embedding model in app.pipelines.useSystemGenAiMetadata.bedrockModels " +
                '(embeddingModelId "amazon.titan-embed-text-v2:0", embeddingDimensions 1024), and set ' +
                "app.pipelines.useSystemGenAiMetadata.enabled, autoRegisterWithVAMS and " +
                "autoRegisterAutoTriggerOnFileUpload to true (the pipeline produces the embeddings)."
        );
    }
    config.vectorIndexName = deriveVectorIndexName(
        config.app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId,
        config.app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions
    );

    //Every Amazon Bedrock call the system GenAI metadata pipeline makes carries a guardrail with a
    //prompt-attack input filter: the analysis Converse calls (file content, rendered views, operator
    //vocabulary) when the GenAI layer is on, and the ApplyGuardrail screen of the text it embeds when
    //vector search is on. A configuration that makes either call with no guardrail, neither created nor
    //named, is refused in every partition; there is no opt-out. Checked after the vector search backfill
    //because an unset vectorSearch.enabled follows the pipeline.
    {
        const pipeline = config.app.pipelines.useSystemGenAiMetadata;
        const guardrail = pipeline.bedrockGuardrail;
        const guardrailSet =
            guardrail.create?.enabled === true ||
            String(guardrail.guardrailIdentifier ?? "").trim() !== "";
        // Both calls are the pipeline's; vector search on with the pipeline off fails on its own rule below.
        const analysisOn = pipeline.enabled === true && pipeline.useGenAiAnalysis === true;
        const vectorOn = pipeline.enabled === true && config.app.vectorSearch.enabled === true;
        if ((analysisOn || vectorOn) && !guardrailSet) {
            const callers = [
                analysisOn ? "the GenAI analysis (useSystemGenAiMetadata.useGenAiAnalysis)" : "",
                vectorOn ? "vector search (app.vectorSearch.enabled)" : "",
            ].filter((caller) => caller !== "");
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockGuardrail creates no " +
                    `guardrail and names none, while ${callers.join(
                        " and "
                    )} sends file content to Amazon Bedrock. ` +
                    "Set bedrockGuardrail.create.enabled to true, or create a guardrail with a " +
                    "prompt-attack input filter in this account and Region and set " +
                    "bedrockGuardrail.guardrailIdentifier and guardrailVersion."
            );
        }
    }

    // Cosmos Predict defaults
    if (config.app.pipelines.useNvidiaCosmos == undefined) {
        config.app.pipelines.useNvidiaCosmos = {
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
            modelsTransfer: {
                transfer2B: {
                    enabled: false,
                    autoRegisterWithVAMS: true,
                    autoTriggerOnFileExtensionsUpload: "",
                    instanceTypes: ["g6e.48xlarge", "p5.48xlarge"],
                    maxVCpus: 192,
                },
            },
        };
    }
    if (config.app.pipelines.useNvidiaCosmos.enabled == undefined) {
        config.app.pipelines.useNvidiaCosmos.enabled = false;
    }

    // Cosmos 3 (omni) defaults
    if (config.app.pipelines.useNvidiaCosmos3 == undefined) {
        config.app.pipelines.useNvidiaCosmos3 = {
            enabled: false,
            huggingFaceToken: "",
            huggingFaceTokenSecretArn: "",
            useCodeBuild: false,
            useWarmInstances: false,
            warmInstanceCount: 1,
            // An instanceTypes entry is only a usable fallback when the deployment's pipeline
            // subnets reach an Availability Zone that OFFERS it, and that is region- and
            // account-specific. MEASURED in us-west-2 on a default deployment: `p5e.48xlarge` is
            // offered ONLY in us-west-2c, while the VPC builder defaults to `azCount = 2` and its
            // subnets resolved to us-west-2a and us-west-2b - so the three-deep list below is
            // two-deep in practice and `superText2Image64B`'s two-deep list is effectively one-deep.
            // `p5.48xlarge` (2a/2b/2c/2d) and `p4de.24xlarge` (2a/2b/2c) are both reachable there.
            //
            // The entries are NOT trimmed here, because an operator whose subnets do include the
            // offering AZ - a wider `openSearch.useProvisioned.availabilityZoneCount`, or an
            // `optionalExternalVpcId` - has a legitimate use for them, and AZ offerings change. Check
            // the offering set for the target Region before relying on a fallback:
            //   aws ec2 describe-instance-type-offerings --location-type availability-zone             //     --filters Name=instance-type,Values=p5e.48xlarge --query 'InstanceTypeOfferings[].Location'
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
                ...defaultCosmos3EdgeAndReasoningModels(),
            },
        };
    }
    if (config.app.pipelines.useNvidiaCosmos3.enabled == undefined) {
        config.app.pipelines.useNvidiaCosmos3.enabled = false;
    }
    // A configuration written before the Edge tier and the reasoning registrations has no entry for
    // them; each is filled in disabled, so an upgraded config.json keeps deploying what it did.
    if (config.app.pipelines.useNvidiaCosmos3.modelsOmni != undefined) {
        const omni = config.app.pipelines.useNvidiaCosmos3.modelsOmni;
        const fill = defaultCosmos3EdgeAndReasoningModels();
        if (omni.edge4B == undefined) omni.edge4B = fill.edge4B;
        if (omni.edgeReason4B == undefined) omni.edgeReason4B = fill.edgeReason4B;
        if (omni.nanoReason16B == undefined) omni.nanoReason16B = fill.nanoReason16B;
    }

    // Gr00t Fine-Tuning defaults
    if (config.app.pipelines.useNvidiaGr00t == undefined) {
        config.app.pipelines.useNvidiaGr00t = {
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
    }
    if (config.app.pipelines.useNvidiaGr00t.enabled == undefined) {
        config.app.pipelines.useNvidiaGr00t.enabled = false;
    }
    //A configuration written before GR00T N1.7 (v2.8.0) has no gr00tN1_7_3B block: it gets the block off.
    if (config.app.pipelines.useNvidiaGr00t.modelsFinetune == undefined) {
        config.app.pipelines.useNvidiaGr00t.modelsFinetune =
            {} as typeof config.app.pipelines.useNvidiaGr00t.modelsFinetune;
    }
    if (config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B == undefined) {
        config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B = {
            enabled: false,
            autoRegisterWithVAMS: true,
            instanceTypes: ["g6e.4xlarge", "g6e.12xlarge"],
            maxVCpus: 192,
        };
    }

    // NVIDIA FoundationFlow defaults. A config written before the block existed has none: it is added
    // with the pipeline off, and a partial block gets the keys it leaves out.
    const foundationFlowDefaults =
        (): ConfigPublic["app"]["pipelines"]["useNvidiaFoundationFlow"] => ({
            enabled: false,
            acceptNvidiaNonCommercialLicense: false,
            huggingFaceToken: "",
            huggingFaceTokenSecretArn: "",
            useCodeBuild: false,
            autoRegisterWithVAMS: true,
            autoTriggerOnFileExtensionsUpload: "",
            instanceTypes: defaultFoundationFlowInstanceTypes(config.env.partition),
            maxVCpus: 32,
        });
    if (config.app.pipelines.useNvidiaFoundationFlow == undefined) {
        config.app.pipelines.useNvidiaFoundationFlow = foundationFlowDefaults();
    } else {
        const foundationFlow = config.app.pipelines.useNvidiaFoundationFlow as unknown as Record<
            string,
            unknown
        >;
        for (const [key, value] of Object.entries(foundationFlowDefaults())) {
            if (foundationFlow[key] == undefined) foundationFlow[key] = value;
        }
    }

    // Image to 3D defaults
    if (config.app.pipelines.useImageTo3d == undefined) {
        config.app.pipelines.useImageTo3d = {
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
                // Stable3DGen is the default model: it builds from wheels alone, carries no
                // NVIDIA-licensed component, and its weights are ungated.
                stable3dgen: { enabled: true },
                // TRELLIS.2's container needs a different Python and CUDA toolchain from the other
                // models, and it pulls NVIDIA-licensed rendering components whose redistribution terms
                // need review before an image carrying them is distributed. Off by default for that reason.
                trellis2: { enabled: false },
                triposr: { enabled: false },
                step1x3d: { enabled: false },
                // Hunyuan3D-2's licence is territorial: it does not apply in the European Union, the
                // United Kingdom or South Korea, and a deployment above one million monthly active
                // users needs a separate licence from Tencent. Off by default for that reason.
                hunyuan3d: { enabled: false },
                // An agent (OpenAI Codex CLI) driving headless Blender against a vision model on Amazon
                // Bedrock. Off by default: it needs Bedrock model access, and the model id is
                // per-partition and per-account entitlement like the SYSTEM GenAI analysis model's.
                blenderagent: {
                    enabled: false,
                    bedrockModelId: "",
                    useStabilityImageEditing: false,
                },
            },
        };
    }
    if (config.app.pipelines.useImageTo3d.models.blenderagent == undefined) {
        config.app.pipelines.useImageTo3d.models.blenderagent = {
            enabled: false,
            bedrockModelId: "",
            useStabilityImageEditing: false,
        };
    }
    // The Stability AI image-editing models run only through their us. inference profiles, which exist in
    // the commercial partition's US Regions; a configuration written without the field gets it there.
    if (
        config.app.pipelines.useImageTo3d.models.blenderagent.useStabilityImageEditing == undefined
    ) {
        config.app.pipelines.useImageTo3d.models.blenderagent.useStabilityImageEditing =
            config.env.partition === "aws" && config.env.region.startsWith("us-");
    }
    if (config.app.pipelines.useImageTo3d.enabled == undefined) {
        config.app.pipelines.useImageTo3d.enabled = false;
    }
    if (config.app.pipelines.useImageTo3d.modelCacheGeneration == undefined) {
        config.app.pipelines.useImageTo3d.modelCacheGeneration = 0;
    }

    // Deadline Cloud pipeline execution-type support (workflow createJob task states +
    // job-callback lambda). Off by default.
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled == undefined) {
        config.app.pipelines.deadlineCloudExecutionTypeEnabled = false;
    }

    // Externally owned pipeline bridges: each entry opens events:PutEvents on the orchestration bus to
    // the roles matching its roleArnPattern (bus resource policy) and adds its exact invokeTargets to
    // the shared workflow state-machine role. Empty by default — no cross-account grant exists unless
    // the operator lists one.
    if (config.app.pipelines.externalPipelineBridges == undefined) {
        config.app.pipelines.externalPipelineBridges = [];
    }
    validateExternalPipelineBridges(
        config.app.pipelines.externalPipelineBridges,
        config.env.partition,
        config.env.account
    );

    // Log-group name patterns the executionLogs Lambda (the execution logs view) may read registered
    // sub-process logs from.
    // Used verbatim as IAM resource names, so the list is an allow-list and `*`, `/` and anything
    // outside `/aws/` are rejected.
    if (config.app.pipelines.executionLogReadPrefixes == undefined) {
        config.app.pipelines.executionLogReadPrefixes = [...DEFAULT_EXECUTION_LOG_READ_PREFIXES];
    }
    validateExecutionLogReadPrefixes(config.app.pipelines.executionLogReadPrefixes);

    if (config.app.addons.useGarnetFramework == undefined) {
        config.app.addons.useGarnetFramework = {
            enabled: false,
            garnetApiEndpoint: "",
            garnetApiToken: "",
            garnetIngestionQueueSqsUrl: "",
        };
    }
    if (config.app.addons.useGarnetFramework.enabled == undefined) {
        config.app.addons.useGarnetFramework.enabled = false;
    }

    if (config.app.addons.usePhysnaSync == undefined) {
        config.app.addons.usePhysnaSync = {
            enabled: false,
            tenantId: "",
            apiBaseEndpoint: "https://app-api.physna.com/v3/",
            authTokenEndpoint: "https://physna-app.auth.us-east-2.amazoncognito.com/oauth2/token",
            authType: "cognito",
            credentialsSecretArn: "",
            clientId: "",
            clientSecret: "",
        };
    }
    if (config.app.addons.usePhysnaSync.enabled == undefined) {
        config.app.addons.usePhysnaSync.enabled = false;
    }
    if (config.app.addons.usePhysnaSync.credentialsSecretArn == undefined) {
        config.app.addons.usePhysnaSync.credentialsSecretArn = "";
    }

    applyAddonConfigDefaults(config);

    if (config.app.authProvider.useCognito.useOidc == undefined) {
        config.app.authProvider.useCognito.useOidc = false;
    }

    if (config.app.authProvider.useCognito.useUserPasswordAuthFlow == undefined) {
        config.app.authProvider.useCognito.useUserPasswordAuthFlow = false;
    }

    if (config.app.authProvider.useCognito.retainLegacyGroupsAttribute == undefined) {
        config.app.authProvider.useCognito.retainLegacyGroupsAttribute = true;
        if (config.app.authProvider.useCognito.enabled) {
            console.warn(
                "Configuration Warning: app.authProvider.useCognito.retainLegacyGroupsAttribute is not set, so it defaults to true " +
                    "and the Amazon Cognito user pool declares the custom:groups attribute. That is right only for a user pool first " +
                    "created before v2.6.6, which already declares it: keep the key unset or true there. A deployment created on v2.6.6 " +
                    "or later, and a NEW deployment, must set it to false, because Amazon Cognito rejects the attribute name: an update " +
                    "that adds it to a user pool created without it fails, and creating a user pool with it fails with: Attribute names " +
                    "MUST conform to the following rules."
            );
        }
    }

    if (config.app.pipelines.useConversion3dBasic.enabled == undefined) {
        config.app.pipelines.useConversion3dBasic.enabled = true;
    }
    if (config.app.pipelines.useConversion3dBasic.autoRegisterWithVAMS == undefined) {
        config.app.pipelines.useConversion3dBasic.autoRegisterWithVAMS = true;
    }
    resolveConversion3dBasicStepInput(config);
    resolveConversion3dBasicBatchTier(config);
    resolveConversion3dBasicNvidiaCadConverter(config);

    if (config.app.pipelines.useConversionCoordinateTransform == undefined) {
        config.app.pipelines.useConversionCoordinateTransform = {
            enabled: false,
            useCodeBuild: false,
            autoRegisterWithVAMS: false,
            autoRegisterAutoTriggerOnFileUpload: false,
        };
    }

    // TIF to COG conversion: opt-in, off by default, and its upload trigger ships disabled.
    if (config.app.pipelines.useCogConversion == undefined) {
        config.app.pipelines.useCogConversion = {
            enabled: false,
            useCodeBuild: false,
            autoRegisterWithVAMS: false,
            autoRegisterAutoTriggerOnFileUpload: false,
        };
    }

    // The Video SOP/BOM caps travel to the pipeline's Lambdas as environment variables, so every leaf
    // is filled here: an absent one would reach the Lambda as the string "undefined".
    if (config.app.pipelines.useGenAiVideoSopBom == undefined) {
        config.app.pipelines.useGenAiVideoSopBom = {
            enabled: false,
            useCodeBuild: false,
            autoRegisterWithVAMS: false,
            bedrockModelId: "",
            limits: { maxVideoFiles: 4, maxTotalDurationMinutes: 240 },
        };
    }

    if (config.app.pipelines.useGenAiVideoSopBom.enabled == undefined) {
        config.app.pipelines.useGenAiVideoSopBom.enabled = false;
    }

    if (config.app.pipelines.useGenAiVideoSopBom.useCodeBuild == undefined) {
        config.app.pipelines.useGenAiVideoSopBom.useCodeBuild = false;
    }

    if (config.app.pipelines.useGenAiVideoSopBom.bedrockModelId == undefined) {
        config.app.pipelines.useGenAiVideoSopBom.bedrockModelId = "";
    }

    if (config.app.pipelines.useGenAiVideoSopBom.limits == undefined) {
        config.app.pipelines.useGenAiVideoSopBom.limits = {
            maxVideoFiles: 4,
            maxTotalDurationMinutes: 240,
        };
    }

    if (config.app.pipelines.useGenAiVideoSopBom.limits.maxVideoFiles == undefined) {
        config.app.pipelines.useGenAiVideoSopBom.limits.maxVideoFiles = 4;
    }

    if (config.app.pipelines.useGenAiVideoSopBom.limits.maxTotalDurationMinutes == undefined) {
        config.app.pipelines.useGenAiVideoSopBom.limits.maxTotalDurationMinutes = 240;
    }

    if (config.app.pipelines.useGenAiCadStepAgent == undefined) {
        config.app.pipelines.useGenAiCadStepAgent = {
            enabled: false,
            runtime: "agentcore",
            useCodeBuild: true,
            autoRegisterWithVAMS: false,
            autoRegisterAutoTriggerOnFileUpload: false,
            bedrockModelId: GENAI_DEFAULT_BEDROCK_MODEL_ID,
            openAi: { modelId: "", apiKeySecretArn: "" },
            allowInternetResearch: false,
            bedrockGuardrail: { guardrailId: "", guardrailVersion: "" },
            agentCore: {
                warmSessionSlots: 0,
                idleRuntimeSessionTimeoutSeconds: 900,
                maxLifetimeSeconds: 28800,
            },
            maxRunSeconds: 3600,
        };
    }
    {
        const cad = config.app.pipelines.useGenAiCadStepAgent;
        if (cad.runtime == undefined) cad.runtime = "agentcore";
        if (cad.useCodeBuild == undefined) cad.useCodeBuild = true;
        if (cad.bedrockModelId == undefined) cad.bedrockModelId = GENAI_DEFAULT_BEDROCK_MODEL_ID;
        if (cad.openAi == undefined) cad.openAi = { modelId: "", apiKeySecretArn: "" };
        if (cad.openAi.modelId == undefined) cad.openAi.modelId = "";
        if (cad.openAi.apiKeySecretArn == undefined) cad.openAi.apiKeySecretArn = "";
        // Off unless the operator turns it on: research sends queries to third-party search engines.
        if (cad.allowInternetResearch == undefined) cad.allowInternetResearch = false;
        if (cad.bedrockGuardrail == undefined)
            cad.bedrockGuardrail = { guardrailId: "", guardrailVersion: "" };
        if (cad.bedrockGuardrail.guardrailId == undefined) cad.bedrockGuardrail.guardrailId = "";
        if (cad.bedrockGuardrail.guardrailVersion == undefined)
            cad.bedrockGuardrail.guardrailVersion = "";
        if (cad.agentCore == undefined)
            cad.agentCore = {
                warmSessionSlots: 0,
                idleRuntimeSessionTimeoutSeconds: 900,
                maxLifetimeSeconds: 28800,
            };
        if (cad.agentCore.warmSessionSlots == undefined) cad.agentCore.warmSessionSlots = 0;
        if (cad.agentCore.idleRuntimeSessionTimeoutSeconds == undefined)
            cad.agentCore.idleRuntimeSessionTimeoutSeconds = 900;
        if (cad.agentCore.maxLifetimeSeconds == undefined) cad.agentCore.maxLifetimeSeconds = 28800;
        if (cad.maxRunSeconds == undefined) cad.maxRunSeconds = 3600;
    }

    // Pipeline constructs gate the VamsSchemaRegistration custom resource on
    // `autoRegisterWithVAMS === true`, so an omitted flag on an otherwise-present pipeline block
    // would deploy the pipeline stack with no VAMS registration. A partially-specified block
    // defaults to registering (as the config templates do) with its upload trigger disarmed.
    const defaultAutoRegisterFlags = (
        block:
            | { autoRegisterWithVAMS?: boolean; autoRegisterAutoTriggerOnFileUpload?: boolean }
            | undefined,
        hasUploadTrigger = false
    ) => {
        if (block == undefined) return;
        if (block.autoRegisterWithVAMS == undefined) {
            block.autoRegisterWithVAMS = true;
        }
        if (hasUploadTrigger && block.autoRegisterAutoTriggerOnFileUpload == undefined) {
            block.autoRegisterAutoTriggerOnFileUpload = false;
        }
    };

    defaultAutoRegisterFlags(config.app.pipelines.useConversion3dBasic);
    defaultAutoRegisterFlags(config.app.pipelines.useConversionCoordinateTransform, true);
    defaultAutoRegisterFlags(config.app.pipelines.useCogConversion, true);
    defaultAutoRegisterFlags(config.app.pipelines.useGenAiCadStepAgent, true);
    defaultAutoRegisterFlags(config.app.pipelines.usePreviewPcPotreeViewer, true);
    defaultAutoRegisterFlags(config.app.pipelines.usePreview3dThumbnail, true);
    defaultAutoRegisterFlags(config.app.pipelines.useSystemGenAiMetadata, true);
    defaultAutoRegisterFlags(config.app.pipelines.useGenAiVideoSopBom);
    defaultAutoRegisterFlags(config.app.pipelines.useSplatToolbox);
    defaultAutoRegisterFlags(config.app.pipelines.useRapidPipeline?.useEcs);
    defaultAutoRegisterFlags(config.app.pipelines.useRapidPipeline?.useEks);
    defaultAutoRegisterFlags(config.app.pipelines.useModelOps);
    defaultAutoRegisterFlags(config.app.pipelines.useIsaacLabTraining);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsPredict?.text2world2B_v2);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsPredict?.video2world2B_v2);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsPredict?.text2world14B_v2);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsPredict?.video2world14B_v2);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsReason?.reason2B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsReason?.reason8B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos.modelsTransfer?.transfer2B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.nano16B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.super64B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.superText2Image64B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.superImage2Video64B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.edge4B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.edgeReason4B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaCosmos3.modelsOmni?.nanoReason16B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaGr00t.modelsFinetune?.gr00tN1_7_3B);
    defaultAutoRegisterFlags(config.app.pipelines.useNvidiaFoundationFlow);
    defaultAutoRegisterFlags(config.app.pipelines.useImageTo3d);

    //The upload trigger ships with the VamsSchemaRegistration custom resource, which is created only
    //when autoRegisterWithVAMS is true, so an armed trigger on an unregistered pipeline is discarded.
    for (const [name, block] of Object.entries<{
        enabled?: boolean;
        autoRegisterWithVAMS?: boolean;
        autoRegisterAutoTriggerOnFileUpload?: boolean;
    }>({
        useConversionCoordinateTransform: config.app.pipelines.useConversionCoordinateTransform,
        useCogConversion: config.app.pipelines.useCogConversion,
        useGenAiCadStepAgent: config.app.pipelines.useGenAiCadStepAgent,
        usePreviewPcPotreeViewer: config.app.pipelines.usePreviewPcPotreeViewer,
        usePreview3dThumbnail: config.app.pipelines.usePreview3dThumbnail,
        useSystemGenAiMetadata: config.app.pipelines.useSystemGenAiMetadata,
    })) {
        if (
            block?.enabled &&
            block.autoRegisterAutoTriggerOnFileUpload &&
            block.autoRegisterWithVAMS !== true
        ) {
            console.warn(
                `Configuration Warning: pipelines.${name}.autoRegisterAutoTriggerOnFileUpload is true but ` +
                    "autoRegisterWithVAMS is not, so no registration and no upload trigger are created. " +
                    "Set autoRegisterWithVAMS to true to arm the trigger."
            );
        }
    }

    if (config.app.authProvider.useExternalOAuthIdp.enabled == undefined) {
        config.app.authProvider.useExternalOAuthIdp.enabled = false;
    }

    if (config.app.addStackCloudTrailLogs == undefined) {
        config.app.addStackCloudTrailLogs = true;
    }

    if (config.app.useAlb.addAlbS3SpecialVpcEndpoint == undefined) {
        config.app.useAlb.addAlbS3SpecialVpcEndpoint = true;
    }

    // Cross-Region Amazon S3 interface endpoints for external buckets in other Regions. Inert
    // until such a bucket is configured, so it defaults on.
    if (config.app.useGlobalVpc.addCrossRegionS3Endpoints == undefined) {
        config.app.useGlobalVpc.addCrossRegionS3Endpoints = true;
    }

    // Subnet masks of a VPC that VAMS creates: a key left out keeps today's sizes, so an existing
    // config synthesizes the same subnets.
    if (config.app.useGlobalVpc.isolatedSubnetCidrMask == undefined) {
        config.app.useGlobalVpc.isolatedSubnetCidrMask = DEFAULT_SUBNET_MASKS.isolated;
    }
    if (config.app.useGlobalVpc.privateSubnetCidrMask == undefined) {
        config.app.useGlobalVpc.privateSubnetCidrMask = DEFAULT_SUBNET_MASKS.private;
    }
    if (config.app.useGlobalVpc.publicSubnetCidrMask == undefined) {
        config.app.useGlobalVpc.publicSubnetCidrMask = DEFAULT_SUBNET_MASKS.public;
    }

    if (config.app.assetBuckets.createNewBucket == undefined) {
        config.app.assetBuckets.createNewBucket = true;
    }

    if (config.app.assetBuckets.tagSyncedObjects == undefined) {
        config.app.assetBuckets.tagSyncedObjects = true;
    }

    // The created bucket's direct-write settings (#1979). assetLayout gets no default here: an unset
    // layout is the default for a new row only (assetLayoutOf), and a stored row keeps its own.
    if (config.app.assetBuckets.autoCreateAssets == undefined) {
        config.app.assetBuckets.autoCreateAssets = true;
    }
    if (config.app.assetBuckets.autoCreateDatabases == undefined) {
        config.app.assetBuckets.autoCreateDatabases = false;
    }

    // Null/omitted restriction lists mean no restrictions (no bucket policy statement).
    if (config.app.assetBuckets.useS3TransferAcceleration == undefined) {
        config.app.assetBuckets.useS3TransferAcceleration = false;
    }
    if (config.app.assetBuckets.presignedUrlNetworkRestrictions == undefined) {
        config.app.assetBuckets.presignedUrlNetworkRestrictions = {
            allowedIpRanges: [],
            allowedVpceIds: [],
        };
    }
    if (config.app.assetBuckets.presignedUrlNetworkRestrictions.allowedIpRanges == undefined) {
        config.app.assetBuckets.presignedUrlNetworkRestrictions.allowedIpRanges = [];
    }
    if (config.app.assetBuckets.presignedUrlNetworkRestrictions.allowedVpceIds == undefined) {
        config.app.assetBuckets.presignedUrlNetworkRestrictions.allowedVpceIds = [];
    }

    if (config.app.webUi.allowUnsafeEvalFeatures == undefined) {
        config.app.webUi.allowUnsafeEvalFeatures = false;
    }

    // Audit records of reads (gets, lists and searches): recorded unless the deployment turns them
    // off. An absent block or key records reads, so a config.json from before the switch keeps the
    // behaviour. Downloads and exports keep their file-download records either way.
    resolveAuditLoggingConfig(config);

    // Resumable upload sessions (#1528): an absent block deploys with the defaults.
    resolveUploadSessionsConfig(config);

    // Whether http://localhost:3001 is registered as a Cognito callback and logout URL. It exists so a
    // developer running the web front locally can complete a federated sign-in against a deployed
    // user pool. Defaults off: the URLs are registered on the same user pool that serves real users,
    // and a redirect target on the user's own machine is a code-delivery destination the deployment
    // does not control. The callback URLs are only read when Cognito SAML or OIDC federation is
    // enabled — without federation VAMS uses no OAuth redirect at all. In every auth mode the flag
    // also admits http://localhost:3001 as a referer for the Location Service map API key.
    if (config.app.webUi.allowLocalhostAuthCallbacks == undefined) {
        config.app.webUi.allowLocalhostAuthCallbacks = false;
    }

    // Initialize authorizerOptions if undefined
    if (config.app.authProvider.authorizerOptions == undefined) {
        config.app.authProvider.authorizerOptions = {
            allowedIpRanges: [],
        };
    }

    // Initialize allowedIpRanges if undefined
    if (config.app.authProvider.authorizerOptions.allowedIpRanges == undefined) {
        config.app.authProvider.authorizerOptions.allowedIpRanges = [];
    }

    // Initialize default user role name (baseline access for authenticated users).
    // Can be overridden with the DEFAULT_USER_ROLE_NAME environment variable or CDK context.
    config.app.authProvider.authorizerOptions.defaultUserRoleName = <string>(
        (app.node.tryGetContext("defaultUserRoleName") ||
            process.env.DEFAULT_USER_ROLE_NAME ||
            config.app.authProvider.authorizerOptions.defaultUserRoleName ||
            "")
    );

    // Initialize IdP display name for external OAuth (backward compatibility)
    if (config.app.authProvider.useExternalOAuthIdp.idpDisplayName == undefined) {
        config.app.authProvider.useExternalOAuthIdp.idpDisplayName = "SSO";
    }

    // External OAuth claim settings when config.json omits them. The user id claim "" means not
    // set: the authorizer and the web application use the first of cognito:username, username and
    // sub. The audience claims default to ["aud"].
    if (config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim == undefined) {
        config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim = "";
    }
    // An empty list is "not set" as well, like null and an absent field.
    const configuredAudienceClaims = config.app.authProvider.useExternalOAuthIdp
        .lambdaAuthorizorJWTAudienceClaims as unknown;
    if (
        configuredAudienceClaims == undefined ||
        (Array.isArray(configuredAudienceClaims) && configuredAudienceClaims.length === 0)
    ) {
        config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudienceClaims = [
            ...EXTERNAL_OAUTH_DEFAULT_JWT_AUDIENCE_CLAIMS,
        ];
    }
    // Additional token audiences. Absent means none: the API accepts tokens issued to the web app
    // client (Cognito) or to lambdaAuthorizorJWTAudience (external IdP) only.
    if (config.app.authProvider.useCognito.additionalTokenAudiences == undefined) {
        config.app.authProvider.useCognito.additionalTokenAudiences = [];
    }
    if (config.app.authProvider.useExternalOAuthIdp.additionalTokenAudiences == undefined) {
        config.app.authProvider.useExternalOAuthIdp.additionalTokenAudiences = [];
    }

    if (config.app.api == undefined) {
        config.app.api = {
            apiType: API_TYPE_APIGATEWAY_REST,
            apiGatewayRest: {
                globalRateLimit: 50,
                globalBurstLimit: 100,
                endpointType: "REGIONAL",
                optionalExternalPrivateApigVPCEId: "",
                apiGatewayTimeoutTime: API_GATEWAY_DEFAULT_TIMEOUT_SECONDS,
                customDomain: {
                    enabled: false,
                    domainHost: "",
                    certificateArn: "",
                    optionalHostedZoneId: "",
                },
            },
        };
    }

    if (config.app.api.apiType == undefined || config.app.api.apiType === "") {
        config.app.api.apiType = API_TYPE_APIGATEWAY_REST;
    }
    if (config.app.api.apiGatewayRest == undefined) {
        // Carry over any values from the legacy flat `app.api` layout (globalRateLimit /
        // globalBurstLimit / endpointType lived directly under `api` before the
        // apiGatewayRest sub-block) so an in-place upgrade does not silently drop operator
        // settings; fall back to the defaults when a field is absent.
        const legacyApi = config.app.api as any;
        config.app.api.apiGatewayRest = {
            globalRateLimit: legacyApi.globalRateLimit ?? 50,
            globalBurstLimit: legacyApi.globalBurstLimit ?? 100,
            endpointType: legacyApi.endpointType ?? "REGIONAL",
            optionalExternalPrivateApigVPCEId: legacyApi.externalRegionalAPIGatewayVPCEId ?? "",
            apiGatewayTimeoutTime:
                legacyApi.apiGatewayTimeoutTime ?? API_GATEWAY_DEFAULT_TIMEOUT_SECONDS,
            customDomain: {
                enabled: false,
                domainHost: "",
                certificateArn: "",
                optionalHostedZoneId: "",
            },
        };
    }

    if (config.app.api.apiGatewayRest.globalRateLimit == undefined) {
        config.app.api.apiGatewayRest.globalRateLimit = 50;
    }

    if (config.app.api.apiGatewayRest.globalBurstLimit == undefined) {
        config.app.api.apiGatewayRest.globalBurstLimit = 100;
    }

    if (config.app.api.apiGatewayRest.endpointType == undefined) {
        config.app.api.apiGatewayRest.endpointType = "REGIONAL";
    }
    if (config.app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId == undefined) {
        config.app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId = "";
    }
    if (config.app.api.apiGatewayRest.apiGatewayTimeoutTime == undefined) {
        config.app.api.apiGatewayRest.apiGatewayTimeoutTime = API_GATEWAY_DEFAULT_TIMEOUT_SECONDS;
    }
    if (config.app.api.apiGatewayRest.customDomain == undefined) {
        config.app.api.apiGatewayRest.customDomain = {
            enabled: false,
            domainHost: "",
            certificateArn: "",
            optionalHostedZoneId: "",
        };
    }

    // Initialize CloudFront custom domain configuration if undefined (backward compatibility)
    if (config.app.useCloudFront == undefined) {
        config.app.useCloudFront = {
            enabled: true,
            customDomain: {
                enabled: false,
                domainHost: "",
                certificateArn: "",
                optionalHostedZoneId: "",
            },
        };
    }

    if (config.app.useCloudFront.customDomain == undefined) {
        config.app.useCloudFront.customDomain = {
            enabled: false,
            domainHost: "",
            certificateArn: "",
            optionalHostedZoneId: "",
        };
    }

    // Initialize IAM role customization configuration if undefined (backward compatibility)
    if (config.app.iamRoleConfig == undefined) {
        config.app.iamRoleConfig = {
            useCustomBootstrapRoles: false,
            useCustomVamsStackRoles: false,
        };
    }
    if (config.app.iamRoleConfig.useCustomBootstrapRoles == undefined) {
        config.app.iamRoleConfig.useCustomBootstrapRoles = false;
    }
    if (config.app.iamRoleConfig.useCustomVamsStackRoles == undefined) {
        config.app.iamRoleConfig.useCustomVamsStackRoles = false;
    }

    // Initialize metadataSchema configuration if undefined (backward compatibility)
    if (config.app.metadataSchema == undefined) {
        config.app.metadataSchema = {
            autoLoadDefaultAssetLinksSchema: true,
            autoLoadDefaultDatabaseSchema: true,
            autoLoadDefaultAssetSchema: true,
            autoLoadDefaultAssetFileSchema: true,
        };
    }

    // Download as Zip: fill each unset key with its default, then validate.
    rejectRenamedZipDownloadsKey(config);
    applyZipDownloadsDefaults(config);
    validateZipDownloadsConfig(config);

    // Workflow execution queue: fill each unset key with its default, then validate.
    resolveExecutionQueueConfig(config);

    // Initialize compliance configuration if undefined (backward compatibility). An unset
    // autoLoadDefaultSchema follows autoLoadDefaultAssetSchema: the default compliance schema needs
    // the default asset metadata schema (checked below), so a config that turned that one off and
    // predates the compliance block keeps deploying.
    if (config.app.compliance == undefined) {
        config.app.compliance = {
            autoLoadDefaultSchema: !!config.app.metadataSchema.autoLoadDefaultAssetSchema,
            quarantineBlocksDownload: false,
        };
    }
    if (config.app.compliance.autoLoadDefaultSchema == undefined) {
        config.app.compliance.autoLoadDefaultSchema =
            !!config.app.metadataSchema.autoLoadDefaultAssetSchema;
    }
    if (config.app.compliance.quarantineBlocksDownload == undefined) {
        config.app.compliance.quarantineBlocksDownload = false;
    }

    //The default compliance schema holds one metadata rule against the GLOBAL `defaultAsset` metadata
    //schema, which only autoLoadDefaultAssetSchema seeds. With that schema absent the rule cannot be
    //checked (a tooling error, "Metadata schema not found"), so every evaluation under the seeded
    //schema ends in an error with no verdict, and no deploy step names the missing reference.
    if (
        config.app.compliance.autoLoadDefaultSchema &&
        !config.app.metadataSchema.autoLoadDefaultAssetSchema
    ) {
        throw new Error(
            "Configuration Error: app.compliance.autoLoadDefaultSchema is true but " +
                "app.metadataSchema.autoLoadDefaultAssetSchema is false. The default compliance " +
                "schema validates assets against the GLOBAL defaultAsset metadata schema, which only " +
                "that flag seeds; without it every evaluation under the default schema ends in an " +
                "error with no verdict (Metadata schema not found). Set " +
                "app.metadataSchema.autoLoadDefaultAssetSchema to true, or set " +
                "app.compliance.autoLoadDefaultSchema to false."
        );
    }

    //Load S3 Policy statements JSON
    const s3AdditionalBucketPolicyFile: string = readFileSync(
        join(__dirname, "policy", "s3AdditionalBucketPolicyConfig.json"),
        {
            encoding: "utf8",
            flag: "r",
        }
    );

    if (s3AdditionalBucketPolicyFile && s3AdditionalBucketPolicyFile.length > 0) {
        config.s3AdditionalBucketPolicyJSON = JSON.parse(s3AdditionalBucketPolicyFile);
    } else {
        config.s3AdditionalBucketPolicyJSON = undefined;
    }

    //Load WAF policy JSON. An empty or absent file preserves the legacy WAF behavior
    //(a single AWS Common Rule Set in count-only mode); a populated file applies the
    //best-practice managed rule groups + rate-based rule it defines.
    config.wafPolicyJSON = undefined;
    if (config.app.useWaf) {
        // Only a MISSING file falls back to the legacy default rules. A file that exists but cannot be
        // read or parsed is an error, because the fallback blocks nothing: legacyDefaultRules is a
        // single Common Rule Set with overrideAction count, so a trailing comma in an edited policy
        // would silently turn every managed rule and every rate-based rule into a counter while the
        // deployment still reported WAF as enabled. The only visible symptom would be a change in
        // CloudWatch WAF metrics.
        let wafPolicyFile: string | undefined;
        try {
            wafPolicyFile = readFileSync(join(__dirname, "policy", "wafPolicyConfig.json"), {
                encoding: "utf8",
                flag: "r",
            });
        } catch (e: any) {
            if (e?.code !== "ENOENT") {
                throw new Error(
                    `Configuration Error: app.useWaf is true but ` +
                        `config/policy/wafPolicyConfig.json could not be read: ${
                            e?.message ?? e
                        }. ` +
                        `Fix the file, or remove it to fall back to the count-only default rules.`
                );
            }
            console.warn(
                "Configuration Warning: app.useWaf is true and config/policy/wafPolicyConfig.json " +
                    "is absent, so the Web ACL falls back to a count-only Common Rule Set that " +
                    "BLOCKS NOTHING. Supply a policy file to block."
            );
        }

        if (wafPolicyFile !== undefined && wafPolicyFile.trim().length > 0) {
            // Outside the try: a syntax error must not read as an absent file.
            try {
                config.wafPolicyJSON = JSON.parse(wafPolicyFile);
            } catch (e: any) {
                throw new Error(
                    `Configuration Error: config/policy/wafPolicyConfig.json is not valid JSON ` +
                        `(${e?.message ?? e}). Left unparsed the Web ACL would fall back to ` +
                        `count-only rules that block nothing, so this fails the synthesis instead.`
                );
            }
            validateWafPolicy(config.wafPolicyJSON);
        } else if (wafPolicyFile !== undefined) {
            console.warn(
                "Configuration Warning: config/policy/wafPolicyConfig.json is empty, so the Web ACL " +
                    "falls back to a count-only Common Rule Set that BLOCKS NOTHING."
            );
        }
    }

    //Load IAM role customization mappings JSON (only when a custom-roles flag is enabled)
    config.iamRoleCustomizationJSON = undefined;
    if (
        config.app.iamRoleConfig.useCustomBootstrapRoles ||
        config.app.iamRoleConfig.useCustomVamsStackRoles
    ) {
        const iamRoleConfigFile: string = readFileSync(
            join(__dirname, "policy", "iamRoleConfig.json"),
            {
                encoding: "utf8",
                flag: "r",
            }
        );

        if (iamRoleConfigFile && iamRoleConfigFile.trim().length > 0) {
            config.iamRoleCustomizationJSON = JSON.parse(iamRoleConfigFile);
        }

        if (!config.iamRoleCustomizationJSON) {
            throw new Error(
                "Configuration Error: app.iamRoleConfig enables custom IAM roles but " +
                    "infra/config/policy/iamRoleConfig.json is empty. Define the bootstrap and/or " +
                    "vamsStacks mappings in that file. See the configuration reference documentation."
            );
        }

        if (
            config.app.iamRoleConfig.useCustomBootstrapRoles &&
            !config.iamRoleCustomizationJSON.bootstrap
        ) {
            throw new Error(
                "Configuration Error: app.iamRoleConfig.useCustomBootstrapRoles is true but " +
                    "infra/config/policy/iamRoleConfig.json has no 'bootstrap' section."
            );
        }

        if (
            config.app.iamRoleConfig.useCustomVamsStackRoles &&
            !config.iamRoleCustomizationJSON.vamsStacks
        ) {
            throw new Error(
                "Configuration Error: app.iamRoleConfig.useCustomVamsStackRoles is true but " +
                    "infra/config/policy/iamRoleConfig.json has no 'vamsStacks' section."
            );
        }
    }

    //app.govCloud.enabled is the restricted-partition switch, not literally a GovCloud switch: the
    //GovCloud, EU Sovereign Cloud, and ISO partitions all set it. Every capability downgrade keyed on
    //it — most consequentially stripping Tags from each AWS::Lambda::EventSourceMapping, which those
    //partitions reject outright — is skipped when it is left false. Nothing downstream detects that,
    //so the deployment synthesizes cleanly and then fails partway through creating the core stack,
    //rolling the whole stack back. Assert the flag against the resolved partition here instead.
    //Defaulted to "" so an unrecognized region — whose partition resolves to undefined — surfaces as
    //whatever validation owns that region rather than a TypeError raised from here.
    const resolvedPartition = config.env.partition ?? "";
    const isIsoPartition = resolvedPartition.startsWith("aws-iso");
    const restrictedPartitionRequiringFlag =
        resolvedPartition === "aws-us-gov" || resolvedPartition === "aws-eusc" || isIsoPartition;
    if (restrictedPartitionRequiringFlag && config.app.govCloud.enabled !== true) {
        throw new Error(
            `Configuration Error: deploying to the '${resolvedPartition}' partition requires ` +
                "app.govCloud.enabled to be true. The flag gates the partition's capability " +
                "downgrades (including removing unsupported EventSourceMapping tags), so leaving it " +
                "false deploys resources the partition rejects."
        );
    }

    //The ISO partitions are accredited for classified workloads, so they additionally require the IL6
    //control set rather than treating it as opt-in.
    if (isIsoPartition && config.app.govCloud.il6Compliant !== true) {
        throw new Error(
            `Configuration Error: deploying to the '${resolvedPartition}' partition requires ` +
                "app.govCloud.il6Compliant to be true."
        );
    }

    //The IAM permissions boundary comes from the cdk.json context, not config.json; the core stack
    //reads it from there and sets it on every IAM role.
    validatePermissionBoundaryArn(
        app.node.tryGetContext("environments")?.aws?.PermissionBoundaryArn,
        resolvedPartition
    );

    //The in-account AWS CodeBuild container-build path is exercised in the commercial and GovCloud
    //partitions. Elsewhere the build host cannot reach the public nvcr.io / Docker Hub GPU base
    //images these Dockerfiles pull, and the build trigger custom resource does not wait for the
    //build, so a failure surfaces later as an image-pull error rather than at deploy time. This
    //informs rather than prevents: support varies by partition and account, so an operator
    //evaluating it should not be blocked. Pre-build the images and point the pipelines at an
    //existing Amazon ECR repository where the build cannot run.
    const codeBuildSupportedPartitions = ["aws", "aws-us-gov"];
    if (!codeBuildSupportedPartitions.includes(resolvedPartition)) {
        const pipelines = config.app.pipelines as unknown as Record<
            string,
            { enabled?: boolean; useCodeBuild?: boolean } | undefined
        >;
        const codeBuildPipelinePaths = [
            "useConversionCoordinateTransform",
            "useCogConversion",
            "useGenAiCadStepAgent",
            "useSplatToolbox",
            "useIsaacLabTraining",
            "useNvidiaCosmos",
            "useNvidiaCosmos3",
            "useNvidiaGr00t",
            "useNvidiaFoundationFlow",
            "useGenAiVideoSopBom",
            "useImageTo3d",
        ];
        //A disabled pipeline builds nothing, so only enabled ones are named (an upgraded config's
        //backfilled blocks carry useCodeBuild true with the pipeline off).
        const enabledOutsideSupport = codeBuildPipelinePaths
            .filter((name) => !!pipelines[name]?.enabled && pipelines[name]?.useCodeBuild === true)
            .map((name) => `app.pipelines.${name}`);
        if (
            config.app.pipelines.useZipDownloads?.enabled &&
            config.app.pipelines.useZipDownloads.useCodeBuild === true
        ) {
            enabledOutsideSupport.push("app.pipelines.useZipDownloads");
        }
        const conversion3dBasic = config.app.pipelines.useConversion3dBasic;
        if (
            conversion3dBasic.enabled &&
            conversion3dBasic.nvidiaCadConverter.enabled &&
            conversion3dBasic.nvidiaCadConverter.useCodeBuild === true
        ) {
            enabledOutsideSupport.push("app.pipelines.useConversion3dBasic.nvidiaCadConverter");
        }
        if (enabledOutsideSupport.length > 0) {
            console.warn(
                `Configuration Warning: useCodeBuild is true for ${enabledOutsideSupport.join(
                    ", "
                )} while deploying to the '${resolvedPartition}' partition. The ` +
                    "in-account CodeBuild container build is supported in the aws and aws-us-gov " +
                    "partitions; elsewhere the build host cannot reach the public GPU base images " +
                    "these containers pull. The build trigger does not wait for the build, so a " +
                    "failure appears later as a container image-pull error rather than at deploy " +
                    "time. Build the images out of band and supply an existing Amazon ECR " +
                    "repository instead."
            );
        }
        warnAddonCodeBuildPartition(config, resolvedPartition);
    }

    //The AWS European Sovereign Cloud offers FIPS endpoints for only four services (AWS KMS,
    //Amazon EFS, Amazon ElastiCache and AWS WAF). The hosts VAMS would need, such as s3-fips,
    //sts-fips, lambda-fips and dynamodb-fips, do not exist there, so app.useFips gives no FIPS
    //transport in that partition. Nothing in VAMS selects a FIPS hostname at run time; the flag's
    //one resource effect is the AWS KMS FIPS interface endpoint in the VPC builder. Keyed on the
    //resolved partition rather than app.govCloud.enabled because GovCloud does publish FIPS
    //endpoints for those services. A warning rather than an error because the one host the flag
    //targets exists in the partition.
    if (config.app.useFips && resolvedPartition === "aws-eusc") {
        console.warn(
            "Configuration Warning: app.useFips is true while deploying to the 'aws-eusc' " +
                "partition. The AWS European Sovereign Cloud offers FIPS endpoints for only AWS " +
                "KMS, Amazon EFS, Amazon ElastiCache and AWS WAF, so the flag provides no FIPS " +
                "transport for the services VAMS calls. Its only effect is the AWS KMS FIPS " +
                "interface VPC endpoint, created when useKmsCmkEncryption.enabled and " +
                "useGlobalVpc.addVpcEndpoints are true. Unless that endpoint is required, set " +
                "app.useFips to false and unset AWS_USE_FIPS_ENDPOINT, which also turns the flag " +
                "on and points the AWS CLI and CDK CLI in that shell at FIPS endpoints the " +
                "partition does not offer."
        );
    }

    //If we are govCloud, check for certain features that are required to be on or off.
    //Note: FIPS not required for use in GovCloud. Some GovCloud endpoints are natively FIPS compliant regardless of this flag to use specific FIPS endpoints.
    //Note: FedRAMP best practices require all Lambdas/OpenSearch behind VPC but not required for GovCloud
    if (config.app.govCloud.enabled) {
        if (!config.app.useGlobalVpc.enabled) {
            throw new Error(
                "Configuration Error: GovCloud must have useGlobalVpc.enabled set to true"
            );
        }

        if (config.app.useCloudFront.enabled) {
            throw new Error(
                "Configuration Error: GovCloud does not support Cloudfront deployments, use the ALB configuration if a VAMS front-end website deployment is desired. "
            );
        }

        if (config.app.useLocationService.enabled) {
            throw new Error(
                "Configuration Error: GovCloud must have app.useLocationService.enabled set to false"
            );
        }

        if (config.app.pipelines.deadlineCloudExecutionTypeEnabled) {
            throw new Error(
                "Configuration Error: AWS Deadline Cloud is not available in GovCloud. " +
                    "Set app.pipelines.deadlineCloudExecutionTypeEnabled to false."
            );
        }

        //Now check additional IL6 compliance
        // https://aws.amazon.com/compliance/services-in-scope/DoD_CC_SRG/
        if (config.app.govCloud.il6Compliant) {
            if (config.app.authProvider.useCognito.enabled) {
                throw new Error(
                    "Configuration Error: GovCloud IL6 must have app.authProvider.useCognito.enabled set to false"
                );
            }

            if (config.app.useWaf) {
                throw new Error(
                    "Configuration Error: GovCloud IL6 must have config.app.useWaf set to false"
                );
            }

            if (!config.app.useKmsCmkEncryption.enabled) {
                throw new Error(
                    "Configuration Error: GovCloud IL6 must have config.app.useKmsCmkEncryption.enabled set to true"
                );
            }
        }
    }

    //Features that require a VPC. If any are enabled, useGlobalVpc.enabled must be true — we do not
    //auto-enable the VPC, because silently turning it on hides a significant deployment-topology
    //change from the operator. Collect the offending features and fail with an explicit error.
    const vpcRequiringFeatures: string[] = [];
    if (config.app.useAlb.enabled) vpcRequiringFeatures.push("useAlb");
    if (config.app.openSearch.useProvisioned.enabled)
        vpcRequiringFeatures.push("openSearch.useProvisioned");
    if (
        config.app.openSearch.useServerless.enabled &&
        !config.app.openSearch.useServerless.allowPublic
    )
        vpcRequiringFeatures.push("openSearch.useServerless (allowPublic=false)");
    if (config.app.pipelines.usePreviewPcPotreeViewer.enabled)
        vpcRequiringFeatures.push("pipelines.usePreviewPcPotreeViewer");
    if (config.app.pipelines.useSplatToolbox.enabled)
        vpcRequiringFeatures.push("pipelines.useSplatToolbox");
    if (config.app.pipelines.useRapidPipeline.useEcs.enabled)
        vpcRequiringFeatures.push("pipelines.useRapidPipeline.useEcs");
    if (config.app.pipelines.useRapidPipeline.useEks.enabled)
        vpcRequiringFeatures.push("pipelines.useRapidPipeline.useEks");
    if (config.app.pipelines.useModelOps.enabled)
        vpcRequiringFeatures.push("pipelines.useModelOps");
    if (config.app.pipelines.useIsaacLabTraining.enabled)
        vpcRequiringFeatures.push("pipelines.useIsaacLabTraining");
    if (config.app.pipelines.usePreview3dThumbnail.enabled)
        vpcRequiringFeatures.push("pipelines.usePreview3dThumbnail");
    if (config.app.pipelines.useMediaPreviews.enabled)
        vpcRequiringFeatures.push("pipelines.useMediaPreviews");
    //The Batch tier runs in the isolated pipeline subnets and exists only in an enabled pipeline (the VPC
    //builder keys its endpoints the same way), so the sub-flag on a disabled pipeline demands nothing.
    if (
        config.app.pipelines.useConversion3dBasic.enabled &&
        config.app.pipelines.useConversion3dBasic.batchTier.enabled
    )
        vpcRequiringFeatures.push("pipelines.useConversion3dBasic.batchTier");
    //The Fargate render branch exists only in an enabled pipeline (the VPC builder keys its endpoints
    //the same way), so the sub-flag on a disabled pipeline demands nothing.
    if (
        config.app.pipelines.useSystemGenAiMetadata.enabled &&
        config.app.pipelines.useSystemGenAiMetadata.useFargateRenderer
    )
        vpcRequiringFeatures.push("pipelines.useSystemGenAiMetadata.useFargateRenderer");
    if (config.app.pipelines.useNvidiaCosmos.enabled)
        vpcRequiringFeatures.push("pipelines.useNvidiaCosmos");
    if (config.app.pipelines.useNvidiaCosmos3.enabled)
        vpcRequiringFeatures.push("pipelines.useNvidiaCosmos3");
    if (config.app.pipelines.useNvidiaGr00t.enabled)
        vpcRequiringFeatures.push("pipelines.useNvidiaGr00t");
    if (config.app.pipelines.useNvidiaFoundationFlow.enabled)
        vpcRequiringFeatures.push("pipelines.useNvidiaFoundationFlow");
    if (config.app.pipelines.useImageTo3d?.enabled)
        vpcRequiringFeatures.push("pipelines.useImageTo3d");
    if (config.app.pipelines.useConversionCoordinateTransform.enabled)
        vpcRequiringFeatures.push("pipelines.useConversionCoordinateTransform");
    if (config.app.pipelines.useCogConversion?.enabled)
        vpcRequiringFeatures.push("pipelines.useCogConversion");
    if (config.app.pipelines.useGenAiVideoSopBom.enabled)
        vpcRequiringFeatures.push("pipelines.useGenAiVideoSopBom");
    if (config.app.pipelines.useGenAiCadStepAgent.enabled)
        vpcRequiringFeatures.push("pipelines.useGenAiCadStepAgent");
    // The zipArchive pipeline of Download as Zip runs on AWS Batch Fargate in the isolated pipeline subnets.
    if (config.app.pipelines.useZipDownloads.enabled)
        vpcRequiringFeatures.push("pipelines.useZipDownloads");
    vpcRequiringFeatures.push(...addonVpcRequiringFeatures(config));

    if (vpcRequiringFeatures.length > 0 && !config.app.useGlobalVpc.enabled) {
        throw new Error(
            "Configuration Error: app.useGlobalVpc.enabled must be true because the following " +
                "enabled feature(s) require a VPC: " +
                vpcRequiringFeatures.join(", ") +
                ". Set app.useGlobalVpc.enabled to true, or disable these features."
        );
    }

    // The per-type checks below (can each listed type hold the job: Cosmos 3 GPU counts, the GPU families
    // GR00T N1.7 cannot run on, FoundationFlow's GPU family and size) read the lists as written, as the
    // ConfigBuilder does; the checks on the pool a compute environment gets read the lists
    // checkGpuInstanceTypeOfferings() leaves.
    const c3Written = config.app.pipelines.useNvidiaCosmos3?.modelsOmni;
    const writtenGpuLists = {
        nano16B: c3Written?.nano16B?.instanceTypes,
        super64B: c3Written?.super64B?.instanceTypes,
        superText2Image64B: c3Written?.superText2Image64B?.instanceTypes,
        superImage2Video64B: c3Written?.superImage2Video64B?.instanceTypes,
        gr00tN1_7_3B:
            config.app.pipelines.useNvidiaGr00t?.modelsFinetune?.gr00tN1_7_3B?.instanceTypes,
        foundationFlow: config.app.pipelines.useNvidiaFoundationFlow?.instanceTypes,
        nanoReason16B: c3Written?.nanoReason16B?.instanceTypes,
        edge4B: c3Written?.edge4B?.instanceTypes,
        edgeReason4B: c3Written?.edgeReason4B?.instanceTypes,
    };
    // GPU instance type lists that name no type, or some types, the deployment Region does not offer.
    const droppedGpuTypes = checkGpuInstanceTypeOfferings(config);

    // Cosmos Predict/Transfer validation
    if (config.app.pipelines.useNvidiaCosmos.enabled) {
        const cosmosModels = config.app.pipelines.useNvidiaCosmos.modelsPredict;
        const cosmosTransferModels = config.app.pipelines.useNvidiaCosmos.modelsTransfer;
        const cosmosReasonModels = config.app.pipelines.useNvidiaCosmos.modelsReason;
        const anyModelEnabled =
            cosmosModels.text2world2B_v2.enabled ||
            cosmosModels.video2world2B_v2.enabled ||
            cosmosModels.text2world14B_v2.enabled ||
            cosmosModels.video2world14B_v2.enabled ||
            (cosmosTransferModels?.transfer2B?.enabled ?? false) ||
            (cosmosReasonModels?.reason2B?.enabled ?? false) ||
            (cosmosReasonModels?.reason8B?.enabled ?? false);

        if (!anyModelEnabled) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos is enabled but no model types are enabled. " +
                    "Enable at least one model in useNvidiaCosmos.modelsPredict, modelsTransfer, or modelsReason."
            );
        }

        validateHuggingFaceTokenSource(
            "useNvidiaCosmos",
            config.app.pipelines.useNvidiaCosmos,
            true
        );

        if (
            cosmosModels.text2world2B_v2.enabled &&
            (!cosmosModels.text2world2B_v2.instanceTypes ||
                cosmosModels.text2world2B_v2.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsPredict.text2world2B_v2.instanceTypes must be a non-empty array."
            );
        }

        if (
            cosmosModels.video2world2B_v2.enabled &&
            (!cosmosModels.video2world2B_v2.instanceTypes ||
                cosmosModels.video2world2B_v2.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsPredict.video2world2B_v2.instanceTypes must be a non-empty array."
            );
        }

        if (
            cosmosModels.text2world14B_v2.enabled &&
            (!cosmosModels.text2world14B_v2.instanceTypes ||
                cosmosModels.text2world14B_v2.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsPredict.text2world14B_v2.instanceTypes must be a non-empty array."
            );
        }

        if (
            cosmosModels.video2world14B_v2.enabled &&
            (!cosmosModels.video2world14B_v2.instanceTypes ||
                cosmosModels.video2world14B_v2.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsPredict.video2world14B_v2.instanceTypes must be a non-empty array."
            );
        }

        if (
            cosmosTransferModels?.transfer2B?.enabled &&
            (!cosmosTransferModels.transfer2B.instanceTypes ||
                cosmosTransferModels.transfer2B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsTransfer.transfer2B.instanceTypes must be a non-empty array."
            );
        }

        if (
            cosmosReasonModels?.reason2B?.enabled &&
            (!cosmosReasonModels.reason2B.instanceTypes ||
                cosmosReasonModels.reason2B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsReason.reason2B.instanceTypes must be a non-empty array."
            );
        }

        if (
            cosmosReasonModels?.reason8B?.enabled &&
            (!cosmosReasonModels.reason8B.instanceTypes ||
                cosmosReasonModels.reason8B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos.modelsReason.reason8B.instanceTypes must be a non-empty array."
            );
        }
    }

    for (const { key, replacement } of enabledDeprecatedCosmos2Keys(config.app.pipelines)) {
        console.warn(`Configuration Warning: ${cosmos2DeprecationMessage(key, replacement)}`);
    }

    if (config.app.pipelines.useNvidiaCosmos3.enabled) {
        const c3 = config.app.pipelines.useNvidiaCosmos3.modelsOmni;
        const anyC3Enabled =
            c3?.nano16B?.enabled ||
            c3?.super64B?.enabled ||
            c3?.superText2Image64B?.enabled ||
            c3?.superImage2Video64B?.enabled ||
            c3?.edge4B?.enabled ||
            c3?.edgeReason4B?.enabled ||
            c3?.nanoReason16B?.enabled;
        if (!anyC3Enabled) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos3 is enabled but no model variants are enabled. " +
                    "Enable at least one model in useNvidiaCosmos3.modelsOmni."
            );
        }
        validateHuggingFaceTokenSource(
            "useNvidiaCosmos3",
            config.app.pipelines.useNvidiaCosmos3,
            true
        );
        if (
            c3?.nano16B?.enabled &&
            (!c3.nano16B.instanceTypes || c3.nano16B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes must be a non-empty array."
            );
        }
        if (
            c3?.super64B?.enabled &&
            (!c3.super64B.instanceTypes || c3.super64B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos3.modelsOmni.super64B.instanceTypes must be a non-empty array."
            );
        }
        if (
            c3?.superText2Image64B?.enabled &&
            (!c3.superText2Image64B.instanceTypes ||
                c3.superText2Image64B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes must be a non-empty array."
            );
        }
        if (
            c3?.superImage2Video64B?.enabled &&
            (!c3.superImage2Video64B.instanceTypes ||
                c3.superImage2Video64B.instanceTypes.length === 0)
        ) {
            throw new Error(
                "Configuration Error: useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes must be a non-empty array."
            );
        }
        for (const name of ["edge4B", "edgeReason4B", "nanoReason16B"] as const) {
            const block = c3?.[name];
            if (
                block?.enabled &&
                (!Array.isArray(block.instanceTypes) || block.instanceTypes.length === 0)
            ) {
                throw new Error(
                    `Configuration Error: useNvidiaCosmos3.modelsOmni.${name}.instanceTypes must be a non-empty array.`
                );
            }
        }
        // The Edge keys share one compute environment, and so do nano16B and nanoReason16B, so each
        // pool is the intersection of its enabled keys' lists, as for the Super tier below.
        for (const [tier, names] of [
            ["Edge", ["edge4B", "edgeReason4B"]],
            ["Nano", ["nano16B", "nanoReason16B"]],
        ] as const) {
            const enabled = names
                .filter((name) => c3?.[name]?.enabled)
                .map((name) => [name, c3?.[name]?.instanceTypes] as [string, string[] | undefined]);
            if (
                enabled.length > 1 &&
                intersectInstanceTypes(enabled.map(([, list]) => list)).length === 0
            ) {
                // A list checkGpuInstanceTypeOfferings() rewrote is compared as rewritten, and the error
                // says so, as for the Super variants below.
                const leftOut = enabled
                    .map(
                        ([name]) =>
                            [name, droppedGpuTypes[`useNvidiaCosmos3.modelsOmni.${name}`]] as const
                    )
                    .filter(([, types]) => types && types.length > 0);
                const filtered = leftOut.length
                    ? ` These are the lists after VAMS left out the types ${
                          config.env.region
                      } does not offer (${leftOut
                          .map(([name, types]) => `${name}: ${types!.join(", ")}`)
                          .join("; ")}).`
                    : "";
                throw new Error(
                    `Configuration Error: the enabled useNvidiaCosmos3.modelsOmni ${tier} keys share one ` +
                        `AWS Batch compute environment, and their instanceTypes have no type in common: ` +
                        enabled
                            .map(([name, list]) => `${name}=[${(list || []).join(", ")}]`)
                            .join("; ") +
                        `.${filtered} Give them at least one instance type in common.`
                );
            }
        }
        // The enabled Super variants share ONE compute environment, so its instance pool is the
        // intersection of their lists (see intersectInstanceTypes). Disjoint lists leave no type any
        // variant permits, which would render a compute environment that can launch nothing and whose
        // jobs sit RUNNABLE forever without an error. Rejected here, naming each list, because the
        // symptom gives no hint that two unrelated config blocks are what disagree.
        const enabledSuperInstanceTypes: Array<[string, string[] | undefined]> = [];
        if (c3?.super64B?.enabled) {
            enabledSuperInstanceTypes.push(["super64B", c3.super64B.instanceTypes]);
        }
        if (c3?.superText2Image64B?.enabled) {
            enabledSuperInstanceTypes.push([
                "superText2Image64B",
                c3.superText2Image64B.instanceTypes,
            ]);
        }
        if (c3?.superImage2Video64B?.enabled) {
            enabledSuperInstanceTypes.push([
                "superImage2Video64B",
                c3.superImage2Video64B.instanceTypes,
            ]);
        }
        // A list checkGpuInstanceTypeOfferings() rewrote is compared as rewritten, and the error says so.
        const superLeftOut = enabledSuperInstanceTypes
            .map(
                ([name]) => [name, droppedGpuTypes[`useNvidiaCosmos3.modelsOmni.${name}`]] as const
            )
            .filter(([, types]) => types && types.length > 0);
        const supersFiltered = superLeftOut.length
            ? ` These are the lists after VAMS left out the types ${
                  config.env.region
              } does not offer (${superLeftOut
                  .map(([name, types]) => `${name}: ${types!.join(", ")}`)
                  .join("; ")}).`
            : "";
        if (
            enabledSuperInstanceTypes.length > 1 &&
            intersectInstanceTypes(enabledSuperInstanceTypes.map(([, list]) => list)).length === 0
        ) {
            throw new Error(
                `Configuration Error: the enabled useNvidiaCosmos3.modelsOmni Super variants share one ` +
                    `AWS Batch compute environment, and their instanceTypes have no type in common: ` +
                    enabledSuperInstanceTypes
                        .map(([name, list]) => `${name}=[${(list || []).join(", ")}]`)
                        .join("; ") +
                    `.${supersFiltered} Give them at least one instance type in common, or enable only one ` +
                    `Super variant per deployment.`
            );
        }
        // Every tier's instance types must be able to hold the GPUs its jobs reserve, checked on the lists
        // as written.
        if (c3?.nano16B?.enabled) {
            validateInstanceTypeGpuCount(
                writtenGpuLists.nano16B,
                COSMOS3_NANO_GPU_COUNT,
                "useNvidiaCosmos3.modelsOmni.nano16B.instanceTypes"
            );
        }
        if (c3?.super64B?.enabled) {
            validateInstanceTypeGpuCount(
                writtenGpuLists.super64B,
                COSMOS3_SUPER_GPU_COUNT,
                "useNvidiaCosmos3.modelsOmni.super64B.instanceTypes"
            );
        }
        if (c3?.superText2Image64B?.enabled) {
            validateInstanceTypeGpuCount(
                writtenGpuLists.superText2Image64B,
                COSMOS3_SUPER_GPU_COUNT,
                "useNvidiaCosmos3.modelsOmni.superText2Image64B.instanceTypes"
            );
        }
        if (c3?.superImage2Video64B?.enabled) {
            validateInstanceTypeGpuCount(
                writtenGpuLists.superImage2Video64B,
                COSMOS3_SUPER_GPU_COUNT,
                "useNvidiaCosmos3.modelsOmni.superImage2Video64B.instanceTypes"
            );
        }
        if (c3?.nanoReason16B?.enabled) {
            validateInstanceTypeGpuCount(
                writtenGpuLists.nanoReason16B,
                COSMOS3_NANO_GPU_COUNT,
                "useNvidiaCosmos3.modelsOmni.nanoReason16B.instanceTypes"
            );
        }
        for (const name of ["edge4B", "edgeReason4B"] as const) {
            if (c3?.[name]?.enabled) {
                validateInstanceTypeGpuCount(
                    writtenGpuLists[name],
                    COSMOS3_EDGE_GPU_COUNT,
                    `useNvidiaCosmos3.modelsOmni.${name}.instanceTypes`
                );
                validateCosmos3EdgeInstanceTypeSize(
                    writtenGpuLists[name],
                    `useNvidiaCosmos3.modelsOmni.${name}.instanceTypes`
                );
            }
        }
    }

    // Gr00t Fine-Tuning validation
    if (config.app.pipelines.useNvidiaGr00t.enabled) {
        const model = config.app.pipelines.useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B;
        if (!model?.enabled) {
            throw new Error(
                "Configuration Error: useNvidiaGr00t is enabled but no model types are enabled. " +
                    "Enable useNvidiaGr00t.modelsFinetune.gr00tN1_7_3B."
            );
        }

        //GR00T N1.7 downloads nvidia/GR00T-N1.7-3B and its gated nvidia/Cosmos-Reason2-2B backbone from Hugging
        //Face, so the token's account must have accepted that model's licence.
        validateHuggingFaceTokenSource("useNvidiaGr00t", config.app.pipelines.useNvidiaGr00t, true);

        const key = "gr00tN1_7_3B";
        if (!Array.isArray(model.instanceTypes) || model.instanceTypes.length === 0) {
            throw new Error(
                `Configuration Error: useNvidiaGr00t.modelsFinetune.${key}.instanceTypes must be a non-empty array.`
            );
        }
        if (typeof model.maxVCpus !== "number" || !(model.maxVCpus > 0)) {
            throw new Error(
                `Configuration Error: useNvidiaGr00t.modelsFinetune.${key}.maxVCpus must be a number greater than 0.`
            );
        }
        // On the list as written (see writtenGpuLists), as the ConfigBuilder reads it.
        const unsuited = (writtenGpuLists.gr00tN1_7_3B ?? []).filter(
            (t) =>
                typeof t === "string" &&
                GR00T_N1_7_UNSUITED_GPU_FAMILIES[t.split(".")[0]] !== undefined
        );
        if (unsuited.length > 0) {
            const named = unsuited
                .map((t) => `${t} (${GR00T_N1_7_UNSUITED_GPU_FAMILIES[t.split(".")[0]]})`)
                .join(", ");
            throw new Error(
                `Configuration Error: useNvidiaGr00t.modelsFinetune.${key}.instanceTypes includes ${named}. ` +
                    `GR00T N1.7 fine-tuning needs one NVIDIA GPU of the Ampere generation or newer with 40 GB ` +
                    `of memory or more (Isaac-GR00T's hardware recommendation, and the image's prebuilt ` +
                    `flash-attn wheel). Remove them, and use g6e (L40S, 48 GB), p4d or p4de (A100) or p5 ` +
                    `(H100) types where the Region offers them.`
            );
        }
    }

    // NVIDIA FoundationFlow validation: the licence acknowledgement, the instance types and maxVCpus, and
    // the Hugging Face token its checkpoint download needs (the model is gated on Hugging Face).
    if (config.app.pipelines.useNvidiaFoundationFlow.enabled) {
        // On the list as written (see writtenGpuLists).
        validateFoundationFlowConfig(
            {
                ...config.app.pipelines.useNvidiaFoundationFlow,
                instanceTypes: writtenGpuLists.foundationFlow,
            },
            config.env.partition ?? ""
        );
        validateHuggingFaceTokenSource(
            "useNvidiaFoundationFlow",
            config.app.pipelines.useNvidiaFoundationFlow,
            true
        );
    }

    // Image to 3D validation
    if (config.app.pipelines.useImageTo3d?.enabled) {
        const imageTo3dModels = config.app.pipelines.useImageTo3d.models;
        const anyImageTo3dModelEnabled =
            imageTo3dModels?.sam3d?.enabled ||
            imageTo3dModels?.stable3dgen?.enabled ||
            imageTo3dModels?.trellis2?.enabled ||
            imageTo3dModels?.triposr?.enabled ||
            imageTo3dModels?.step1x3d?.enabled ||
            imageTo3dModels?.hunyuan3d?.enabled ||
            imageTo3dModels?.blenderagent?.enabled;

        if (!anyImageTo3dModelEnabled) {
            throw new Error(
                "Configuration Error: useImageTo3d is enabled but no models are enabled. " +
                    "Enable at least one model in useImageTo3d.models."
            );
        }

        // The Blender agent downloads only ungated weights and gets no token, so a deployment that
        // enables it alone needs none. Any other enabled model needs the token.
        const imageTo3dNeedsToken = Object.entries(imageTo3dModels ?? {}).some(
            ([modelKey, model]) =>
                modelKey !== "blenderagent" && (model as { enabled?: boolean })?.enabled === true
        );
        validateHuggingFaceTokenSource(
            "useImageTo3d",
            config.app.pipelines.useImageTo3d,
            imageTo3dNeedsToken
        );

        if (
            !config.app.pipelines.useImageTo3d.instanceTypes ||
            config.app.pipelines.useImageTo3d.instanceTypes.length === 0
        ) {
            throw new Error(
                "Configuration Error: useImageTo3d.instanceTypes must be a non-empty array."
            );
        }

        validateImageTo3dModelCacheGeneration(config.app.pipelines.useImageTo3d);

        // The Blender agent reasons with a Bedrock foundation model, and which models an account may invoke
        // differs by partition and by entitlement -- the same position as the labeling pipeline's model id,
        // handled the same way: the commercial template carries a model id, the restricted-partition
        // templates ship it empty, and an inference-profile prefix the partition does not offer is
        // rejected (validateBedrockProfilePrefix).
        const agent = imageTo3dModels?.blenderagent;
        if (agent?.enabled) {
            const agentModelId = (agent.bedrockModelId ?? "").trim();
            if (agentModelId === "" || agentModelId === "UNDEFINED") {
                throw new Error(
                    `Configuration Error: useImageTo3d.models.blenderagent.bedrockModelId must be set when ` +
                        `the Blender agent is enabled. Foundation model availability differs by partition ` +
                        `and account, so VAMS does not assume one. Set it to a model id or inference-profile ` +
                        `id your account is entitled to that accepts image input (the commercial template ` +
                        `ships global.openai.gpt-6-astra).`
                );
            }
            validateBedrockProfilePrefix(
                "useImageTo3d.models.blenderagent.bedrockModelId",
                agentModelId,
                config.env.partition
            );
            if (
                agent.useStabilityImageEditing &&
                !(config.env.partition === "aws" && config.env.region.startsWith("us-"))
            ) {
                throw new Error(
                    `Configuration Error: useImageTo3d.models.blenderagent.useStabilityImageEditing cannot be ` +
                        `enabled in region ${config.env.region}. The Stability AI image-editing models run on ` +
                        `Amazon Bedrock only through their us. inference profiles, in the commercial ` +
                        `partition's US Regions. Set it to false; the agent then textures from the ` +
                        `photographs alone.`
                );
            }
        }

        if (
            isOutsideHunyuan3dLicenceTerritory(config.env.region) &&
            imageTo3dModels?.hunyuan3d?.enabled
        ) {
            throw new Error(
                `Configuration Error: useImageTo3d.models.hunyuan3d cannot be enabled in region ` +
                    `${config.env.region}. The Tencent Hunyuan 3D 2.0 Community License Agreement grants ` +
                    `no licence in the European Union, the United Kingdom or South Korea. Disable the ` +
                    `model or deploy in a region inside the licence Territory.`
            );
        }
    }

    //RapidPipeline EKS cluster version. eks.KubernetesVersion.of() accepts any string, so a malformed
    //value synthesizes cleanly and then fails partway through creating the EKS control plane. Only the
    //shape is checked: pinning a list of known minors here would block adopting a newly released
    //Kubernetes version without a code change.
    if (config.app.pipelines.useRapidPipeline.useEks.enabled) {
        const eksClusterVersion = config.app.pipelines.useRapidPipeline.useEks.eksClusterVersion;
        if (typeof eksClusterVersion !== "string" || !/^1\.\d{2,}$/.test(eksClusterVersion)) {
            throw new Error(
                "Configuration Error: pipelines.useRapidPipeline.useEks.eksClusterVersion must be an " +
                    'Amazon EKS Kubernetes minor version of the form "1.NN" (for example "1.31"). ' +
                    `Received: ${JSON.stringify(eksClusterVersion)}`
            );
        }

        // The job timeout sits in the middle of a three-link chain and every link is enforced somewhere
        // else, so an inconsistent value produces a wrong OUTCOME rather than an error: the state machine
        // derives its poll ceiling from this value, the Kubernetes pod's activeDeadlineSeconds is set
        // from it, and the run it allows must fit in the state machine's own timeout, which the
        // registered pipeline's taskTimeout (the parent workflow's wait) outlasts. A pod allowed to
        // outlive the poll makes the execution report FAILED while the pod keeps writing output; a run
        // allowed to outlive the state machine is stopped before PipelineEnd reports it, and the parent
        // workflow then waits out its taskTimeout. The maximum sits below the largest value that fits,
        // which leaves the run room for Lambda retries.
        const jobTimeout = config.app.pipelines.useRapidPipeline.useEks.jobTimeout;
        if (typeof jobTimeout !== "number" || !Number.isInteger(jobTimeout) || jobTimeout <= 0) {
            throw new Error(
                "Configuration Error: pipelines.useRapidPipeline.useEks.jobTimeout must be a positive " +
                    `integer number of seconds. Received: ${JSON.stringify(jobTimeout)}`
            );
        }
        const worstCaseRunSeconds = rapidPipelineEksWorstCaseRunSeconds(jobTimeout);
        if (worstCaseRunSeconds > RAPID_PIPELINE_EKS_STATE_MACHINE_TIMEOUT_SECONDS) {
            throw new Error(
                `Configuration Error: pipelines.useRapidPipeline.useEks.jobTimeout (${jobTimeout}s) ` +
                    `lets a pipeline run take up to ${worstCaseRunSeconds}s, longer than the ` +
                    `${RAPID_PIPELINE_EKS_STATE_MACHINE_TIMEOUT_SECONDS}s timeout of the pipeline's ` +
                    `state machine, which would stop the run before it reports its outcome to the ` +
                    `parent workflow. Lower jobTimeout to at most ` +
                    `${RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS}.`
            );
        }
        if (jobTimeout > RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS) {
            throw new Error(
                `Configuration Error: pipelines.useRapidPipeline.useEks.jobTimeout (${jobTimeout}s) ` +
                    `exceeds the ${RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS}s maximum job runtime. ` +
                    `Lower jobTimeout to at most ${RAPID_PIPELINE_EKS_MAX_JOB_TIMEOUT_SECONDS}.`
            );
        }
    }

    // Container image URIs for the Marketplace-sourced pipelines. Every template ships the literal
    // placeholder, and it is passed straight to `ecs.ContainerImage.fromRegistry`, so an unedited value
    // deploys cleanly and fails only when a job tries to pull it — one deploy plus one failed execution
    // later. Checked per pipeline so only an ENABLED one is required to have a real image.
    const containerImagePipelines: [
        string,
        { enabled?: boolean; ecrContainerImageURI?: string }
    ][] = [
        ["pipelines.useRapidPipeline.useEcs", config.app.pipelines.useRapidPipeline?.useEcs],
        ["pipelines.useRapidPipeline.useEks", config.app.pipelines.useRapidPipeline?.useEks],
        ["pipelines.useModelOps", config.app.pipelines.useModelOps],
    ];
    for (const [configPath, pipeline] of containerImagePipelines) {
        if (!pipeline?.enabled) continue;
        const uri = pipeline.ecrContainerImageURI ?? "";
        // The angle-bracket tokens the shipped templates use, matched individually so the message can
        // say which one is still in place.
        const remainingPlaceholders = [
            "<ACCOUNTID>",
            "<REGION>",
            "<ECR-REPOSITORY>",
            "<IMAGE-ID>",
            "<IMAGE-TAG>",
        ].filter((token) => uri.includes(token));
        if (uri.trim() === "" || remainingPlaceholders.length > 0) {
            throw new Error(
                `Configuration Error: ${configPath} is enabled but ecrContainerImageURI is not set to a ` +
                    `real image. ${
                        uri.trim() === ""
                            ? "The value is empty."
                            : `It still contains the template placeholder(s) ${remainingPlaceholders.join(
                                  ", "
                              )}.`
                    } This pipeline runs a licensed container from AWS Marketplace; subscribe to it and ` +
                    `set the image URI before deploying, or disable the pipeline.`
            );
        }
    }

    //The system GenAI metadata pipeline: its Lambda-renderer ceilings, its models and its inference
    //settings. Every model id is checked by validateSystemGenAiModelId: the id format (an ARN is
    //refused, because the id is also the function's grant) and the cross-Region inference-profile
    //prefix, which is partition-specific (BEDROCK_INFERENCE_PROFILE_PREFIXES). The IAM grant is derived
    //by stripping the prefix, so a prefix from another partition yields both a model that does not
    //exist and a grant that does not match it. A bare in-Region id is valid everywhere.
    const systemGenAiModels = config.app.pipelines.useSystemGenAiMetadata.bedrockModels;
    const analysisModelId = systemGenAiModels.analysisModelId ?? "";
    const textModelId = systemGenAiModels.textModelId ?? "";
    const genAiAnalysisOn =
        config.app.pipelines.useSystemGenAiMetadata.enabled &&
        config.app.pipelines.useSystemGenAiMetadata.useGenAiAnalysis;
    if (config.app.pipelines.useSystemGenAiMetadata.enabled) {
        const limits = config.app.pipelines.useSystemGenAiMetadata.lambdaLimits;
        const limitChecks: Array<[string, unknown]> = [
            ["maxInputFileSizeMb", limits.maxInputFileSizeMb],
            ["maxPointCloudPoints", limits.maxPointCloudPoints],
        ];
        for (const [field, value] of limitChecks) {
            if (typeof value !== "number" || !Number.isInteger(value) || value <= 0) {
                throw new Error(
                    `Configuration Error: pipelines.useSystemGenAiMetadata.lambdaLimits.${field} must be ` +
                        `a positive integer. Received: ${JSON.stringify(value)}`
                );
            }
        }
    }
    //The analysis model is required only by the GenAI layer: an attributes-only pipeline
    //(useGenAiAnalysis false) names no analysis model and makes no Converse call.
    if (genAiAnalysisOn) {
        if (typeof analysisModelId !== "string" || analysisModelId.trim() === "") {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata is enabled with useGenAiAnalysis " +
                    "but bedrockModels.analysisModelId is empty. Set a vision-capable model id or inference " +
                    "profile available in this partition and Region, or set useGenAiAnalysis to false for an " +
                    "attributes-only pipeline (the EU Sovereign Cloud template ships that way because no " +
                    "model is verified there)."
            );
        }
        validateSystemGenAiModelId(
            "pipelines.useSystemGenAiMetadata.bedrockModels.analysisModelId",
            analysisModelId,
            config.env.partition
        );
        //Empty means the text-only requests go to the analysis model.
        if (typeof textModelId !== "string") {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.textModelId must be " +
                    `a model id string, or empty to use the analysis model. Received: ${JSON.stringify(
                        textModelId
                    )}`
            );
        }
        if (textModelId.trim() !== "") {
            validateSystemGenAiModelId(
                "pipelines.useSystemGenAiMetadata.bedrockModels.textModelId",
                textModelId,
                config.env.partition
            );
        }
    }
    //The inference settings and the image flag reach every analysis request, so they are checked
    //whenever the pipeline is deployed, not only while the GenAI layer is on. So is the embedding
    //model's id, which the embedding function is granted whether or not vector search is on; its
    //family and width are checked with vector search below.
    if (config.app.pipelines.useSystemGenAiMetadata.enabled) {
        const embeddingModelId = systemGenAiModels.embeddingModelId;
        if (typeof embeddingModelId === "string" && embeddingModelId.trim() !== "") {
            validateSystemGenAiModelId(
                "pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId",
                embeddingModelId,
                config.env.partition
            );
        }
        if (typeof systemGenAiModels.analysisModelSupportsImages !== "boolean") {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels." +
                    "analysisModelSupportsImages must be true or false. Received: " +
                    JSON.stringify(systemGenAiModels.analysisModelSupportsImages)
            );
        }
        const inference = systemGenAiModels.inference;
        const maxTokens = inference.maxTokens;
        if (
            typeof maxTokens !== "number" ||
            !Number.isInteger(maxTokens) ||
            maxTokens < SYSTEM_GENAI_MIN_MAX_TOKENS ||
            maxTokens > SYSTEM_GENAI_MAX_MAX_TOKENS
        ) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.inference.maxTokens " +
                    `must be an integer between ${SYSTEM_GENAI_MIN_MAX_TOKENS} and ` +
                    `${SYSTEM_GENAI_MAX_MAX_TOKENS}. Received: ${JSON.stringify(maxTokens)}`
            );
        }
        const temperature = inference.temperature;
        if (
            temperature !== null &&
            (typeof temperature !== "number" ||
                !Number.isFinite(temperature) ||
                temperature < 0 ||
                temperature > 1)
        ) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.inference." +
                    "temperature must be a number between 0 and 1, or null to send no temperature " +
                    `(for a model that rejects the parameter). Received: ${JSON.stringify(
                        temperature
                    )}`
            );
        }
        //A model that refuses a temperature fails every analysis request that carries one, so a
        //number with such a model is refused here rather than at the first invocation.
        if (genAiAnalysisOn && typeof temperature === "number") {
            const refusing = (
                [
                    ["analysisModelId", analysisModelId],
                    ["textModelId", textModelId],
                ] as const
            ).find(([, id]) => bedrockModelRejectsTemperature(id));
            if (refusing) {
                throw new Error(
                    "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.inference." +
                        `temperature is ${temperature}, but bedrockModels.${refusing[0]} is ` +
                        `"${refusing[1]}", a model that refuses a temperature: Amazon Bedrock answers ` +
                        '"`temperature` is deprecated for this model" and every analysis request fails. ' +
                        "Set bedrockModels.inference.temperature to null to send no temperature."
                );
            }
        }
    }
    //The use-case form is a property of the model id, not of the pipeline state, so the warning is
    //printed for a disabled pipeline too (the shipped GovCloud template is that case).
    const anthropicModelFields = (
        [
            ["analysisModelId", analysisModelId],
            ["textModelId", textModelId],
        ] as const
    )
        .filter(([, id]) => typeof id === "string" && id.includes("anthropic."))
        .map(([field]) => `pipelines.useSystemGenAiMetadata.bedrockModels.${field}`);
    if (anthropicModelFields.length > 0) {
        console.warn(
            `Configuration Warning: ${anthropicModelFields.join(" and ")} names an ` +
                "Anthropic model. Anthropic requires a one-time use-case form per AWS organization " +
                "before the first invocation; until it is submitted, executions end FAILED with " +
                "BedrockAccessDenied while file attributes are still written."
        );
    }

    // The Video SOP/BOM byte caps are constants sized together with the Fargate job's ephemeral volume,
    // so the pair is checked on every load, enabled or not: a constant edit cannot ship without the
    // matching volume.
    assertVideoSopBomCapsFitVolume(
        VIDEO_SOP_BOM_MAX_VIDEO_FILE_SIZE_MB,
        VIDEO_SOP_BOM_MAX_TOTAL_INPUT_SIZE_MB,
        VIDEO_SOP_BOM_EPHEMERAL_STORAGE_GIB
    );

    // The Video SOP/BOM Extraction pipeline calls Amazon Transcribe and Amazon Bedrock from a Fargate
    // container in isolated subnets, reachable only through VPC interface endpoints. Outside the
    // commercial and GovCloud partitions the Transcribe endpoint's availability is unverified and the
    // service-helper has no row for the service, and a missing endpoint does not fail: the container's
    // connect hangs until the run's timeout. The check is authoritative regardless of
    // app.govCloud.enabled, and it runs before the model-id check so an operator enabling the pipeline
    // on a restricted template (which ships the model id empty) is told the pipeline is unavailable
    // rather than sent to fill in a model id.
    if (config.app.pipelines.useGenAiVideoSopBom.enabled) {
        const videoSopBomPartitions = ["aws", "aws-us-gov"];
        if (!videoSopBomPartitions.includes(config.env.partition)) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiVideoSopBom is enabled while deploying to the " +
                    `'${config.env.partition}' partition. The Video SOP/BOM Extraction pipeline is ` +
                    "not validated outside the commercial and GovCloud partitions: Amazon Transcribe " +
                    "endpoint availability is unverified and the service-helper has no row for this " +
                    "partition; a missing endpoint hangs a run until its timeout. Set " +
                    "app.pipelines.useGenAiVideoSopBom.enabled to false."
            );
        }

        validateBedrockModelId(
            "pipelines.useGenAiVideoSopBom",
            config.app.pipelines.useGenAiVideoSopBom.bedrockModelId ?? "",
            config.env.partition
        );

        // The two operator-set caps travel to the pipeline's Lambdas as environment variables and are
        // enforced there, so a value outside the range the pipeline can honour is refused here rather
        // than at the first run. The file-count ceiling is the pipeline's own; the duration ceiling is
        // Amazon Transcribe's 28,800 seconds of audio per job.
        const { maxVideoFiles, maxTotalDurationMinutes } =
            config.app.pipelines.useGenAiVideoSopBom.limits;
        if (
            typeof maxVideoFiles !== "number" ||
            !Number.isInteger(maxVideoFiles) ||
            maxVideoFiles < 1 ||
            maxVideoFiles > 4
        ) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiVideoSopBom.limits.maxVideoFiles must be an " +
                    `integer from 1 to 4 (videos per run). Received: ${JSON.stringify(
                        maxVideoFiles
                    )}`
            );
        }
        if (
            typeof maxTotalDurationMinutes !== "number" ||
            !Number.isInteger(maxTotalDurationMinutes) ||
            maxTotalDurationMinutes < 1 ||
            maxTotalDurationMinutes > 480
        ) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiVideoSopBom.limits.maxTotalDurationMinutes " +
                    "must be an integer from 1 to 480 (minutes of video per run; Amazon Transcribe " +
                    "accepts at most 28,800 seconds of audio per job). Received: " +
                    JSON.stringify(maxTotalDurationMinutes)
            );
        }
    }

    // GenAI CAD STEP agent internet research sends search queries, written by the model from a run's
    // design prompt, to third-party web search engines and fetches public web pages, so the data
    // leaves AWS and the partition. It is always off in the GovCloud and EU Sovereign partitions (and
    // the ISO partitions), whether or not the pipeline is enabled yet, so a value set here cannot turn
    // live later. Like the partition checks above, it does not depend on app.govCloud.enabled.
    if (
        config.app.pipelines.useGenAiCadStepAgent?.allowInternetResearch === true &&
        (resolvedPartition === "aws-us-gov" || resolvedPartition === "aws-eusc" || isIsoPartition)
    ) {
        throw new Error(
            "Configuration Error: app.pipelines.useGenAiCadStepAgent.allowInternetResearch is true " +
                `while deploying to the '${resolvedPartition}' partition. Internet research sends the ` +
                "agent's search queries to third-party web search engines and fetches public web " +
                "pages, outside AWS and outside the partition, so it is always off in the GovCloud " +
                "and EU Sovereign partitions. Set it to false."
        );
    }

    // GenAI CAD STEP agent pipeline. The AgentCore runtime exists only in the commercial partition
    // and needs the CodeBuild-built arm64 image; OpenAI is opt-in through a Secrets Manager secret so
    // the API key never sits in config.json.
    if (config.app.pipelines.useGenAiCadStepAgent?.enabled) {
        const cad = config.app.pipelines.useGenAiCadStepAgent;
        if (cad.runtime !== "agentcore" && cad.runtime !== "fargate") {
            throw new Error(
                `Configuration Error: pipelines.useGenAiCadStepAgent.runtime must be "agentcore" or ` +
                    `"fargate" (got "${cad.runtime}").`
            );
        }
        if (cad.runtime === "agentcore" && resolvedPartition !== "aws") {
            throw new Error(
                'Configuration Error: pipelines.useGenAiCadStepAgent.runtime is "agentcore", but ' +
                    "Amazon Bedrock AgentCore Runtime is offered only in the commercial (aws) " +
                    `partition. This deployment targets ${resolvedPartition}; set runtime to ` +
                    '"fargate".'
            );
        }
        if (cad.runtime === "agentcore" && cad.useCodeBuild !== true) {
            throw new Error(
                'Configuration Error: pipelines.useGenAiCadStepAgent.runtime "agentcore" requires ' +
                    "useCodeBuild to be true. The AgentCore Runtime pulls an arm64 image from Amazon " +
                    "ECR, which the CodeBuild project produces; a local Docker asset build is " +
                    "supported only for the fargate runtime."
            );
        }
        const bedrockModelId = cad.bedrockModelId ?? "";
        if (bedrockModelId.trim() === "") {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent is enabled but bedrockModelId " +
                    "is empty. Set a model id available in this partition and Region."
            );
        }
        validateBedrockProfilePrefix(
            "pipelines.useGenAiCadStepAgent.bedrockModelId",
            bedrockModelId.trim(),
            config.env.partition
        );
        const openAiSecret = cad.openAi?.apiKeySecretArn ?? "";
        const openAiModel = cad.openAi?.modelId ?? "";
        if (openAiSecret.trim() !== "" || openAiModel.trim() !== "") {
            const secretArnPattern =
                /^arn:(aws|aws-us-gov|aws-cn|aws-eusc|aws-iso(-[a-z])?):secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+$/;
            if (!secretArnPattern.test(openAiSecret)) {
                throw new Error(
                    "Configuration Error: pipelines.useGenAiCadStepAgent.openAi.apiKeySecretArn must be " +
                        "an AWS Secrets Manager secret ARN when the OpenAI provider is configured."
                );
            }
            if (openAiModel.trim() === "") {
                throw new Error(
                    "Configuration Error: pipelines.useGenAiCadStepAgent.openAi.modelId must be set " +
                        "when openAi.apiKeySecretArn is set."
                );
            }
        }
        const inRange = (value: number, min: number, max: number) =>
            Number.isInteger(value) && value >= min && value <= max;
        if (!inRange(cad.agentCore.warmSessionSlots, 0, 20)) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.agentCore.warmSessionSlots must " +
                    "be an integer between 0 and 20."
            );
        }
        if (!inRange(cad.agentCore.idleRuntimeSessionTimeoutSeconds, 60, 28800)) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.agentCore." +
                    "idleRuntimeSessionTimeoutSeconds must be an integer between 60 and 28800."
            );
        }
        if (!inRange(cad.agentCore.maxLifetimeSeconds, 60, 28800)) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.agentCore.maxLifetimeSeconds " +
                    "must be an integer between 60 and 28800."
            );
        }
        if (cad.agentCore.idleRuntimeSessionTimeoutSeconds > cad.agentCore.maxLifetimeSeconds) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.agentCore." +
                    "idleRuntimeSessionTimeoutSeconds cannot exceed maxLifetimeSeconds."
            );
        }
        // The run task waits 6600 s on the inner token, inside the workflow's 7200 s outer bound, so
        // the container's own budget has to end before the inner wait does.
        if (!inRange(cad.maxRunSeconds, 300, 6000)) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.maxRunSeconds must be an integer " +
                    "between 300 and 6000 (the run must report before the workflow task's 6600 s wait)."
            );
        }
        const guardrailId = cad.bedrockGuardrail?.guardrailId ?? "";
        const guardrailVersion = cad.bedrockGuardrail?.guardrailVersion ?? "";
        if ((guardrailId.trim() === "") !== (guardrailVersion.trim() === "")) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId and " +
                    "guardrailVersion must be set together (an existing guardrail) or both left empty " +
                    "(the deployment creates a guardrail with a PROMPT_ATTACK input filter)."
            );
        }
        if (guardrailId.trim() !== "" && !/^[a-z0-9]+$/.test(guardrailId.trim())) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailId must " +
                    "be a guardrail id (lower-case letters and digits), not an ARN or a name."
            );
        }
        if (guardrailVersion.trim() !== "" && !/^(DRAFT|[0-9]+)$/.test(guardrailVersion.trim())) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.bedrockGuardrail.guardrailVersion " +
                    'must be a numbered guardrail version or "DRAFT".'
            );
        }
        if (cad.runtime === "agentcore" && cad.maxRunSeconds > cad.agentCore.maxLifetimeSeconds) {
            throw new Error(
                "Configuration Error: pipelines.useGenAiCadStepAgent.maxRunSeconds cannot exceed " +
                    "agentCore.maxLifetimeSeconds; the runtime session would end before the run does."
            );
        }
    }

    //Any configuration warnings/errors checks
    if (
        config.app.assetBuckets.createNewBucket &&
        (!config.app.assetBuckets.defaultNewBucketSyncDatabaseId ||
            config.app.assetBuckets.defaultNewBucketSyncDatabaseId == "" ||
            config.app.assetBuckets.defaultNewBucketSyncDatabaseId == "UNDEFINED")
    ) {
        throw new Error(
            "Configuration Error: Must define a app.assetBuckets.defaultNewBucketSyncDatabaseId if app.assetBuckets.createNewBucke is true"
        );
    }

    //If we aren't creating a new bucket and aren't adding any external asset buckets throw an error
    if (!config.app.assetBuckets.createNewBucket && !config.app.assetBuckets.externalAssetBuckets) {
        throw new Error(
            "Configuration Error: Must define at least a new asset bucket and/or app.assetBuckets.externalAssetBuckets"
        );
    }

    //Validate external asset bucket entries
    if (
        config.app.assetBuckets.externalAssetBuckets &&
        config.app.assetBuckets.externalAssetBuckets.length > 0
    ) {
        validateExternalAssetBuckets(
            config.app.assetBuckets.externalAssetBuckets,
            config.env.partition,
            config.env.account,
            config.env.region
        );
    }

    //Cross-Region external buckets reach the deployment through a per-Region notification stack
    //and, inside the VPC, through an Amazon S3 interface endpoint per bucket Region. Cross-Region
    //AWS PrivateLink to AWS services is offered in the commercial partition only, so the endpoint
    //flag cannot stay on where it cannot be created. The check is on the resolved partition, not
    //app.govCloud.enabled, so a restricted-partition deployment is blocked whatever that flag says.
    const crossRegionBuckets = crossRegionExternalBuckets(
        config.app.assetBuckets.externalAssetBuckets,
        config.env.region
    );
    if (crossRegionBuckets.length > 0) {
        if (config.app.useGlobalVpc.addCrossRegionS3Endpoints && config.env.partition !== "aws") {
            const bucketConfig = crossRegionBuckets[0];
            throw new Error(
                `Configuration Error: app.useGlobalVpc.addCrossRegionS3Endpoints is true, but cross-Region AWS PrivateLink to Amazon S3 is available in the commercial partition only. External bucket ${bucketConfig.bucketArn} is in '${bucketConfig.bucketRegion}' while the deployment is in '${config.env.region}' (${config.env.partition}). Set app.useGlobalVpc.addCrossRegionS3Endpoints to false and provide your own network path from the VPC to Amazon S3 in '${bucketConfig.bucketRegion}'.`
            );
        }
    }
    // The Regions a bucket may be registered in at run time (app.assetBuckets.runtimeRegistration.regions,
    // #1735) other than the deployment Region: the shared run-time bucket sync functions read those
    // buckets, and so do the search and indexer Lambdas, so they need the same path as an external
    // bucket in another Region.
    const runtimeBucketRegions = isRuntimeBucketsEnabled(config)
        ? Array.from(
              new Set(
                  (config.app.assetBuckets.runtimeRegistration?.regions ?? []).filter(
                      (region) => region !== config.env.region
                  )
              )
          )
        : [];
    if (crossRegionBuckets.length > 0 || runtimeBucketRegions.length > 0) {
        // The warning covers every deployment whose asset-reading Lambdas run in the VPC without
        // the cross-Region endpoint: useForAllLambdas, and also the search and indexer Lambdas that
        // searchLambdasInVpc (infra/lib/helper/searchPlacement.ts) places there for a provisioned
        // OpenSearch domain or a private Serverless collection. That helper imports ConfigPublic
        // from this file as a type only, so there is no runtime import cycle.
        if (
            config.app.useGlobalVpc.enabled &&
            searchLambdasInVpc(config) &&
            !config.app.useGlobalVpc.addCrossRegionS3Endpoints
        ) {
            const regions = crossRegionExternalBucketRegions(
                config.app.assetBuckets.externalAssetBuckets,
                config.env.region
            );
            const quoted = (list: string[]) => list.map((region) => `'${region}'`).join(", ");
            const where = [
                regions.length > 0
                    ? `external asset buckets are configured in ${quoted(regions)}`
                    : "",
                runtimeBucketRegions.length > 0
                    ? `buckets may be registered at run time in ${quoted(
                          runtimeBucketRegions
                      )} (app.assetBuckets.runtimeRegistration.regions)`
                    : "",
            ]
                .filter((part) => part !== "")
                .join(" and ");
            // With useForAllLambdas every Lambda is affected and the message reads as it always
            // has; otherwise only the search and indexing Lambdas are in the VPC, so it names them
            // and only their failure.
            const useForAllLambdas = config.app.useGlobalVpc.useForAllLambdas;
            const affected = useForAllLambdas
                ? "app.useGlobalVpc.useForAllLambdas is true and "
                : "the search and indexing Lambdas run in the VPC (provisioned OpenSearch or a private OpenSearch Serverless collection) and ";
            const impact = useForAllLambdas
                ? "uploads, downloads and indexing of those buckets fail"
                : "indexing and search of those buckets fail";
            // getConfig() rejects addCrossRegionS3Endpoints outside the commercial partition when
            // a cross-Region bucket is configured (the error above), so there the only fix is the
            // VPC's own path, and the message must not offer the flag.
            const fix =
                config.env.partition === "aws"
                    ? "turn app.useGlobalVpc.addCrossRegionS3Endpoints on, or give the VPC its own path to Amazon S3 in each of those Regions"
                    : "give the VPC its own path (a NAT gateway, a proxy, or an interface endpoint created outside VAMS) to Amazon S3 in each of those Regions";
            console.warn(
                `Configuration Warning: ${affected}app.useGlobalVpc.addCrossRegionS3Endpoints is false, but ${where}. Lambdas in the VPC's isolated subnets have no route to Amazon S3 in another Region, so ${impact} unless the VPC provides its own path (interface endpoint, NAT gateway or proxy) to Amazon S3 in each of those Regions. To fix it, ${fix}. If records from those buckets have already failed, redrive the file indexer and vector indexer dead-letter queues to their source queues after the path exists; records that used all their retries do not recover on their own.`
            );
        }
    }

    // Validate the default asset bucket (houses all VAMS-managed pipeline template + run I/O data).
    // Exactly one bucket across the deployment is the default. An imported bucket marked
    // isDefault=true is the default (and overrides the created bucket); otherwise the created bucket
    // is the default. At most one external may be marked default, and when no bucket is created one
    // external MUST be marked default.
    const defaultExternalCount = (config.app.assetBuckets.externalAssetBuckets || []).filter(
        (b) => b.isDefault
    ).length;
    if (defaultExternalCount > 1) {
        throw new Error(
            "Configuration Error: at most one app.assetBuckets.externalAssetBuckets entry may set isDefault=true"
        );
    }
    if (!config.app.assetBuckets.createNewBucket && defaultExternalCount === 0) {
        throw new Error(
            "Configuration Error: exactly one app.assetBuckets.externalAssetBuckets entry must set isDefault=true when app.assetBuckets.createNewBucket is false"
        );
    }

    //Validate presigned URL network restriction configuration
    validatePresignedUrlRestrictions(
        config.app.assetBuckets.presignedUrlNetworkRestrictions,
        "app.assetBuckets.presignedUrlNetworkRestrictions"
    );

    //Validate S3 Transfer Acceleration (#1610)
    validateS3TransferAcceleration(config.app.assetBuckets, config.env.partition);
    validateTagSyncedObjects(config.app.assetBuckets);
    validateAssetLayouts(config.app.assetBuckets);
    validateRuntimeBucketRegistration(config);

    if (
        config.app.useGlobalVpc.enabled &&
        config.app.useGlobalVpc.optionalExternalVpcId &&
        config.app.useGlobalVpc.optionalExternalVpcId != "UNDEFINED" &&
        config.app.useGlobalVpc.optionalExternalVpcId != "" &&
        !config.env.loadContextIgnoreVPCStacks
    ) {
        console.warn(
            "Configuration Notice: You have elected to import external VPCs/Subnets. If you see VPC or subnet lookup errors, synthesize the CDK app first with the 'loadContextIgnoreVPCStacks' flag."
        );
    }

    if (config.app.useGlobalVpc.enabled && !config.app.useGlobalVpc.addVpcEndpoints) {
        console.warn(
            "Configuration Warning: This configuration has disabled Add VPC Endpoints. Please manually ensure the VPC used has all nessesary VPC Interface Endpoints to ensure proper VAMS operations."
        );
    }

    if (config.app.useAlb.enabled && config.app.useAlb.usePublicSubnet) {
        console.warn(
            "Configuration Warning: YOU HAVE ENABLED ALB PUBLIC SUBNETS. THIS CAN EXPOSE YOUR STATIC WEBSITE SOLUTION TO THE PUBLIC INTERNET. PLEASE VERIFY THIS IS CORRECT."
        );
    }

    if (!config.app.useWaf) {
        console.warn(
            "Configuration Warning: YOU HAVE DISABLED USING WEB APPLICATION FIREWALL (WAF). ENSURE YOU HAVE OTHER FIREWALL MEASURES IN PLACE TO PREVENT ILLICIT NETWORK ACCESS. PLEASE VERIFY THIS IS CORRECT."
        );
    }

    if (
        config.app.useGlobalVpc.enabled &&
        (!config.app.useGlobalVpc.vpcCidrRange ||
            config.app.useGlobalVpc.vpcCidrRange == "UNDEFINED" ||
            config.app.useGlobalVpc.vpcCidrRange == "") &&
        (!config.app.useGlobalVpc.optionalExternalVpcId ||
            config.app.useGlobalVpc.optionalExternalVpcId == "UNDEFINED" ||
            config.app.useGlobalVpc.optionalExternalVpcId == "")
    ) {
        throw new Error(
            "Configuration Error: Must define either a global VPC Cidr Range or an External VPC ID."
        );
    }

    // Subnet sizing of a VPC that VAMS creates (#2581): each mask in range, the subnets fit the
    // range, no masks with an imported VPC, and a public mask an ALB accepts.
    {
        const subnetMasks = resolveSubnetMasks(config.app.useGlobalVpc);
        const vpcOn = !!config.app.useGlobalVpc.enabled;
        // With the VPC off only the mask range is checked: there are no subnets to place.
        const sizingProblems = validateSubnetSizing({
            vpcCidrRange: vpcOn ? config.app.useGlobalVpc.vpcCidrRange : "",
            zoneCount: vpcAvailabilityZoneCount(config),
            withPrivateAndPublic: vpcHasPrivateAndPublicSubnets(config),
            masks: subnetMasks,
            albUsesPublicSubnets:
                vpcOn && config.app.useAlb.enabled && config.app.useAlb.usePublicSubnet,
            albUsesIsolatedSubnets:
                vpcOn && config.app.useAlb.enabled && !config.app.useAlb.usePublicSubnet,
            externalVpc: vpcOn && usesExternalVpc(config.app.useGlobalVpc),
        });
        if (sizingProblems.length > 0) {
            throw new Error(sizingProblems.join(" "));
        }
        if (!vpcOn && hasCustomSubnetMasks(subnetMasks)) {
            console.warn(
                "Configuration Warning: app.useGlobalVpc.isolatedSubnetCidrMask, privateSubnetCidrMask or publicSubnetCidrMask is set, but app.useGlobalVpc.enabled is false. The masks have no effect."
            );
        }
    }

    if (
        config.app.useGlobalVpc.enabled &&
        config.app.useGlobalVpc.optionalExternalVpcId &&
        config.app.useGlobalVpc.optionalExternalVpcId != "UNDEFINED" &&
        config.app.useGlobalVpc.optionalExternalVpcId != ""
    ) {
        if (
            !config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds ||
            config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds == "UNDEFINED" ||
            config.app.useGlobalVpc.optionalExternalIsolatedSubnetIds == ""
        ) {
            throw new Error(
                "Configuration Error: Must define at least one isolated subnet ID when using an External VPC ID."
            );
        }
    }

    //If using a pipeline that runs in (or reaches an endpoint in) private subnets, make sure Imported VPC has at least one private subnet included
    if (
        config.app.useGlobalVpc.enabled &&
        config.app.useGlobalVpc.optionalExternalVpcId &&
        config.app.useGlobalVpc.optionalExternalVpcId != "UNDEFINED" &&
        config.app.useGlobalVpc.optionalExternalVpcId != ""
    ) {
        if (
            config.app.pipelines.useRapidPipeline.useEcs.enabled ||
            config.app.pipelines.useRapidPipeline.useEks.enabled ||
            config.app.pipelines.useModelOps.enabled ||
            config.app.pipelines.useSplatToolbox.enabled ||
            config.app.pipelines.useIsaacLabTraining.enabled ||
            config.app.pipelines.useNvidiaCosmos.enabled ||
            config.app.pipelines.useNvidiaCosmos3?.enabled ||
            config.app.pipelines.useNvidiaGr00t.enabled ||
            config.app.pipelines.useNvidiaFoundationFlow?.enabled ||
            config.app.pipelines.useImageTo3d?.enabled
        ) {
            if (
                !config.app.useGlobalVpc.optionalExternalPrivateSubnetIds ||
                config.app.useGlobalVpc.optionalExternalPrivateSubnetIds == "UNDEFINED" ||
                config.app.useGlobalVpc.optionalExternalPrivateSubnetIds == ""
            ) {
                throw new Error(
                    "Configuration Error: Must define at least one private subnet ID when using a pipeline that requires private subnets."
                );
            }
        }
    }
    //Cloudfront + ALB neither warning check
    if (!config.app.useCloudFront.enabled && !config.app.useAlb.enabled) {
        console.warn(
            "Configuration Warning: YOU HAVE DISABLED DEPLOYING ANY VAMS FRONT-END WITH CLOUDFRONT OR ALB. THIS WILL BE A API-DRIVEN SOLUTION-ONLY DEPLOYMENT."
        );
    }

    //Cloudfront + ALB check (not more than 1)
    if (config.app.useCloudFront.enabled && config.app.useAlb.enabled) {
        throw new Error(
            "Configuration Error: Must choose either only CloudFront or ALB for static website deployment use (or neither), cannot have both enabled."
        );
    }

    // CloudFront Custom Domain Configuration Validation
    if (config.app.useCloudFront.customDomain.enabled) {
        if (
            !config.app.useCloudFront.customDomain.certificateArn ||
            config.app.useCloudFront.customDomain.certificateArn == "UNDEFINED" ||
            config.app.useCloudFront.customDomain.certificateArn == "" ||
            !config.app.useCloudFront.customDomain.domainHost ||
            config.app.useCloudFront.customDomain.domainHost == "UNDEFINED" ||
            config.app.useCloudFront.customDomain.domainHost == ""
        ) {
            throw new Error(
                "Configuration Error: Cannot use CloudFront custom domain without specifying a valid domain hostname and a ACM Certificate ARN to use for SSL/TLS security!"
            );
        }

        // Validate certificate ARN format
        const certArnPattern = /^arn:aws[a-z-]*:acm:us-east-1:\d{12}:certificate\/[a-f0-9-]+$/;
        if (!certArnPattern.test(config.app.useCloudFront.customDomain.certificateArn)) {
            throw new Error(
                "Configuration Error: CloudFront custom domain certificate ARN should be in us-east-1 region. CloudFront requires certificates to be in us-east-1 regardless of deployment region. Provided ARN: " +
                    config.app.useCloudFront.customDomain.certificateArn
            );
        }
    }

    if (
        ((config.app.useAlb.enabled && config.app.useAlb.usePublicSubnet) ||
            config.app.pipelines.useRapidPipeline.useEcs.enabled ||
            config.app.pipelines.useRapidPipeline.useEks.enabled ||
            config.app.pipelines.useModelOps.enabled) &&
        config.app.useGlobalVpc.enabled &&
        config.app.useGlobalVpc.optionalExternalVpcId &&
        config.app.useGlobalVpc.optionalExternalVpcId != "UNDEFINED" &&
        config.app.useGlobalVpc.optionalExternalVpcId != ""
    ) {
        if (
            !config.app.useGlobalVpc.optionalExternalPublicSubnetIds ||
            config.app.useGlobalVpc.optionalExternalPublicSubnetIds == "UNDEFINED" ||
            config.app.useGlobalVpc.optionalExternalPublicSubnetIds == ""
        ) {
            throw new Error(
                "Configuration Error: Must define at least one public subnet ID when using an External VPC ID and Public ALB or RapidPipeline configuration."
            );
        }
    }

    if (
        config.app.useAlb.enabled &&
        (!config.app.useAlb.certificateArn ||
            config.app.useAlb.certificateArn == "UNDEFINED" ||
            config.app.useAlb.certificateArn == "" ||
            !config.app.useAlb.domainHost ||
            config.app.useAlb.domainHost == "UNDEFINED" ||
            config.app.useAlb.domainHost == "")
    ) {
        throw new Error(
            "Configuration Error: Cannot use ALB deployment without specifying a valid domain hostname and a ACM Certificate ARN to use for SSL/TLS security!"
        );
    }

    // The ALB listener takes a certificate from the deployment's own Region and partition. The
    // GovCloud and EU Sovereign templates ship a placeholder ARN (<REGION>, <ACCOUNTID>,
    // <CERTIFICATEID>) that passes the empty check above and would otherwise fail only at deploy.
    if (config.app.useAlb.enabled) {
        const albCertMatch = ACM_CERTIFICATE_ARN_PATTERN.exec(config.app.useAlb.certificateArn);
        if (
            !albCertMatch ||
            albCertMatch[1] !== config.env.partition ||
            albCertMatch[2] !== config.env.region
        ) {
            throw new Error(
                "Configuration Error: app.useAlb.certificateArn must be the ARN of an ACM certificate in " +
                    `the ${config.env.partition} partition and the deployment Region (${config.env.region}); ` +
                    "replace any <...> placeholder from the configuration template with real values. " +
                    "Provided ARN: " +
                    config.app.useAlb.certificateArn
            );
        }
        if (/(^|\.)example\.(com|org|net)$/i.test(config.app.useAlb.domainHost)) {
            console.warn(
                "Configuration Warning: app.useAlb.domainHost is still an example domain (" +
                    config.app.useAlb.domainHost +
                    "). Set the hostname users will browse to."
            );
        }
    }

    // The ALB web app bucket is named domainHost and its access-logs bucket domainHost +
    // "-webappaccesslogs", so domainHost must be a bucket name 17 characters short of the
    // 63-character limit.
    if (
        config.app.useAlb.enabled &&
        !/^[a-z0-9][a-z0-9.-]{1,44}[a-z0-9]$/.test(config.app.useAlb.domainHost)
    ) {
        throw new Error(
            "Configuration Error: app.useAlb.domainHost names the ALB web app bucket and its '-webappaccesslogs' access-logs bucket, so it must be 3 to 46 characters of lowercase letters, digits, dots and hyphens, beginning and ending with a letter or digit. Provided: " +
                config.app.useAlb.domainHost
        );
    }

    if (
        !config.app.adminEmailAddress ||
        config.app.adminEmailAddress == "" ||
        config.app.adminEmailAddress == "UNDEFINED"
    ) {
        throw new Error(
            "Configuration Error: Must specify an initial admin email address as part of this deployment configuration!"
        );
    }

    if (
        !config.app.adminUserId ||
        config.app.adminUserId == "" ||
        config.app.adminUserId == "UNDEFINED"
    ) {
        throw new Error(
            "Configuration Error: Must specify an initial admin user ID as part of this deployment configuration!"
        );
    }

    // Only what Amazon Cognito itself rejects, so this can turn a mid-deploy failure into a synth-time
    // message without ever refusing a value that is already deployed and working. A CreateUser that
    // fails takes the AuthBuilder nested stack with it, which rolls back the whole core stack.
    if (config.app.adminUserId.length > COGNITO_USERNAME_MAX_LENGTH) {
        throw new Error(
            `Configuration Error: app.adminUserId is ${config.app.adminUserId.length} characters. ` +
                `Amazon Cognito allows at most ${COGNITO_USERNAME_MAX_LENGTH}.`
        );
    }
    if (/\s/.test(config.app.adminUserId)) {
        throw new Error(
            `Configuration Error: app.adminUserId '${config.app.adminUserId}' contains whitespace, ` +
                `which Amazon Cognito does not accept in a username.`
        );
    }

    // adminUserId and adminEmailAddress are immutable after the first deployment (the Amazon Cognito
    // admin user is keyed on its username); see configuration-reference.md.

    //Error check when implementing openSearch
    if (
        config.app.openSearch.useServerless.enabled &&
        config.app.openSearch.useProvisioned.enabled
    ) {
        throw new Error("Configuration Error: Must specify either none or one openSearch method!");
    }

    //Next-gen Serverless is not yet supported in GovCloud or the EU Sovereign Cloud. Block the combination
    //so the configuration fails fast rather than at deploy time.
    if (
        config.app.openSearch.useServerless.enabled &&
        config.app.openSearch.useServerless.nextGen &&
        config.app.govCloud.enabled
    ) {
        throw new Error(
            "Configuration Error: openSearch.useServerless.nextGen is not supported when app.govCloud.enabled " +
                "is true (GovCloud and EU Sovereign Cloud). Set openSearch.useServerless.nextGen to false for these partitions."
        );
    }

    //OpenSearch Serverless is not supported in the EU Sovereign Cloud: the aoss service has no
    //endpoint entry for the aws-eusc partition, so the security helper's Service("AOSS") lookup
    //throws mid-synth with a message that names the service rather than the configuration field
    //that caused it. Keyed on the partition rather than app.govCloud.enabled because GovCloud does
    //have an aoss entry and only the EU Sovereign Cloud is affected. Use useProvisioned there.
    if (config.app.openSearch.useServerless.enabled && config.env.partition === "aws-eusc") {
        throw new Error(
            "Configuration Error: openSearch.useServerless is not supported in the 'aws-eusc' partition for VAMS" +
                "(EU Sovereign Cloud). Set openSearch.useServerless.enabled to false and use " +
                "openSearch.useProvisioned instead."
        );
    }

    //NEXTGEN collection groups require standby replicas — OpenSearch Serverless rejects a NEXTGEN group with
    //StandbyReplicas=DISABLED. Fail fast rather than at deploy time.
    if (
        config.app.openSearch.useServerless.enabled &&
        config.app.openSearch.useServerless.nextGen &&
        !config.app.openSearch.useServerless.enableStandbyReplicas
    ) {
        throw new Error(
            "Configuration Error: openSearch.useServerless.nextGen requires openSearch.useServerless.enableStandbyReplicas " +
                "to be true. NEXTGEN OpenSearch Serverless collection groups do not support disabled standby replicas."
        );
    }

    //Scale-to-zero (a minimum OCU of 0) is only available on next-gen Serverless. Classic Serverless cannot
    //scale indexing or search capacity down to 0.
    if (
        config.app.openSearch.useServerless.enabled &&
        !config.app.openSearch.useServerless.nextGen &&
        (config.app.openSearch.useServerless.minIndexingOcu === 0 ||
            config.app.openSearch.useServerless.minSearchOcu === 0)
    ) {
        throw new Error(
            "Configuration Error: a minimum OCU of 0 (scale-to-zero) requires next-gen Serverless. " +
                "Set openSearch.useServerless.nextGen to true, or set minIndexingOcu and minSearchOcu to 1 or greater."
        );
    }

    //OCU bounds must be non-negative integers, each maximum must be at least 1, and each maximum must be >= its minimum.
    {
        const ocuFields: { name: string; value: number }[] = [
            { name: "minIndexingOcu", value: config.app.openSearch.useServerless.minIndexingOcu },
            { name: "maxIndexingOcu", value: config.app.openSearch.useServerless.maxIndexingOcu },
            { name: "minSearchOcu", value: config.app.openSearch.useServerless.minSearchOcu },
            { name: "maxSearchOcu", value: config.app.openSearch.useServerless.maxSearchOcu },
        ];
        if (config.app.openSearch.useServerless.enabled) {
            for (const f of ocuFields) {
                if (!Number.isInteger(f.value) || f.value < 0) {
                    throw new Error(
                        `Configuration Error: openSearch.useServerless.${f.name} must be a non-negative integer.`
                    );
                }
                //OpenSearch Serverless only accepts specific OCU values: 0, 2, 4, 8, 16, or any multiple of 16.
                const isAllowedOcu =
                    f.value === 0 ||
                    f.value === 2 ||
                    f.value === 4 ||
                    f.value === 8 ||
                    (f.value >= 16 && f.value % 16 === 0);
                if (!isAllowedOcu) {
                    throw new Error(
                        `Configuration Error: openSearch.useServerless.${f.name} must be one of 0, 2, 4, 8, 16, or any multiple of 16.`
                    );
                }
            }
            if (config.app.openSearch.useServerless.maxIndexingOcu < 1) {
                throw new Error(
                    "Configuration Error: openSearch.useServerless.maxIndexingOcu must be 1 or greater."
                );
            }
            if (config.app.openSearch.useServerless.maxSearchOcu < 1) {
                throw new Error(
                    "Configuration Error: openSearch.useServerless.maxSearchOcu must be 1 or greater."
                );
            }
            if (
                config.app.openSearch.useServerless.maxIndexingOcu <
                config.app.openSearch.useServerless.minIndexingOcu
            ) {
                throw new Error(
                    "Configuration Error: openSearch.useServerless.maxIndexingOcu must be greater than or equal to minIndexingOcu."
                );
            }
            if (
                config.app.openSearch.useServerless.maxSearchOcu <
                config.app.openSearch.useServerless.minSearchOcu
            ) {
                throw new Error(
                    "Configuration Error: openSearch.useServerless.maxSearchOcu must be greater than or equal to minSearchOcu."
                );
            }
        }
    }

    //A private (non-public) Serverless collection is reachable only through a VPC endpoint, so it requires a
    //VPC. Only the OpenSearch-facing Lambdas (search and indexers) are placed in the VPC — useForAllLambdas is
    //not required. The vpcRequiringFeatures check above already fails when useGlobalVpc.enabled is false for a
    //private collection, mirroring the provisioned-OpenSearch behavior.

    //A deployment that places all Lambdas in the VPC (useGlobalVpc.enabled + useForAllLambdas) is fully
    //network-isolated, so a public Serverless collection is contradictory — the collection must be private.
    if (
        config.app.openSearch.useServerless.enabled &&
        config.app.openSearch.useServerless.allowPublic &&
        config.app.useGlobalVpc.enabled &&
        config.app.useGlobalVpc.useForAllLambdas
    ) {
        throw new Error(
            "Configuration Error: a deployment with app.useGlobalVpc.enabled and app.useGlobalVpc.useForAllLambdas " +
                "set to true (all Lambdas behind the VPC) cannot use a public OpenSearch Serverless collection. " +
                "Set openSearch.useServerless.allowPublic to false to place the collection behind a VPC endpoint."
        );
    }

    //Public Serverless in GovCloud/EU Sovereign Cloud is allowed but not recommended.
    if (
        config.app.openSearch.useServerless.enabled &&
        config.app.openSearch.useServerless.allowPublic &&
        config.app.govCloud.enabled
    ) {
        console.warn(
            "Configuration Warning: a public OpenSearch Serverless collection (openSearch.useServerless.allowPublic=true) " +
                "is not recommended for GovCloud or EU Sovereign Cloud deployments. Consider setting allowPublic to false."
        );
    }

    //A private NEXTGEN Serverless collection is reached through a standard EC2 interface VPC endpoint
    //(com.amazonaws.{region}.aoss-data). Like every other EC2 interface endpoint, VAMS only creates it when
    //useGlobalVpc.addVpcEndpoints is true. When it is false, VAMS skips both the endpoint and the collection's
    //VPC network access policy, and the operator must create them manually after deployment. Warn so this is
    //not a surprise. (CLASSIC uses the OpenSearch Serverless-managed endpoint, which is not governed by
    //addVpcEndpoints and is always created for a private collection.)
    if (
        config.app.openSearch.useServerless.enabled &&
        !config.app.openSearch.useServerless.allowPublic &&
        config.app.openSearch.useServerless.nextGen &&
        !config.app.useGlobalVpc.addVpcEndpoints
    ) {
        console.warn(
            "Configuration Warning: a private next-gen OpenSearch Serverless collection (allowPublic=false, nextGen=true) " +
                "with app.useGlobalVpc.addVpcEndpoints=false will deploy WITHOUT its data-plane VPC endpoint and network " +
                "access policy. VAMS writes the OpenSearch SSM parameters and skips index creation; you must create the " +
                "standard com.amazonaws.{region}.aoss-data interface endpoint and a matching network access policy " +
                "(with that endpoint id in SourceVPCEs) manually, then reindex. See the OpenSearch developer guide."
        );
    }

    if (
        config.app.useGlobalVpc.enabled &&
        config.app.useGlobalVpc.useForAllLambdas &&
        !config.app.useGlobalVpc.addVpcEndpoints
    ) {
        console.warn(
            "Configuration Warning: useGlobalVpc.useForAllLambdas with addVpcEndpoints=false requires " +
                "an operator-managed SSM interface VPC endpoint (com.amazonaws.{region}.ssm). All VAMS " +
                "Lambda functions resolve resource names from SSM Parameter Store at cold start and " +
                "will fail without it. The API listing functions also read their continuation-token " +
                "key from AWS Secrets Manager and need a Secrets Manager interface VPC endpoint " +
                "(com.amazonaws.{region}.secretsmanager) to return a next page."
        );
    }

    //OpenSearch provisioned only supports a zone-aware domain spread across 2 or 3 Availability Zones.
    if (
        config.app.openSearch.useProvisioned.enabled &&
        config.app.openSearch.useProvisioned.availabilityZoneCount != 2 &&
        config.app.openSearch.useProvisioned.availabilityZoneCount != 3
    ) {
        throw new Error(
            "Configuration Error: openSearch.useProvisioned.availabilityZoneCount must be either 2 or 3."
        );
    }

    //OpenSearch provisioned shard count must be a positive integer.
    if (
        config.app.openSearch.useProvisioned.enabled &&
        (!Number.isInteger(config.app.openSearch.useProvisioned.numberOfShards) ||
            config.app.openSearch.useProvisioned.numberOfShards < 1)
    ) {
        throw new Error(
            "Configuration Error: openSearch.useProvisioned.numberOfShards must be an integer of 1 or greater."
        );
    }

    //The EU Sovereign Cloud (Germany) region eusc-de-east-1 currently exposes only 2 Availability Zones,
    //so a provisioned OpenSearch domain there cannot be spread across 3 AZs.
    if (
        config.app.openSearch.useProvisioned.enabled &&
        config.env.region == "eusc-de-east-1" &&
        config.app.openSearch.useProvisioned.availabilityZoneCount > 2
    ) {
        throw new Error(
            "Configuration Error: Region eusc-de-east-1 (EU Sovereign Cloud) only supports up to 2 Availability Zones. " +
                "Set openSearch.useProvisioned.availabilityZoneCount to 2 when deploying OpenSearch provisioned to this region."
        );
    }

    //Error check for reindexOnDeploy - requires OpenSearch to be enabled
    if (
        config.app.openSearch.reindexOnCdkDeploy &&
        !config.app.openSearch.useServerless.enabled &&
        !config.app.openSearch.useProvisioned.enabled
    ) {
        throw new Error(
            "Configuration Error: reindexOnDeploy requires either OpenSearch Serverless or Provisioned to be enabled!"
        );
    }

    //Error check for the vector reindex flag - requires vector search to be enabled
    if (config.app.vectorSearch?.reindexOnCdkDeploy && !config.app.vectorSearch.enabled) {
        throw new Error(
            "Configuration Error: app.vectorSearch.reindexOnCdkDeploy requires app.vectorSearch.enabled to be true!"
        );
    }

    //Check when implementing auth providers
    if (
        config.app.authProvider.useCognito.enabled &&
        config.app.authProvider.useExternalOAuthIdp.enabled
    ) {
        throw new Error("Configuration Error: Must specify only one authentication method!");
    }

    //Additional token audiences belong to the provider they are listed under. A list under a
    //disabled provider is ignored (normalized to empty, so nothing reaches the authorizer), matching
    //how useSaml / useOidc are treated when Cognito is off.
    if (
        !config.app.authProvider.useCognito.enabled &&
        config.app.authProvider.useCognito.additionalTokenAudiences.length > 0
    ) {
        console.warn(
            "Configuration Warning: app.authProvider.useCognito.additionalTokenAudiences is ignored because useCognito.enabled is false."
        );
        config.app.authProvider.useCognito.additionalTokenAudiences = [];
    }
    if (
        !config.app.authProvider.useExternalOAuthIdp.enabled &&
        config.app.authProvider.useExternalOAuthIdp.additionalTokenAudiences.length > 0
    ) {
        console.warn(
            "Configuration Warning: app.authProvider.useExternalOAuthIdp.additionalTokenAudiences is ignored because useExternalOAuthIdp.enabled is false."
        );
        config.app.authProvider.useExternalOAuthIdp.additionalTokenAudiences = [];
    }
    validateAdditionalTokenAudiences(
        config.app.authProvider.useCognito.additionalTokenAudiences,
        "app.authProvider.useCognito.additionalTokenAudiences",
        "cognito"
    );
    validateAdditionalTokenAudiences(
        config.app.authProvider.useExternalOAuthIdp.additionalTokenAudiences,
        "app.authProvider.useExternalOAuthIdp.additionalTokenAudiences",
        "external",
        config.app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudience
    );

    if (
        config.app.authProvider.useCognito.enabled &&
        config.app.authProvider.useCognito.useUserPasswordAuthFlow
    ) {
        console.warn(
            "Configuration Warning: UserPasswordAuth flow is enabled for Cognito which allows non-SRP authentication methods with username/passwords. This could be a security finding in some deployment environments!"
        );
    }

    //Cognito federation. useSaml and useOidc describe how the Cognito USER POOL federates, so they
    //are meaningful only when the pool exists.
    if (!config.app.authProvider.useCognito.enabled) {
        //Ignored fields. They are normalized to false rather than merely left unvalidated, because
        //several stacks read them directly WITHOUT re-checking useCognito.enabled: the static web
        //builder would configure a user pool client that was never created, and the API layer would
        //publish a cognitoFederatedConfig that makes the web app render a federated login screen with
        //no user pool behind it. Leaving a stale true therefore yields a deployment that synthesizes
        //and then cannot sign anyone in.
        if (
            config.app.authProvider.useCognito.useSaml ||
            config.app.authProvider.useCognito.useOidc
        ) {
            console.warn(
                "Configuration Warning: useCognito.useSaml and useCognito.useOidc are ignored because useCognito.enabled is false. Cognito federation needs the Cognito user pool; the deployment will use the configured non-Cognito authentication provider."
            );
        }
        config.app.authProvider.useCognito.useSaml = false;
        config.app.authProvider.useCognito.useOidc = false;
    } else {
        //At most one federation method. Both drive the same hosted UI domain and the same web client
        //identity-provider list, so enabling both is ambiguous rather than additive.
        if (
            config.app.authProvider.useCognito.useSaml &&
            config.app.authProvider.useCognito.useOidc
        ) {
            throw new Error(
                "Configuration Error: useCognito.useSaml and useCognito.useOidc cannot both be enabled. Choose one federation method, or neither for native Amazon Cognito sign-in."
            );
        }

        //Either method needs the Amazon Cognito hosted UI, which the restricted partitions do not
        //offer (GovCloud, EU Sovereign Cloud, ISO).
        if (config.app.authProvider.useCognito.useSaml && config.env.partition !== "aws") {
            throw new Error(
                `Configuration Error: useCognito.useSaml is not supported in the '${config.env.partition}' partition. The Amazon Cognito hosted UI used for SAML federation is unavailable there.`
            );
        }

        if (config.app.authProvider.useCognito.useSaml) {
            //saml-config.ts ships with placeholders, including a misspelled provider name. Deploying
            //them registers an identity provider that cannot complete a login, and the failure surfaces
            //at the identity provider rather than here, so they are rejected up front. This mirrors the
            //oidcSettings guard below.
            const samlRequiredFields: [string, string | undefined][] = [
                ["name", samlSettings.name],
                ["cognitoDomainPrefix", samlSettings.cognitoDomainPrefix],
                ["metadata.metadataContent", samlSettings.metadata?.metadataContent],
            ];
            for (const [field, value] of samlRequiredFields) {
                if (!value || value.trim() === "") {
                    throw new Error(
                        `Configuration Error: useCognito.useSaml requires samlSettings.${field} to be set in infra/config/saml-config.ts!`
                    );
                }
            }

            //`displayName` is deliberately not rejected: "SSO" is a usable sign-in button label, so
            //requiring the operator to invent another one would add friction and catch nothing.
            const samlPlaceholders: [string, boolean][] = [
                ["name", samlSettings.name === "myidentiyprovidername"],
                ["cognitoDomainPrefix", samlSettings.cognitoDomainPrefix === "mydomainprefix"],
                // A Cognito domain prefix is globally unique within a Region, so the shipped value is
                // very unlikely to be available — and when it is not, the stack fails partway through
                // creating the domain.
                [
                    "metadata.metadataContent",
                    (samlSettings.metadata?.metadataContent ?? "").includes("example.com"),
                ],
            ];
            const samlUnedited = samlPlaceholders.filter(([, isPlaceholder]) => isPlaceholder);
            if (samlUnedited.length > 0) {
                const fields = [...new Set(samlUnedited.map(([field]) => field))].join(", ");
                throw new Error(
                    `Configuration Error: useCognito.useSaml is enabled but infra/config/saml-config.ts still holds placeholder values for: ${fields}. Set these for your identity provider before deploying.`
                );
            }

            //A URL metadata source is fetched by Amazon Cognito over TLS. Detected from the content
            //rather than from metadataType, so config.ts does not need to import aws-cognito for one
            //enum comparison; a FILE source is a path and never starts with http.
            if ((samlSettings.metadata?.metadataContent ?? "").startsWith("http://")) {
                throw new Error(
                    "Configuration Error: samlSettings.metadata.metadataContent must use https (Amazon Cognito fetches the provider metadata over TLS)."
                );
            }
        }

        if (config.app.authProvider.useCognito.useOidc) {
            if (config.env.partition !== "aws") {
                throw new Error(
                    `Configuration Error: useCognito.useOidc is not supported in the '${config.env.partition}' partition. The Amazon Cognito hosted UI used for OIDC federation is unavailable there.`
                );
            }

            //oidc-config.ts ships with placeholders. Deploying them registers an identity provider
            //that cannot complete a login, and the failure surfaces at the IdP rather than here, so
            //the placeholders are rejected up front.
            const oidcRequiredFields: [string, string][] = [
                ["name", oidcSettings.name],
                ["cognitoDomainPrefix", oidcSettings.cognitoDomainPrefix],
                ["clientId", oidcSettings.clientId],
                ["clientSecretArn", oidcSettings.clientSecretArn],
                ["issuerUrl", oidcSettings.issuerUrl],
            ];
            for (const [field, value] of oidcRequiredFields) {
                if (!value || value.trim() === "") {
                    throw new Error(
                        `Configuration Error: useCognito.useOidc requires oidcSettings.${field} to be set in infra/config/oidc-config.ts!`
                    );
                }
            }
            // Every shipped stand-in that cannot work as written, not only the two that name themselves
            // as examples. A non-empty check passes all of them, so the deployment used to succeed and
            // the failure surfaced at the identity provider — where the reported cause is a rejected
            // client rather than an unedited configuration file.
            //
            // `name` and `displayName` are deliberately NOT rejected. "ExternalOIDC" and "SSO" are
            // usable values for the provider's own name and its sign-in button label; requiring the
            // operator to invent different ones would add friction and catch no misconfiguration.
            const oidcPlaceholders: [string, boolean][] = [
                ["issuerUrl", oidcSettings.issuerUrl.includes("your-idp.example.com")],
                ["clientSecretArn", oidcSettings.clientSecretArn.includes("ACCOUNT_ID")],
                ["clientSecretArn", oidcSettings.clientSecretArn.includes("REGION")],
                // The shipped stand-in. An identity provider issues the client id, so this string
                // cannot be one; left as-is the provider rejects every authorization request.
                ["clientId", oidcSettings.clientId === "vams-oidc-client"],
                // A Cognito domain prefix is globally unique within a Region, so the shipped value is
                // very unlikely to be available — and when it is not, the stack fails partway through
                // creating the domain.
                ["cognitoDomainPrefix", oidcSettings.cognitoDomainPrefix === "vams"],
            ];
            const unedited = oidcPlaceholders.filter(([, isPlaceholder]) => isPlaceholder);
            if (unedited.length > 0) {
                const fields = [...new Set(unedited.map(([field]) => field))].join(", ");
                throw new Error(
                    `Configuration Error: useCognito.useOidc is enabled but infra/config/oidc-config.ts still holds placeholder values for: ${fields}. Set these for your identity provider before deploying.`
                );
            }
            if (!oidcSettings.issuerUrl.startsWith("https://")) {
                throw new Error(
                    "Configuration Error: oidcSettings.issuerUrl must be an https URL (Amazon Cognito discovers the provider metadata over TLS)."
                );
            }
            if (!oidcSettings.scopes || !oidcSettings.scopes.includes("openid")) {
                throw new Error(
                    `Configuration Error: oidcSettings.scopes must include the "openid" scope for OIDC federation.`
                );
            }
            if (!/^arn:aws[a-z-]*:secretsmanager:/.test(oidcSettings.clientSecretArn)) {
                throw new Error(
                    `Configuration Error: oidcSettings.clientSecretArn must be an AWS Secrets Manager ARN (arn:<partition>:secretsmanager:...). Got: ${oidcSettings.clientSecretArn}`
                );
            }
            // Without at least one mapped attribute the federated user arrives with no claims VAMS can
            // use, and the authorizer has no email to identify them by.
            if (
                !oidcSettings.attributeMapping ||
                Object.keys(oidcSettings.attributeMapping).length === 0
            ) {
                throw new Error(
                    "Configuration Error: oidcSettings.attributeMapping must map at least one attribute (email at minimum) so the federated user's claims reach VAMS."
                );
            }
        }
    }

    //AWS Deadline Cloud is offered only in the commercial partition, so the execution type (and its
    //VPC interface endpoint) cannot be enabled anywhere else. This partition check is authoritative
    //regardless of the app.govCloud.enabled flag — a deployment into a GovCloud/EU-Sovereign
    //partition without that flag set is still blocked.
    if (config.app.pipelines.deadlineCloudExecutionTypeEnabled && config.env.partition !== "aws") {
        throw new Error(
            `Configuration Error: AWS Deadline Cloud is not available in the '${config.env.partition}' partition. ` +
                "Set app.pipelines.deadlineCloudExecutionTypeEnabled to false."
        );
    }

    //Vector search runs on Amazon DynamoDB vector search and an Amazon Bedrock embedding model, offered
    //together only in the commercial and AWS GovCloud (US) partitions VAMS supports it in. Written as an
    //allow-list keyed on the partition rather than app.govCloud.enabled (GovCloud offers it): the European
    //Sovereign Cloud does not offer DynamoDB vector search, and China and the ISO partitions are
    //unverified, so each is refused here instead of failing at the first index create or Bedrock call.
    if (
        config.app.vectorSearch.enabled &&
        !VECTOR_SEARCH_PARTITIONS.includes(config.env.partition)
    ) {
        throw new Error(
            "Configuration Error: vector search (DynamoDB vector search with an Amazon Bedrock " +
                `embedding model) is not available in the '${config.env.partition}' partition; it is ` +
                `supported in ${VECTOR_SEARCH_PARTITIONS.map((p) => `'${p}'`).join(" and ")}. ` +
                "Set app.vectorSearch.enabled to false."
        );
    }

    //Supported in GovCloud; Amazon Bedrock model access there is enabled by hand. Per the Amazon
    //Bedrock User Guide (model access in AWS GovCloud (US)), a third-party model is enabled in both the
    //GovCloud account and its linked commercial account, and an Amazon model in the GovCloud account only.
    if (config.app.vectorSearch.enabled && config.app.govCloud.enabled) {
        console.warn(
            "Configuration Warning: app.vectorSearch.enabled is true in a GovCloud deployment. Amazon " +
                "Bedrock model access there is a manual step: a third-party model (such as Anthropic " +
                "Claude or Cohere) is enabled in both the GovCloud account and its linked commercial " +
                "account, and an Amazon model (such as Amazon Titan) in the GovCloud account only. " +
                `Confirm the embedding model ` +
                `(${config.app.pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId}) ` +
                "and the analysis model are enabled before the first execution."
        );
    }

    //The system GenAI metadata pipeline is the only producer of embeddings, and its upload trigger is
    //what runs it for every new file version. Both are required explicitly rather than switched on,
    //for the reason given above vpcRequiringFeatures: a silently changed pipeline set hides a
    //deployment change from the operator.
    if (config.app.vectorSearch.enabled && !config.app.pipelines.useSystemGenAiMetadata.enabled) {
        throw new Error(
            "Configuration Error: app.vectorSearch.enabled requires " +
                "app.pipelines.useSystemGenAiMetadata.enabled to be true; the system GenAI metadata " +
                "pipeline produces the embeddings the vector index holds."
        );
    }
    if (
        config.app.vectorSearch.enabled &&
        !(
            config.app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS === true &&
            config.app.pipelines.useSystemGenAiMetadata.autoRegisterAutoTriggerOnFileUpload === true
        )
    ) {
        throw new Error(
            "Configuration Error: app.vectorSearch.enabled requires " +
                "app.pipelines.useSystemGenAiMetadata.autoRegisterWithVAMS and " +
                "autoRegisterAutoTriggerOnFileUpload to be true; vectors are produced by the system " +
                "workflow's upload trigger."
        );
    }
    if (config.app.vectorSearch.enabled) {
        const models = config.app.pipelines.useSystemGenAiMetadata.bedrockModels;
        const embeddingModelId = models.embeddingModelId ?? "";
        if (typeof embeddingModelId !== "string" || embeddingModelId.trim() === "") {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId is " +
                    "empty while app.vectorSearch.enabled is true. Set an embedding model id available in " +
                    "this partition and Region (for example amazon.titan-embed-text-v2:0)."
            );
        }
        const dimensions = models.embeddingDimensions;
        if (
            typeof dimensions !== "number" ||
            !Number.isInteger(dimensions) ||
            dimensions < 1 ||
            dimensions > VECTOR_SEARCH_MAX_EMBEDDING_DIMENSIONS
        ) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions " +
                    `must be an integer between 1 and ${VECTOR_SEARCH_MAX_EMBEDDING_DIMENSIONS} (the vector ` +
                    `index dimension). Received: ${JSON.stringify(dimensions)}`
            );
        }
        //The embedding adapter serves the families of its model table only, each at fixed widths; any
        //other model or width would build an index no embedding call can fill.
        const family = embeddingModelFamily(embeddingModelId);
        if (family === undefined) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.embeddingModelId is " +
                    `"${embeddingModelId}", which is not a model of a supported embedding family: ` +
                    EMBEDDING_MODEL_FAMILIES.map(
                        (entry) => `${entry.displayName} (for example ${entry.exampleModelId})`
                    ).join(", ") +
                    "."
            );
        }
        if (!family.dimensions.includes(dimensions)) {
            throw new Error(
                "Configuration Error: pipelines.useSystemGenAiMetadata.bedrockModels.embeddingDimensions " +
                    `is ${dimensions}, which ${family.displayName} (${embeddingModelId}) does not ` +
                    `produce. Supported widths: ${family.dimensions.join(", ")}.`
            );
        }
    }
    //The launcher's event-source MaximumConcurrency paces every reindex run, so the value is checked
    //whenever the reindexer is built: with vector search on, and with it off while the system pipeline
    //is on and registered. CDK validates MaximumConcurrency at synth too, but misses 0 and non-integers
    //and names the CDK property rather than this field.
    if (systemWorkflowReindexerEnabled(config)) {
        const concurrency = config.app.vectorSearch.indexingConcurrency;
        if (
            typeof concurrency !== "number" ||
            !Number.isInteger(concurrency) ||
            concurrency < VECTOR_SEARCH_MIN_INDEXING_CONCURRENCY ||
            concurrency > VECTOR_SEARCH_MAX_INDEXING_CONCURRENCY
        ) {
            throw new Error(
                "Configuration Error: vectorSearch.indexingConcurrency must be an integer between " +
                    `${VECTOR_SEARCH_MIN_INDEXING_CONCURRENCY} and ${VECTOR_SEARCH_MAX_INDEXING_CONCURRENCY} ` +
                    "(Lambda SQS event-source MaximumConcurrency bound); it paces every reindex run " +
                    "of the system GenAI metadata workflow. " +
                    `Received: ${JSON.stringify(concurrency)}`
            );
        }
    }

    // Fields VAMS passes to the authorizer and the web client must be set: null, "" and "UNDEFINED"
    // all count as unset. The MFA scope, principal domain and discovery endpoint are optional, so
    // only "" and the "UNDEFINED" placeholder are rejected for them and their template null passes.
    if (config.app.authProvider.useExternalOAuthIdp.enabled) {
        const externalIdp = config.app.authProvider.useExternalOAuthIdp;
        const isUnsetValue = (value: unknown) =>
            value == null || value === "" || value === "UNDEFINED";
        const isPlaceholder = (value: unknown) => value === "" || value === "UNDEFINED";
        if (
            [
                externalIdp.idpAuthProviderUrl,
                externalIdp.idpAuthClientId,
                externalIdp.idpAuthProviderScope,
                externalIdp.idpAuthProviderTokenEndpoint,
                externalIdp.idpAuthProviderAuthorizationEndpoint,
                externalIdp.lambdaAuthorizorJWTIssuerUrl,
                externalIdp.lambdaAuthorizorJWTAudience,
            ].some(isUnsetValue) ||
            [
                externalIdp.idpAuthProviderScopeMfa,
                externalIdp.idpAuthPrincipalDomain,
                externalIdp.idpAuthProviderDiscoveryEndpoint,
            ].some(isPlaceholder)
        ) {
            throw new Error(
                "Configuration Error: External OAuth IdP requires its provider URL, client ID, scope, token and authorization endpoints, JWT issuer URL and audience. The MFA scope, principal domain and discovery endpoint may be left null, but not empty or UNDEFINED."
            );
        }
    }

    // External OAuth claim settings, read only in external OAuth mode (both are optional; the
    // defaults are filled above). lambdaAuthorizorJWTUserIdClaim names the token claim whose value
    // is the VAMS user id ("" = not set). lambdaAuthorizorJWTAudienceClaims lists the claims the
    // authorizer compares with lambdaAuthorizorJWTAudience, in order.
    if (config.app.authProvider.useExternalOAuthIdp.enabled) {
        const userIdClaim = config.app.authProvider.useExternalOAuthIdp
            .lambdaAuthorizorJWTUserIdClaim as unknown;
        if (
            typeof userIdClaim !== "string" ||
            (userIdClaim !== "" && !EXTERNAL_OAUTH_USER_ID_CLAIM_PATTERN.test(userIdClaim))
        ) {
            throw new Error(
                `Configuration Error: app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTUserIdClaim must be "" (not set) or a token claim name of letters, digits, '_', ':', '.' and '-' that does not start with the reserved prefix 'vams:'. Got: ${JSON.stringify(
                    userIdClaim
                )}`
            );
        }

        const audienceClaims = config.app.authProvider.useExternalOAuthIdp
            .lambdaAuthorizorJWTAudienceClaims as unknown;
        if (
            !Array.isArray(audienceClaims) ||
            audienceClaims.some(
                (claim) =>
                    typeof claim !== "string" || !EXTERNAL_OAUTH_JWT_AUDIENCE_CLAIMS.includes(claim)
            ) ||
            new Set(audienceClaims).size !== audienceClaims.length
        ) {
            throw new Error(
                `Configuration Error: app.authProvider.useExternalOAuthIdp.lambdaAuthorizorJWTAudienceClaims must be a list of distinct claim names from [${EXTERNAL_OAUTH_JWT_AUDIENCE_CLAIMS.map(
                    (claim) => `"${claim}"`
                ).join(", ")}]. Got: ${JSON.stringify(audienceClaims)}`
            );
        }
    }

    //API Configuration Error Checks

    // API type: only API Gateway REST is supported today.
    if (SUPPORTED_API_TYPES.indexOf(config.app.api.apiType) === -1) {
        throw new Error(
            `Configuration Error: app.api.apiType must be one of [${SUPPORTED_API_TYPES.join(
                ", "
            )}]. Got: '${config.app.api.apiType}'.`
        );
    }

    const apiGatewayRest = config.app.api.apiGatewayRest;

    if (apiGatewayRest.globalRateLimit <= 0) {
        throw new Error(
            "Configuration Error: API globalRateLimit must be a positive number greater than 0."
        );
    }

    if (apiGatewayRest.globalBurstLimit <= 0) {
        throw new Error(
            "Configuration Error: API globalBurstLimit must be a positive number greater than 0."
        );
    }

    if (apiGatewayRest.globalBurstLimit < apiGatewayRest.globalRateLimit) {
        throw new Error(
            "Configuration Error: API globalBurstLimit must be greater than or equal to globalRateLimit."
        );
    }

    if (apiGatewayRest.endpointType !== "REGIONAL" && apiGatewayRest.endpointType !== "PRIVATE") {
        throw new Error(
            "Configuration Error: app.api.apiGatewayRest.endpointType must be 'REGIONAL' or 'PRIVATE'."
        );
    }

    if (
        !Number.isInteger(apiGatewayRest.apiGatewayTimeoutTime) ||
        apiGatewayRest.apiGatewayTimeoutTime < API_GATEWAY_DEFAULT_TIMEOUT_SECONDS ||
        apiGatewayRest.apiGatewayTimeoutTime > API_GATEWAY_MAX_TIMEOUT_SECONDS
    ) {
        throw new Error(
            `Configuration Error: app.api.apiGatewayRest.apiGatewayTimeoutTime must be a whole number of ` +
                `seconds between ${API_GATEWAY_DEFAULT_TIMEOUT_SECONDS} and ${API_GATEWAY_MAX_TIMEOUT_SECONDS}. ` +
                `Got: '${apiGatewayRest.apiGatewayTimeoutTime}'.`
        );
    }

    if (apiGatewayRest.apiGatewayTimeoutTime > API_GATEWAY_DEFAULT_TIMEOUT_SECONDS) {
        console.warn(
            `Configuration Warning: app.api.apiGatewayRest.apiGatewayTimeoutTime is set to ` +
                `${apiGatewayRest.apiGatewayTimeoutTime} seconds, above the ${API_GATEWAY_DEFAULT_TIMEOUT_SECONDS}-second ` +
                `API Gateway default. This requires an approved account-level increase to the API Gateway ` +
                `"Integration timeout" quota (L-E5AE38E3) in ${config.env.region} before deploying. Without it, ` +
                `the deployment fails when API Gateway rejects the higher integration timeout.`
        );
    }

    const externalPrivateVpceId = apiGatewayRest.optionalExternalPrivateApigVPCEId || "";

    if (apiGatewayRest.endpointType === "PRIVATE") {
        // PRIVATE requires a VPC and an execute-api VPC interface endpoint — either created
        // by VAMS (addVpcEndpoints) or supplied externally. It cannot be fronted by public
        // CloudFront, and must be fronted by an ALB that lives in non-public (isolated)
        // subnets (useAlb.usePublicSubnet = false).
        if (!config.app.useGlobalVpc.enabled) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.endpointType 'PRIVATE' requires app.useGlobalVpc.enabled = true."
            );
        }
        if (!config.app.useGlobalVpc.addVpcEndpoints && externalPrivateVpceId === "") {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.endpointType 'PRIVATE' requires an execute-api " +
                    "interface VPC endpoint. Set app.useGlobalVpc.addVpcEndpoints = true to have VAMS create one, " +
                    "or provide app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId with an existing endpoint id."
            );
        }
        if (config.app.useCloudFront.enabled) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.endpointType 'PRIVATE' is incompatible with public CloudFront (app.useCloudFront.enabled). Use ALB/VPC fronting."
            );
        }
        // A PRIVATE API is reachable only from inside the VPC, so it must be fronted by the
        // ALB, and that ALB must sit in private (non-public) subnets. A public-subnet ALB
        // would expose an internet-facing path that forwards to the private API, defeating
        // the point of making the API private.
        if (!config.app.useAlb.enabled) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.endpointType 'PRIVATE' requires app.useAlb.enabled = true (a private API must be fronted by the ALB)."
            );
        }
        if (config.app.useAlb.usePublicSubnet) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.endpointType 'PRIVATE' requires app.useAlb.usePublicSubnet = false. A public-subnet ALB would expose an internet-facing path to the private API."
            );
        }
    } else {
        // REGIONAL is a public endpoint and does not use any execute-api VPC endpoint, even
        // when a VPC is enabled. An external private endpoint id is only meaningful for
        // PRIVATE, so warn if one is set here.
        if (externalPrivateVpceId !== "") {
            console.warn(
                "Configuration Warning: app.api.apiGatewayRest.optionalExternalPrivateApigVPCEId is set but will not be used. " +
                    "It applies only to a PRIVATE endpoint. A REGIONAL endpoint is public and does not route through a VPC endpoint."
            );
        }
    }

    // REST API custom domain. A Regional custom domain name maps base path `api` to the stage, so
    // https://{domainHost}/api/{route} has the same shape as the execute-api invoke URL.
    const apiCustomDomain = apiGatewayRest.customDomain;
    if (apiCustomDomain.enabled) {
        const isUnsetValue = (v: string | undefined | null) =>
            v == undefined || v === "" || v === "UNDEFINED";
        if (
            isUnsetValue(apiCustomDomain.domainHost) ||
            isUnsetValue(apiCustomDomain.certificateArn)
        ) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.customDomain.enabled requires " +
                    "app.api.apiGatewayRest.customDomain.domainHost and " +
                    "app.api.apiGatewayRest.customDomain.certificateArn."
            );
        }
        if (!API_CUSTOM_DOMAIN_HOST_PATTERN.test(apiCustomDomain.domainHost)) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.customDomain.domainHost must be a " +
                    "lowercase host name with no scheme, port or path (for example api.example.com). " +
                    `Got: '${apiCustomDomain.domainHost}'.`
            );
        }
        // The web application's own host (the CloudFront custom domain, or the ALB host) already
        // points at the web front, so the API custom domain needs a host of its own.
        const webAppHosts: [string, string | undefined][] = [
            [
                "app.useCloudFront.customDomain.domainHost",
                config.app.useCloudFront.enabled && config.app.useCloudFront.customDomain.enabled
                    ? config.app.useCloudFront.customDomain.domainHost
                    : undefined,
            ],
            [
                "app.useAlb.domainHost",
                config.app.useAlb.enabled ? config.app.useAlb.domainHost : undefined,
            ],
        ];
        for (const [webAppHostField, webAppHost] of webAppHosts) {
            if (
                !isUnsetValue(webAppHost) &&
                String(webAppHost).toLowerCase() === apiCustomDomain.domainHost.toLowerCase()
            ) {
                throw new Error(
                    "Configuration Error: app.api.apiGatewayRest.customDomain.domainHost must differ " +
                        `from ${webAppHostField}, the web application's host. Got: '${apiCustomDomain.domainHost}' for both.`
                );
            }
        }
        if (
            !isUnsetValue(apiCustomDomain.optionalHostedZoneId) &&
            !ROUTE53_HOSTED_ZONE_ID_PATTERN.test(apiCustomDomain.optionalHostedZoneId)
        ) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.customDomain.optionalHostedZoneId must be " +
                    "an Amazon Route 53 hosted zone ID such as Z0123456789ABCDEFGHIJ (no /hostedzone/ " +
                    `prefix), or empty. Got: '${apiCustomDomain.optionalHostedZoneId}'.`
            );
        }
        if (apiGatewayRest.endpointType === "PRIVATE") {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.customDomain.enabled is not supported " +
                    "with app.api.apiGatewayRest.endpointType 'PRIVATE'. The custom domain is a " +
                    "Regional (public) domain name; a private API is reached through its VPC endpoint."
            );
        }
        if (API_CUSTOM_DOMAIN_PARTITIONS.indexOf(config.env.partition) === -1) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.customDomain.enabled is not supported " +
                    `in the '${config.env.partition}' partition. VAMS creates the REST API custom ` +
                    `domain in the ${API_CUSTOM_DOMAIN_PARTITIONS.join(
                        " and "
                    )} partitions only. ` +
                    "Set app.api.apiGatewayRest.customDomain.enabled to false."
            );
        }
        const certMatch = ACM_CERTIFICATE_ARN_PATTERN.exec(apiCustomDomain.certificateArn);
        if (
            !certMatch ||
            certMatch[1] !== config.env.partition ||
            certMatch[2] !== config.env.region
        ) {
            throw new Error(
                "Configuration Error: app.api.apiGatewayRest.customDomain.certificateArn must be an " +
                    `ACM certificate ARN in the deployment Region (${config.env.region}). A Regional ` +
                    "custom domain name uses a certificate from its own Region. Provided ARN: " +
                    apiCustomDomain.certificateArn
            );
        }
    }

    // Validate IP ranges configuration. Each entry is an inclusive [min, max] pair of literal
    // addresses, of either family: the authorizer compares them numerically with Python's
    // `ipaddress` module, so an IPv6 range is expressible and matches. Both endpoints of one
    // entry must be the same family — a mixed pair has no meaningful ordering, and the authorizer
    // skips it rather than allowing it, so rejecting it here is what surfaces the mistake.
    // The list itself must be an array: the authorizer refuses every request when the value it
    // receives is not a JSON array, so another shape is rejected here rather than deployed.
    if (!Array.isArray(config.app.authProvider.authorizerOptions.allowedIpRanges)) {
        throw new Error(
            "Configuration Error: app.authProvider.authorizerOptions.allowedIpRanges must be an array of [min, max] IP address ranges ([] for no restriction)."
        );
    }
    if (config.app.authProvider.authorizerOptions.allowedIpRanges) {
        for (let i = 0; i < config.app.authProvider.authorizerOptions.allowedIpRanges.length; i++) {
            const range = config.app.authProvider.authorizerOptions.allowedIpRanges[i];
            if (!Array.isArray(range) || range.length !== 2) {
                throw new Error(
                    `Configuration Error: IP range at index ${i} must be an array of exactly 2 IP addresses [min, max]. Got: ${JSON.stringify(
                        range
                    )}`
                );
            }

            const minFamily = ipAddressFamily(range[0]);
            const maxFamily = ipAddressFamily(range[1]);
            if (minFamily === undefined || maxFamily === undefined) {
                throw new Error(
                    `Configuration Error: Invalid IP address format in range at index ${i}. Expected two IPv4 or two IPv6 literals, e.g. ["192.168.1.1", "192.168.1.255"] or ["2001:db8::", "2001:db8::ffff"]. Got: ${JSON.stringify(
                        range
                    )}`
                );
            }
            if (minFamily !== maxFamily) {
                throw new Error(
                    `Configuration Error: IP range at index ${i} mixes IPv${minFamily} and IPv${maxFamily} endpoints. Both ends of a range must be the same address family. Got: ${JSON.stringify(
                        range
                    )}`
                );
            }
        }
    }

    // Garnet Framework Configuration Validation
    if (config.app.addons.useGarnetFramework.enabled) {
        if (
            !config.app.addons.useGarnetFramework.garnetApiEndpoint ||
            config.app.addons.useGarnetFramework.garnetApiEndpoint === "UNDEFINED" ||
            config.app.addons.useGarnetFramework.garnetApiEndpoint === ""
        ) {
            throw new Error(
                "Configuration Error: Garnet Framework requires garnetApiEndpoint when enabled"
            );
        }

        if (
            !config.app.addons.useGarnetFramework.garnetApiToken ||
            config.app.addons.useGarnetFramework.garnetApiToken === "UNDEFINED" ||
            config.app.addons.useGarnetFramework.garnetApiToken === ""
        ) {
            throw new Error(
                "Configuration Error: Garnet Framework requires garnetApiToken when enabled"
            );
        }

        if (
            !config.app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl ||
            config.app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl === "UNDEFINED" ||
            config.app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl === ""
        ) {
            throw new Error(
                "Configuration Error: Garnet Framework requires garnetIngestionQueueSqsUrl when enabled"
            );
        }

        // Validate API endpoint URL format
        try {
            new URL(config.app.addons.useGarnetFramework.garnetApiEndpoint);
        } catch (e) {
            throw new Error(
                `Configuration Error: Garnet Framework garnetApiEndpoint must be a valid URL. Got: ${config.app.addons.useGarnetFramework.garnetApiEndpoint}`
            );
        }

        // Validate SQS URL format against the deployment partition's DNS suffix (amazonaws.com in
        // the commercial and GovCloud partitions, amazonaws.com.cn in China, amazonaws.eu in the
        // EU Sovereign Cloud, and the ISO suffixes). A queue lives in the deployment partition.
        const sqsDnsSuffix =
            region_info.RegionInfo.get(config.env.region).domainSuffix || "amazonaws.com";
        const sqsUrlPattern = new RegExp(
            `^https://sqs\\.[a-z0-9-]+\\.${sqsDnsSuffix.replace(/\./g, "\\.")}/\\d+/[a-zA-Z0-9_-]+$`
        );
        if (!sqsUrlPattern.test(config.app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl)) {
            throw new Error(
                `Configuration Error: Garnet Framework garnetIngestionQueueSqsUrl must be a valid SQS URL. Expected format: https://sqs.region.${sqsDnsSuffix}/account/queue-name. Got: ${config.app.addons.useGarnetFramework.garnetIngestionQueueSqsUrl}`
            );
        }

        // Warn if OpenSearch is not enabled (Garnet works independently but this might be unintended)
        if (
            !config.app.openSearch.useServerless.enabled &&
            !config.app.openSearch.useProvisioned.enabled
        ) {
            console.warn(
                "Configuration Warning: Garnet Framework is enabled but OpenSearch is disabled. Garnet indexing will work independently of VAMS search functionality."
            );
        }
    }

    // Physna Sync Configuration Validation
    if (config.app.addons.usePhysnaSync.enabled) {
        const physna = config.app.addons.usePhysnaSync;

        // tenantId must be a UUID
        const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
        if (!physna.tenantId || !uuidPattern.test(physna.tenantId)) {
            throw new Error(
                `Configuration Error: Physna Sync requires tenantId to be a valid UUID when enabled. Got: ${physna.tenantId}`
            );
        }

        // apiBaseEndpoint required, must be a valid URL ending with /
        if (
            !physna.apiBaseEndpoint ||
            physna.apiBaseEndpoint === "UNDEFINED" ||
            physna.apiBaseEndpoint === ""
        ) {
            throw new Error(
                "Configuration Error: Physna Sync requires apiBaseEndpoint when enabled"
            );
        }
        try {
            new URL(physna.apiBaseEndpoint);
        } catch (e) {
            throw new Error(
                `Configuration Error: Physna Sync apiBaseEndpoint must be a valid URL. Got: ${physna.apiBaseEndpoint}`
            );
        }
        if (!physna.apiBaseEndpoint.endsWith("/")) {
            throw new Error(
                `Configuration Error: Physna Sync apiBaseEndpoint must end with a trailing slash '/'. Got: ${physna.apiBaseEndpoint}`
            );
        }

        // authTokenEndpoint required, must be a valid URL
        if (
            !physna.authTokenEndpoint ||
            physna.authTokenEndpoint === "UNDEFINED" ||
            physna.authTokenEndpoint === ""
        ) {
            throw new Error(
                "Configuration Error: Physna Sync requires authTokenEndpoint when enabled"
            );
        }
        try {
            new URL(physna.authTokenEndpoint);
        } catch (e) {
            throw new Error(
                `Configuration Error: Physna Sync authTokenEndpoint must be a valid URL. Got: ${physna.authTokenEndpoint}`
            );
        }

        // Parseability alone accepts `http://` and an address inside the VPC. The add-on sends the
        // Physna OAuth client secret to authTokenEndpoint as HTTP Basic credentials, so a plain-http
        // endpoint transmits it in cleartext, and a link-local or loopback host turns a Lambda that
        // holds read access to every VAMS asset bucket into a request source aimed inside the network —
        // 169.254.169.254 being the instance metadata endpoint.
        validateOutboundHttpsEndpoint(physna.apiBaseEndpoint, "usePhysnaSync.apiBaseEndpoint");
        validateOutboundHttpsEndpoint(physna.authTokenEndpoint, "usePhysnaSync.authTokenEndpoint");

        // authType must be "cognito" (only supported mode phase 1)
        if (physna.authType !== "cognito") {
            throw new Error(
                `Configuration Error: Physna Sync authType must be "cognito" (only supported value in phase 1). Got: ${physna.authType}`
            );
        }

        // Credentials must be supplied via credentialsSecretArn (preferred) OR inline
        // clientId + clientSecret (legacy). credentialsSecretArn keeps the secret value
        // out of the CloudFormation template.
        const hasSecretArn =
            physna.credentialsSecretArn &&
            physna.credentialsSecretArn !== "UNDEFINED" && // pragma: allowlist secret
            physna.credentialsSecretArn !== "";
        const hasInlineCreds =
            physna.clientId &&
            physna.clientId !== "UNDEFINED" &&
            physna.clientId !== "" &&
            physna.clientSecret &&
            physna.clientSecret !== "UNDEFINED" && // pragma: allowlist secret
            physna.clientSecret !== "";

        // Default path: inline clientId/clientSecret. VAMS creates the Secrets Manager
        // secret and populates it at deploy time via a custom resource that carries the
        // values in its Lambda code asset, so the value never enters the CloudFormation
        // template. Alternatively, credentialsSecretArn references an operator-managed
        // secret by ARN (clientId/clientSecret then ignored).
        if (hasSecretArn) {
            // Validate it is a Secrets Manager secret ARN in a supported partition.
            if (!/^arn:aws[a-z-]*:secretsmanager:/.test(physna.credentialsSecretArn)) {
                throw new Error(
                    "Configuration Error: Physna Sync credentialsSecretArn must be a valid AWS Secrets Manager secret ARN"
                );
            }
        } else if (!hasInlineCreds) {
            throw new Error(
                "Configuration Error: Physna Sync requires credentials when enabled. Set " +
                    "both clientId and clientSecret, or credentialsSecretArn."
            );
        }
    }

    validateAddonConfig(config);

    return config;
}

/**
 * Classifies an IP allow-list endpoint as IPv4 (4) or IPv6 (6), returning undefined when the
 * value is neither. The IPv6 form accepts `::` compression and an IPv4-mapped tail
 * (`::ffff:192.0.2.1`); a zone index (`%eth0`) and a prefix length (`/64`) are not addresses
 * and are rejected, because an allow-list entry is a literal endpoint rather than a network.
 * Exported for unit testing.
 */
export function ipAddressFamily(value: unknown): 4 | 6 | undefined {
    if (typeof value !== "string") {
        return undefined;
    }
    const address = value.trim();
    if (address === "" || address.includes("%") || address.includes("/")) {
        return undefined;
    }
    if (isIpv4Literal(address)) {
        return 4;
    }
    return isIpv6Literal(address) ? 6 : undefined;
}

function isIpv4Literal(address: string): boolean {
    return /^(?:(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)\.){3}(?:25[0-5]|2[0-4][0-9]|[01]?[0-9][0-9]?)$/.test(
        address
    );
}

/**
 * Structural IPv6 check: at most one `::`, hextets of 1-4 hex digits, an optional dotted-quad
 * tail counting as two hextets, and a total of exactly 8 hextets without `::` or fewer than 8
 * with it. A single regex for this is unreadable and historically gets the `::` cases wrong.
 */
function isIpv6Literal(address: string): boolean {
    if (!address.includes(":")) {
        return false;
    }
    const compressedParts = address.split("::");
    if (compressedParts.length > 2) {
        return false;
    }
    const compressed = compressedParts.length === 2;
    // A leading or trailing `::` leaves an empty side, which contributes no hextets.
    const sides = compressedParts.map((side) => (side === "" ? [] : side.split(":")));
    if (sides.some((side) => side.some((hextet) => hextet === ""))) {
        return false;
    }

    let hextetCount = 0;
    for (let sideIndex = 0; sideIndex < sides.length; sideIndex++) {
        const side = sides[sideIndex];
        for (let partIndex = 0; partIndex < side.length; partIndex++) {
            const part = side[partIndex];
            const isLastPartOfAddress =
                sideIndex === sides.length - 1 && partIndex === side.length - 1;
            if (isLastPartOfAddress && part.includes(".")) {
                if (!isIpv4Literal(part)) {
                    return false;
                }
                hextetCount += 2;
                continue;
            }
            if (!/^[0-9a-fA-F]{1,4}$/.test(part)) {
                return false;
            }
            hextetCount += 1;
        }
    }

    return compressed ? hextetCount < 8 : hextetCount === 8;
}

/**
 * Validates a presigned URL network restriction block: each allowedIpRanges entry
 * must be an IPv4 or IPv6 CIDR and each allowedVpceIds entry a VPC endpoint ID
 * (interface or gateway). Throws a Configuration Error on any violation. The
 * context string identifies which bucket entry the block belongs to in error
 * messages. Exported for unit testing.
 */
export function validatePresignedUrlRestrictions(
    restrictions: ConfigPresignedUrlNetworkRestrictions | undefined,
    context: string
): void {
    if (!restrictions) {
        return;
    }

    // IP-range and VPC-endpoint restrictions are mutually exclusive: a request
    // arrives either over the public path (aws:SourceIp) or through a VPC endpoint
    // (aws:SourceVpce), so restrict on one dimension per deployment.
    if (
        (restrictions.allowedIpRanges || []).length > 0 &&
        (restrictions.allowedVpceIds || []).length > 0
    ) {
        throw new Error(
            `Configuration Error: ${context} cannot set both allowedIpRanges and allowedVpceIds. Restrict presigned URLs by IP range or by VPC endpoint, not both.`
        );
    }

    const ipv4CidrRegex = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/;
    const ipv6CidrRegex = /^([0-9a-fA-F:]+)\/(\d{1,3})$/;

    for (const range of restrictions.allowedIpRanges || []) {
        const v4 = range.match(ipv4CidrRegex);
        if (v4) {
            const octetsValid = v4.slice(1, 5).every((o) => parseInt(o) <= 255);
            if (!octetsValid || parseInt(v4[5]) > 32) {
                throw new Error(
                    `Configuration Error: ${context} allowedIpRanges entry '${range}' is not a valid IPv4 CIDR.`
                );
            }
            continue;
        }
        const v6 = range.match(ipv6CidrRegex);
        if (v6 && range.includes(":") && parseInt(v6[2]) <= 128) {
            continue;
        }
        throw new Error(
            `Configuration Error: ${context} allowedIpRanges entry '${range}' is not a valid IPv4 or IPv6 CIDR (address/prefixLength).`
        );
    }

    for (const vpceId of restrictions.allowedVpceIds || []) {
        if (!/^vpce-[0-9a-f]{8,}$/.test(vpceId)) {
            throw new Error(
                `Configuration Error: ${context} allowedVpceIds entry '${vpceId}' is not a valid VPC endpoint ID (vpce-...).`
            );
        }
    }
}

/**
 * Validates app.pipelines.externalPipelineBridges. Each entry names a 12-digit account, a role ARN
 * pattern in that account (the aws:PrincipalArn condition the orchestration bus resource policy
 * carries), and optionally the exact Lambda function, SQS queue and EventBridge bus ARNs in that
 * account the shared workflow role may invoke. Every ARN must use the deployment partition; no
 * wildcard is accepted anywhere except as the final character of roleArnPattern. Throws a
 * Configuration Error on any violation; warns when an entry names the deployment account itself.
 * Exported for unit testing.
 */
export function validateExternalPipelineBridges(
    bridges: ConfigPublicExternalPipelineBridge[],
    deploymentPartition: string,
    deploymentAccount?: string
): void {
    if (!Array.isArray(bridges)) {
        throw new Error(
            "Configuration Error: app.pipelines.externalPipelineBridges must be an array of { accountId, roleArnPattern, invokeTargets? } entries."
        );
    }
    // An unrecognized Region resolves to no partition; the restricted-partition check reports that on
    // its own, so here any partition token is accepted and only a known partition is compared.
    const partition = deploymentPartition
        ? deploymentPartition.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
        : "aws[a-z-]*";
    const seenPairs = new Set<string>();
    bridges.forEach((bridge, index) => {
        const label = `app.pipelines.externalPipelineBridges[${index}]`;
        if (!bridge || typeof bridge !== "object") {
            throw new Error(
                `Configuration Error: ${label} must be an object with accountId and roleArnPattern.`
            );
        }
        if (typeof bridge.accountId !== "string" || !/^\d{12}$/.test(bridge.accountId)) {
            throw new Error(
                `Configuration Error: ${label}.accountId must be a 12-digit AWS account ID.`
            );
        }
        if (deploymentAccount && bridge.accountId == deploymentAccount) {
            console.warn(
                `Configuration Warning: ${label}.accountId matches the deployment account; the bridge is not actually cross-account.`
            );
        }

        const pattern = bridge.roleArnPattern;
        if (typeof pattern !== "string" || pattern == "") {
            throw new Error(`Configuration Error: ${label}.roleArnPattern is required.`);
        }
        if (pattern.includes("?")) {
            throw new Error(
                `Configuration Error: ${label}.roleArnPattern '${pattern}' must not contain '?'; only a single trailing '*' is accepted.`
            );
        }
        const firstStar = pattern.indexOf("*");
        if (firstStar !== -1 && firstStar !== pattern.length - 1) {
            throw new Error(
                `Configuration Error: ${label}.roleArnPattern '${pattern}' may carry '*' only as its final character.`
            );
        }
        // The pattern's partition is checked on its own first so the message names the mismatch
        // rather than reporting a shape failure.
        const patternPartition = pattern.split(":")[1];
        if (deploymentPartition && patternPartition && patternPartition != deploymentPartition) {
            throw new Error(
                `Configuration Error: ${label}.roleArnPattern '${pattern}' uses partition '${patternPartition}' which does not match the deployment partition '${deploymentPartition}'.`
            );
        }
        const roleMarker = pattern.indexOf(":role/");
        const roleSuffix = roleMarker === -1 ? "" : pattern.substring(roleMarker + ":role/".length);
        if (roleSuffix == "*" || roleSuffix.endsWith("/*")) {
            throw new Error(
                `Configuration Error: ${label}.roleArnPattern '${pattern}' matches every role under a path; name the role or a role-name prefix (for example role/my-bridge-*).`
            );
        }
        // Built from the escaped partition constant and the fixed IAM name character class; no operator
        // value reaches the pattern.
        // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
        const roleArnPattern = new RegExp(
            `^arn:${partition}:iam::${bridge.accountId}:role/${BRIDGE_ROLE_NAME_CHARS}\\*?$`
        );
        if (!roleArnPattern.test(pattern)) {
            throw new Error(
                `Configuration Error: ${label}.roleArnPattern '${pattern}' must be an IAM role ARN in account ${bridge.accountId} of the form arn:${deploymentPartition}:iam::${bridge.accountId}:role/<path-or-name>, with at most one trailing '*'.`
            );
        }
        const pairKey = `${bridge.accountId}|${pattern}`;
        if (seenPairs.has(pairKey)) {
            throw new Error(
                `Configuration Error: ${label} repeats accountId ${bridge.accountId} with roleArnPattern '${pattern}'; each bridge entry must be unique.`
            );
        }
        seenPairs.add(pairKey);

        if (bridge.invokeTargets == undefined) {
            return;
        }
        if (!Array.isArray(bridge.invokeTargets)) {
            throw new Error(
                `Configuration Error: ${label}.invokeTargets must be an array of exact ARNs when set.`
            );
        }
        // Exact Lambda function, SQS queue or EventBridge bus ARNs — any Region, the entry's account,
        // the deployment partition, and no wildcard character anywhere.
        // nosemgrep: javascript.lang.security.audit.detect-non-literal-regexp.detect-non-literal-regexp
        const invokeTargetPattern = new RegExp(
            `^arn:${partition}:(lambda:[a-z0-9-]+:${bridge.accountId}:function:[A-Za-z0-9_\\-]+(:[A-Za-z0-9_\\-]+)?` +
                `|sqs:[a-z0-9-]+:${bridge.accountId}:[A-Za-z0-9_\\-]+(\\.fifo)?` +
                `|events:[a-z0-9-]+:${bridge.accountId}:event-bus/[A-Za-z0-9._\\-/]+)$`
        );
        const seenTargets = new Set<string>();
        bridge.invokeTargets.forEach((target, targetIndex) => {
            const targetLabel = `${label}.invokeTargets[${targetIndex}]`;
            if (typeof target !== "string" || target == "") {
                throw new Error(`Configuration Error: ${targetLabel} must be a non-empty ARN.`);
            }
            if (/[*?]/.test(target)) {
                throw new Error(
                    `Configuration Error: ${targetLabel} '${target}' contains a wildcard; invoke targets must be exact ARNs.`
                );
            }
            const targetPartition = target.split(":")[1];
            if (deploymentPartition && targetPartition && targetPartition != deploymentPartition) {
                throw new Error(
                    `Configuration Error: ${targetLabel} '${target}' uses partition '${targetPartition}' which does not match the deployment partition '${deploymentPartition}'.`
                );
            }
            if (!invokeTargetPattern.test(target)) {
                throw new Error(
                    `Configuration Error: ${targetLabel} '${target}' must be an exact Lambda function, SQS queue or EventBridge event-bus ARN in account ${bridge.accountId}.`
                );
            }
            if (seenTargets.has(target)) {
                throw new Error(
                    `Configuration Error: ${targetLabel} '${target}' is listed more than once.`
                );
            }
            seenTargets.add(target);
        });
    });
}

/**
 * Validates app.authProvider.<provider>.additionalTokenAudiences: an array of at most
 * MAX_ADDITIONAL_TOKEN_AUDIENCES distinct, exact audience values. Each entry is compared by exact
 * string equality in the authorizer, so a wildcard, a blank entry, or surrounding whitespace (which
 * would never match) is rejected. A Cognito entry must be an app client id; an external entry must
 * not repeat lambdaAuthorizorJWTAudience, which is always accepted. Throws a Configuration Error on
 * any violation. Exported for unit testing.
 */
export function validateAdditionalTokenAudiences(
    audiences: unknown,
    label: string,
    provider: "cognito" | "external",
    primaryAudience?: string | null
): void {
    if (!Array.isArray(audiences)) {
        throw new Error(
            `Configuration Error: ${label} must be an array of audience values (leave it empty or out for none).`
        );
    }
    if (audiences.length > MAX_ADDITIONAL_TOKEN_AUDIENCES) {
        throw new Error(
            `Configuration Error: ${label} lists ${audiences.length} audiences; at most ${MAX_ADDITIONAL_TOKEN_AUDIENCES} are accepted.`
        );
    }
    const seen = new Set<string>();
    audiences.forEach((audience: unknown, index: number) => {
        const entry = `${label}[${index}]`;
        if (typeof audience !== "string" || audience.trim() === "") {
            throw new Error(`Configuration Error: ${entry} must be a non-empty string.`);
        }
        if (audience !== audience.trim()) {
            throw new Error(
                `Configuration Error: ${entry} has leading or trailing whitespace; audiences are matched exactly.`
            );
        }
        if (audience.includes("*")) {
            throw new Error(
                `Configuration Error: ${entry} must be an exact audience value; wildcards are not accepted.`
            );
        }
        if (audience.length > ADDITIONAL_TOKEN_AUDIENCE_MAX_LENGTH) {
            throw new Error(
                `Configuration Error: ${entry} exceeds ${ADDITIONAL_TOKEN_AUDIENCE_MAX_LENGTH} characters.`
            );
        }
        if (provider === "cognito" && !COGNITO_APP_CLIENT_ID_PATTERN.test(audience)) {
            throw new Error(
                `Configuration Error: ${entry} must be an Amazon Cognito app client id (letters, digits, '_' and '+', up to 128 characters) of an app client in the VAMS user pool.`
            );
        }
        if (provider === "external" && primaryAudience && audience === primaryAudience) {
            throw new Error(
                `Configuration Error: ${entry} repeats lambdaAuthorizorJWTAudience, which is always accepted; remove it from the list.`
            );
        }
        if (seen.has(audience)) {
            throw new Error(`Configuration Error: ${entry} is listed more than once.`);
        }
        seen.add(audience);
    });
}

/**
 * Validates app.pipelines.executionLogReadPrefixes: a non-empty array of distinct log-group name
 * patterns under `/aws/`, each used verbatim as an IAM resource name on the executionLogs
 * log-read grant. Throws a Configuration Error on any violation. Exported for unit testing.
 */
export function validateExecutionLogReadPrefixes(prefixes: string[]): void {
    if (!Array.isArray(prefixes) || prefixes.length == 0) {
        throw new Error(
            "Configuration Error: app.pipelines.executionLogReadPrefixes must be a non-empty array of log-group name patterns under /aws/ (leave the field out to use the defaults)."
        );
    }
    const seen = new Set<string>();
    prefixes.forEach((prefix, index) => {
        const label = `app.pipelines.executionLogReadPrefixes[${index}]`;
        if (typeof prefix !== "string" || prefix == "") {
            throw new Error(`Configuration Error: ${label} must be a non-empty string.`);
        }
        if (prefix.length > EXECUTION_LOG_READ_PREFIX_MAX_LENGTH) {
            throw new Error(
                `Configuration Error: ${label} exceeds ${EXECUTION_LOG_READ_PREFIX_MAX_LENGTH} characters.`
            );
        }
        if (prefix.includes("?")) {
            throw new Error(
                `Configuration Error: ${label} '${prefix}' must not contain '?'; only a single trailing '*' is accepted.`
            );
        }
        const firstStar = prefix.indexOf("*");
        if (firstStar !== -1 && firstStar !== prefix.length - 1) {
            throw new Error(
                `Configuration Error: ${label} '${prefix}' may carry '*' only as its final character.`
            );
        }
        if (!EXECUTION_LOG_READ_PREFIX_PATTERN.test(prefix)) {
            throw new Error(
                `Configuration Error: ${label} '${prefix}' must name a log group under /aws/<service>/ (for example /aws/vendedlogs/Pipelines/* or /aws/sagemaker/TrainingJobs); '*', '/', '/aws/*' and '/aws/<service>/*' are not accepted.`
            );
        }
        if (seen.has(prefix)) {
            throw new Error(`Configuration Error: ${label} '${prefix}' is listed more than once.`);
        }
        seen.add(prefix);
    });
}

/**
 * Throws a Configuration Error unless `bucketArn` matches `EXTERNAL_BUCKET_ARN_PATTERN`. `*` and `?`
 * are rejected because the bucket grant and its CDK Nag suppression are built from this value and a
 * wildcard would widen the grant to every matching bucket. A key prefix or trailing slash is rejected
 * because the bucket import drops it silently while the bucket registry keys on the full ARN, so the
 * prefix belongs in `baseAssetsPrefix`. Exported for unit testing.
 */
export function assertExternalBucketArnShape(bucketArn: unknown): void {
    if (typeof bucketArn !== "string" || !EXTERNAL_BUCKET_ARN_PATTERN.test(bucketArn)) {
        // JSON form, so a non-string, an empty value or trailing whitespace is visible in the message.
        throw new Error(
            `Configuration Error: external bucket ARN ${String(
                JSON.stringify(bucketArn)
            )} is not valid. It must name one bucket as arn:<partition>:s3:::<bucket-name>, with no wildcard (* or ?) and nothing after the name; the name is 3 to 63 characters of letters, digits, '.', '_' and '-', starts and ends with a letter or digit, has no '..', '.-' or '-.', and is not shaped like an IP address. List the bucket as arn:<partition>:s3:::<bucket-name> and set the key prefix in baseAssetsPrefix.`
        );
    }
}

/**
 * Validates the externalAssetBuckets configuration. A single bucket ARN may be
 * registered under multiple prefixes, but the prefixes must not overlap (S3 permits
 * only one notification configuration per bucket and cannot route an object to an
 * ambiguous prefix), and the per-bucket attributes (account, region, KMS key) must
 * be consistent across every entry for that ARN. A bucket may be in another Region of
 * the deployment's partition, except the default asset bucket, which must be in the
 * deployment Region. Throws a Configuration Error on any violation. Exported for unit
 * testing.
 */
export function validateExternalAssetBuckets(
    externalAssetBuckets: ConfigPublicAssetS3Buckets[],
    deploymentPartition: string,
    deploymentAccount?: string,
    deploymentRegion?: string
): void {
    // Normalizes a baseAssetsPrefix to a comparable form. "", "/", and undefined all
    // represent the bucket root (matches everything); any other value is returned
    // with a guaranteed single trailing slash.
    const normalizePrefix = (prefix: string | undefined): string => {
        if (!prefix || prefix == "" || prefix == "/") {
            return "/";
        }
        return prefix.endsWith("/") ? prefix : prefix + "/";
    };

    // Two prefixes "overlap" when one is a path-prefix of the other (so S3 cannot
    // unambiguously route an object to a single prefix-filtered notification). The
    // root "/" overlaps every prefix.
    const prefixesOverlap = (a: string, b: string): boolean => {
        if (a == "/" || b == "/") {
            return true;
        }
        return a == b || a.startsWith(b) || b.startsWith(a);
    };

    // Per-ARN accumulator: tracks the prefixes already registered and the
    // account/region/KMS attributes, which must be consistent across all entries for
    // the same bucket (they describe one physical bucket).
    interface SeenBucket {
        prefixes: string[];
        accountId?: string;
        region?: string;
        kmsKeyArn?: string;
    }
    const seenBuckets = new Map<string, SeenBucket>();

    const normalizeOptional = (value: string | undefined): string | undefined =>
        value && value != "" && value != "UNDEFINED" ? value : undefined;

    for (const bucketConfig of externalAssetBuckets) {
        // The external bucket ARN must name exactly one bucket: no wildcard, no key prefix. The
        // grants and the CDK Nag suppression on the bucket's objects are built from this value.
        assertExternalBucketArnShape(bucketConfig.bucketArn);

        // The external bucket ARN must use the same partition as the deployment.
        const arnPartition = bucketConfig.bucketArn.split(":")[1];
        if (arnPartition && arnPartition != deploymentPartition) {
            throw new Error(
                `Configuration Error: external bucket ARN ${bucketConfig.bucketArn} uses partition '${arnPartition}' which does not match the deployment partition '${deploymentPartition}'.`
            );
        }

        const accountId = normalizeOptional(bucketConfig.bucketAccountId);
        const region = normalizeOptional(bucketConfig.bucketRegion);
        const kmsKeyArn = normalizeOptional(bucketConfig.bucketKmsKeyArn);

        // bucketAccountId, when provided, must be a 12-digit AWS account ID.
        if (accountId) {
            if (!/^\d{12}$/.test(accountId)) {
                throw new Error(
                    `Configuration Error: external bucket ${bucketConfig.bucketArn} bucketAccountId must be a 12-digit AWS account ID.`
                );
            }
            if (deploymentAccount && accountId == deploymentAccount) {
                console.warn(
                    `Configuration Warning: external bucket ${bucketConfig.bucketArn} bucketAccountId matches the deployment account; the bucket is not actually cross-account.`
                );
            }
        }

        // bucketRegion, when provided, must be a well-formed Region name in the deployment's
        // partition. A bucket in another Region of the same partition is supported: its
        // notification topics are created in that Region by a per-Region stack. A malformed
        // value (an Availability Zone, a typo) would otherwise surface only when that stack's
        // environment fails to resolve.
        if (region) {
            if (!AWS_REGION_NAME_PATTERN.test(region)) {
                throw new Error(
                    `Configuration Error: external bucket ${bucketConfig.bucketArn} bucketRegion '${region}' is not a valid AWS Region name (for example 'us-east-1').`
                );
            }
            const regionPartition = region_info.RegionInfo.get(region).partition;
            if (regionPartition && regionPartition != deploymentPartition) {
                throw new Error(
                    `Configuration Error: external bucket ${bucketConfig.bucketArn} bucketRegion '${region}' is in partition '${regionPartition}' which does not match the deployment partition '${deploymentPartition}'. Cross-Region buckets must be in the deployment's partition.`
                );
            }
        }

        // The default asset bucket holds pipeline template data and every execution's run I/O,
        // which the workflow Lambdas and pipeline compute read and write from the deployment
        // Region. It stays in the deployment Region.
        if (bucketConfig.isDefault && region && deploymentRegion && region != deploymentRegion) {
            throw new Error(
                `Configuration Error: external bucket ${bucketConfig.bucketArn} is marked isDefault but is in '${region}' while the deployment is in '${deploymentRegion}'. The default asset bucket (pipeline template data and run I/O) must be in the deployment Region.`
            );
        }

        const prefix = normalizePrefix(bucketConfig.baseAssetsPrefix);
        const existing = seenBuckets.get(bucketConfig.bucketArn);

        if (!existing) {
            // First registration for this bucket ARN.
            seenBuckets.set(bucketConfig.bucketArn, {
                prefixes: [prefix],
                accountId,
                region,
                kmsKeyArn,
            });
            continue;
        }

        // The same bucket may be registered under multiple prefixes, but each physical
        // bucket has one set of attributes — they must match across every entry for
        // that ARN.
        if (existing.accountId != accountId) {
            throw new Error(
                `Configuration Error: external bucket ${bucketConfig.bucketArn} is registered with inconsistent bucketAccountId values across entries.`
            );
        }
        if (existing.region != region) {
            throw new Error(
                `Configuration Error: external bucket ${bucketConfig.bucketArn} is registered with inconsistent bucketRegion values across entries.`
            );
        }
        if (existing.kmsKeyArn != kmsKeyArn) {
            throw new Error(
                `Configuration Error: external bucket ${bucketConfig.bucketArn} is registered with inconsistent bucketKmsKeyArn values across entries.`
            );
        }

        // Prefixes registered for the same bucket must not overlap, otherwise S3
        // cannot route an object-created event to a single prefix-filtered topic.
        for (const otherPrefix of existing.prefixes) {
            if (prefixesOverlap(prefix, otherPrefix)) {
                const display = (value: string) => (value == "/" ? "/ (bucket root)" : value);
                throw new Error(
                    `Configuration Error: external bucket ${
                        bucketConfig.bucketArn
                    } has overlapping baseAssetsPrefix values '${display(prefix)}' and '${display(
                        otherPrefix
                    )}'. Prefixes registered for the same bucket must not overlap.`
                );
            }
        }
        existing.prefixes.push(prefix);
    }
}

/**
 * True when S3 Transfer Acceleration is requested for the VAMS-created default asset bucket. Only
 * meaningful when the bucket is created; with createNewBucket false there is no such bucket.
 */
export function createdBucketAccelerated(assetBuckets: {
    createNewBucket?: boolean;
    useS3TransferAcceleration?: boolean;
}): boolean {
    return !!assetBuckets.createNewBucket && assetBuckets.useS3TransferAcceleration === true;
}

/**
 * Whether the effective default asset bucket is accelerated. The effective default is the external
 * bucket marked isDefault when there is one (it overrides the created bucket), otherwise the
 * created bucket. The auxiliary bucket follows this value (the backend resolves it the same way),
 * so the storage stack enables acceleration on the auxiliary bucket exactly when this is true. The
 * artefacts bucket is never accelerated.
 */
export function effectiveDefaultBucketAccelerated(assetBuckets: {
    createNewBucket?: boolean;
    useS3TransferAcceleration?: boolean;
    externalAssetBuckets?: ConfigPublicAssetS3Buckets[] | null;
}): boolean {
    const externalDefault = (assetBuckets.externalAssetBuckets || []).find(
        (bucketConfig) => bucketConfig && bucketConfig.isDefault
    );
    if (externalDefault) {
        return externalDefault.useS3TransferAcceleration === true;
    }
    return createdBucketAccelerated(assetBuckets);
}

/** The bucket name in an S3 bucket ARN (arn:<partition>:s3:::<bucket>), without any key part. */
export function bucketNameFromArn(bucketArn: string): string {
    const marker = bucketArn.indexOf(":::");
    const rest = marker >= 0 ? bucketArn.substring(marker + 3) : bucketArn;
    return rest.split("/")[0];
}

/**
 * A bucket name S3 Transfer Acceleration can serve: 3 to 63 characters of lowercase letters,
 * digits and hyphens with no period, starting and ending with a letter or digit. Acceleration is
 * addressed virtual-hosted style on the wildcard certificate of s3-accelerate.amazonaws.com, which
 * does not cover a name with a period.
 */
export function isAccelerateCompatibleBucketName(bucketName: string): boolean {
    return /^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(bucketName);
}

/**
 * Validates app.assetBuckets.useS3TransferAcceleration and the same key on each external bucket
 * (#1610). Throws a Configuration Error when: the key is true outside the commercial partition;
 * the top-level key is true while no bucket is created; an accelerated external bucket has a name
 * Transfer Acceleration cannot serve; entries for one bucket ARN disagree; or an accelerated bucket
 * (including the auxiliary bucket that follows the default) is combined with a VPC-endpoint-only
 * presigned URL restriction. Exported for unit testing.
 */
export function validateS3TransferAcceleration(
    assetBuckets: {
        createNewBucket: boolean;
        useS3TransferAcceleration?: boolean;
        presignedUrlNetworkRestrictions?: ConfigPresignedUrlNetworkRestrictions;
        externalAssetBuckets?: ConfigPublicAssetS3Buckets[] | null;
    },
    deploymentPartition: string,
    allowIpRangeRestriction: boolean = ACCELERATE_ALLOWS_IP_RANGE_RESTRICTION
): void {
    const externalBuckets = (assetBuckets.externalAssetBuckets || []).filter(
        (bucketConfig) => !!bucketConfig
    );

    // A value that is not a real boolean (the string "true" is the usual one) would silently count as
    // false, so the operator would believe acceleration is on. Reject it.
    const typeProblems: string[] = [];
    if (
        assetBuckets.useS3TransferAcceleration !== undefined &&
        typeof assetBuckets.useS3TransferAcceleration !== "boolean"
    ) {
        typeProblems.push("app.assetBuckets.useS3TransferAcceleration");
    }
    externalBuckets.forEach((bucketConfig, index) => {
        if (
            bucketConfig.useS3TransferAcceleration !== undefined &&
            typeof bucketConfig.useS3TransferAcceleration !== "boolean"
        ) {
            typeProblems.push(
                `app.assetBuckets.externalAssetBuckets[${index}].useS3TransferAcceleration`
            );
        }
    });
    if (typeProblems.length > 0) {
        throw new Error(
            `Configuration Error: ${typeProblems.join(
                ", "
            )} must be a boolean (true or false, not a string).`
        );
    }
    const flaggedExternal = externalBuckets.filter(
        (bucketConfig) => bucketConfig.useS3TransferAcceleration === true
    );
    const topLevel = assetBuckets.useS3TransferAcceleration === true;

    if (!topLevel && flaggedExternal.length === 0) {
        return;
    }

    if (deploymentPartition !== "aws") {
        throw new Error(
            `Configuration Error: S3 Transfer Acceleration (app.assetBuckets.useS3TransferAcceleration, or the same key on an externalAssetBuckets entry) is available in the commercial partition only, and this deployment is in the '${deploymentPartition}' partition. Set it to false.`
        );
    }

    if (topLevel && !assetBuckets.createNewBucket) {
        throw new Error(
            "Configuration Error: app.assetBuckets.useS3TransferAcceleration is true but app.assetBuckets.createNewBucket is false, so there is no VAMS-created asset bucket to accelerate. Set useS3TransferAcceleration on the externalAssetBuckets entries instead; the auxiliary bucket follows the default asset bucket."
        );
    }

    for (const bucketConfig of flaggedExternal) {
        const bucketName = bucketNameFromArn(bucketConfig.bucketArn);
        if (!isAccelerateCompatibleBucketName(bucketName)) {
            throw new Error(
                `Configuration Error: external bucket ${bucketConfig.bucketArn} sets useS3TransferAcceleration, but its name is not valid for S3 Transfer Acceleration. The name must be 3 to 63 characters of lowercase letters, digits and hyphens with no period.`
            );
        }
    }

    // One ARN is one physical bucket, and the backend reads one row for it, so every entry for the
    // ARN must carry the same value (a missing value counts as false).
    const flagByArn = new Map<string, boolean>();
    for (const bucketConfig of externalBuckets) {
        const flag = bucketConfig.useS3TransferAcceleration === true;
        const seen = flagByArn.get(bucketConfig.bucketArn);
        if (seen !== undefined && seen !== flag) {
            throw new Error(
                `Configuration Error: external bucket ${bucketConfig.bucketArn} is registered with inconsistent useS3TransferAcceleration values across entries. One ARN is one physical bucket, so every entry for it must agree.`
            );
        }
        flagByArn.set(bucketConfig.bucketArn, flag);
    }

    // Accelerated requests reach S3 from the client's public address through CloudFront edge
    // locations, never through a VPC endpoint, so a VPC-endpoint restriction would deny them.
    // presignedUrlNetworkRestrictions is applied only to the VAMS-created asset bucket and the
    // auxiliary bucket (storageBuilder, security.ts addPresignedUrlNetworkRestrictionsToBucketPolicy),
    // so the rule applies only when one of those two is accelerated: the created bucket, or the
    // auxiliary bucket, which follows the effective default bucket. An accelerated external bucket
    // that is neither the default nor created by VAMS carries no VAMS restriction.
    const restrictions = assetBuckets.presignedUrlNetworkRestrictions;
    const restrictionCoversAcceleratedBucket =
        createdBucketAccelerated(assetBuckets) || effectiveDefaultBucketAccelerated(assetBuckets);
    if (restrictions && restrictionCoversAcceleratedBucket) {
        const hasVpce = (restrictions.allowedVpceIds || []).length > 0;
        const hasIpRanges = (restrictions.allowedIpRanges || []).length > 0;
        if (hasVpce) {
            throw new Error(
                "Configuration Error: S3 Transfer Acceleration cannot be combined with app.assetBuckets.presignedUrlNetworkRestrictions.allowedVpceIds. Accelerated requests do not arrive through a VPC endpoint, so the restriction would deny every accelerated presigned URL. Use allowedIpRanges, or turn useS3TransferAcceleration off."
            );
        }
        if (hasIpRanges && !allowIpRangeRestriction) {
            throw new Error(
                "Configuration Error: S3 Transfer Acceleration cannot be combined with app.assetBuckets.presignedUrlNetworkRestrictions.allowedIpRanges, because it is not confirmed that aws:SourceIp is the client's address for accelerated requests. Remove the IP-range restriction, or turn useS3TransferAcceleration off."
            );
        }
    }
}

/**
 * Validates app.assetBuckets.tagSyncedObjects and the same key on each external bucket: each is a
 * real boolean when set. A string such as "false" would otherwise read as true.
 */
export function validateTagSyncedObjects(assetBuckets: {
    tagSyncedObjects?: boolean;
    externalAssetBuckets?: ConfigPublicAssetS3Buckets[] | null;
}): void {
    const problems: string[] = [];
    if (
        assetBuckets.tagSyncedObjects !== undefined &&
        typeof assetBuckets.tagSyncedObjects !== "boolean"
    ) {
        problems.push("app.assetBuckets.tagSyncedObjects");
    }
    (assetBuckets.externalAssetBuckets || []).forEach((bucketConfig, index) => {
        if (
            bucketConfig &&
            bucketConfig.tagSyncedObjects !== undefined &&
            typeof bucketConfig.tagSyncedObjects !== "boolean"
        ) {
            problems.push(`app.assetBuckets.externalAssetBuckets[${index}].tagSyncedObjects`);
        }
    });
    if (problems.length > 0) {
        throw new Error(
            `Configuration Error: ${problems.join(
                ", "
            )} must be a boolean (true or false, not a string).`
        );
    }
}

export interface ConfigPresignedUrlNetworkRestrictions {
    allowedIpRanges: string[];
    allowedVpceIds: string[];
}

export interface ConfigPublicAssetS3Buckets {
    bucketArn: string;
    baseAssetsPrefix: string;
    defaultSyncDatabaseId: string;
    // Marks this imported bucket as the VAMS default asset bucket (houses all pipeline template
    // data + execution-time run I/O under the pipelines/ prefix). At most one bucket across the
    // deployment may be the default. When createNewBucket is false, exactly one external bucket
    // must set this true; when createNewBucket is true, an external bucket set true overrides the
    // created bucket as the default.
    isDefault?: boolean;
    // Optional cross-account / encryption fields. Required for buckets that live
    // in a different account (bucketAccountId) or use a customer managed KMS key
    // (bucketKmsKeyArn). bucketRegion is the bucket's Region and defaults to the
    // deployment Region; a bucket in another Region gets its notification topics
    // (and, with CMK encryption, a regional key) in that Region.
    bucketAccountId?: string;
    bucketRegion?: string;
    bucketKmsKeyArn?: string;
    // Intent to serve presigned URLs for this bucket through S3 Transfer Acceleration (#1610).
    // VAMS never enables acceleration on a bucket it does not own: the bucket owner enables it
    // before deployment and the deployment fails, naming the bucket, when it is not enabled.
    // Commercial partition only; missing means false. Entries for one bucket ARN must agree.
    useS3TransferAcceleration?: boolean;
    // Bucket sync writes the VAMS:databaseId and VAMS:assetId object tags on every file version it
    // syncs from this registration. Missing means true.
    tagSyncedObjects?: boolean;
    // The folder layout of new assets under baseAssetsPrefix (#1979): "{assetId}" or
    // "{databaseId}/{assetId}". Read only when the deployment creates the registration's row; a row
    // that exists keeps its stored layout (assetLayoutOf). Missing gives a new row
    // "{databaseId}/{assetId}", and a new row whose prefix already holds objects needs it set.
    assetLayout?: string;
    // Whether a direct write into a folder no asset owns creates an asset. Missing means true.
    autoCreateAssets?: boolean;
    // Whether a direct write into a folder named after a database that does not exist creates that
    // database on this registration. Only with assetLayout "{databaseId}/{assetId}". Missing means false.
    autoCreateDatabases?: boolean;
}

/** Whether an assetLayout value is unset: undefined, null, "" or "UNDEFINED", as other optional fields. */
function assetLayoutUnset(value: unknown): boolean {
    return value === undefined || value === null || value === "" || value === "UNDEFINED";
}

/**
 * The layout an asset bucket entry gives a registration row the deployment creates, and whether the
 * entry set it (an unset assetLayout takes ASSET_LAYOUT_DEFAULT). The configuration is
 * not rewritten with the default, so a configuration file written back keeps the difference between a
 * chosen layout and the default.
 */
export function assetLayoutOf(entry: { assetLayout?: string | null } | undefined | null): {
    layout: string;
    explicit: boolean;
} {
    const value = entry ? entry.assetLayout : undefined;
    if (assetLayoutUnset(value)) {
        return { layout: ASSET_LAYOUT_DEFAULT, explicit: false };
    }
    return { layout: String(value), explicit: true };
}

/**
 * Validates the layout settings of the bucket VAMS creates (app.assetBuckets) and of each external
 * entry (#1979): assetLayout is one of ASSET_LAYOUTS when set; autoCreateAssets and
 * autoCreateDatabases are real booleans when set; autoCreateDatabases is true only together with an
 * assetLayout of "{databaseId}/{assetId}" set on the same entry, because a stored "{assetId}" row
 * (a registration from an earlier version) would keep its layout and never name a database.
 */
export function validateAssetLayouts(assetBuckets: {
    assetLayout?: string | null;
    autoCreateAssets?: boolean;
    autoCreateDatabases?: boolean;
    externalAssetBuckets?: ConfigPublicAssetS3Buckets[] | null;
}): void {
    const entries: Array<{ path: string; entry: any }> = [
        { path: "app.assetBuckets", entry: assetBuckets },
        ...(assetBuckets.externalAssetBuckets || []).map((entry, index) => ({
            path: `app.assetBuckets.externalAssetBuckets[${index}]`,
            entry,
        })),
    ];
    for (const { path, entry } of entries) {
        if (!entry) {
            continue;
        }
        const value = entry.assetLayout;
        if (!assetLayoutUnset(value)) {
            if (typeof value !== "string" || !ASSET_LAYOUTS.includes(value)) {
                throw new Error(
                    `Configuration Error: ${path}.assetLayout must be "${ASSET_LAYOUT_ASSET_ID}" or "${ASSET_LAYOUT_DATABASE_ASSET_ID}". Fixed leading folders belong in baseAssetsPrefix.`
                );
            }
        }
        for (const flag of ["autoCreateAssets", "autoCreateDatabases"]) {
            if (entry[flag] !== undefined && typeof entry[flag] !== "boolean") {
                throw new Error(
                    `Configuration Error: ${path}.${flag} must be a boolean (true or false, not a string).`
                );
            }
        }
        if (entry.autoCreateDatabases === true && value !== ASSET_LAYOUT_DATABASE_ASSET_ID) {
            throw new Error(
                `Configuration Error: ${path}.autoCreateDatabases is true, which needs ${path}.assetLayout set to "${ASSET_LAYOUT_DATABASE_ASSET_ID}". A registration with the "${ASSET_LAYOUT_ASSET_ID}" layout never names a database in its folders.`
            );
        }
    }
}

/**
 * Defaults and validates `app.assetBuckets.runtimeRegistration` (#1735). An absent block or key takes
 * its default (`enabled` false, `regions` [], `maxBuckets` 25). Throws a Configuration Error for a
 * value of the wrong type, a `maxBuckets` outside 1-250, a `regions` entry that is not a Region name
 * of the deployment's partition, is listed twice or is the deployment Region, and for any `regions`
 * entry in the AWS GovCloud (US) or AWS European Sovereign Cloud partitions, where run-time buckets in
 * other Regions wait for partition validation. Warns when the switch is on with pre-created VAMS
 * roles, which must carry the asset-bucket access tags. Exported for unit testing.
 */
export function validateRuntimeBucketRegistration(config: {
    env: { region?: string; partition?: string };
    app: {
        assetBuckets: { runtimeRegistration?: unknown };
        iamRoleConfig?: { useCustomVamsStackRoles?: boolean };
    };
}): void {
    const path = "app.assetBuckets.runtimeRegistration";
    const raw = config.app.assetBuckets.runtimeRegistration;
    if (raw === undefined || raw === null) {
        config.app.assetBuckets.runtimeRegistration = {
            enabled: false,
            regions: [],
            maxBuckets: RUNTIME_BUCKETS_DEFAULT_MAX,
        };
        return;
    }
    if (typeof raw !== "object" || Array.isArray(raw)) {
        throw new Error(
            `Configuration Error: ${path} must be an object, for example ` +
                '{"enabled": false, "regions": [], "maxBuckets": 25}.'
        );
    }
    const block = raw as { enabled?: unknown; regions?: unknown; maxBuckets?: unknown };
    if (block.enabled === undefined) {
        block.enabled = false;
    } else if (typeof block.enabled !== "boolean") {
        throw new Error(
            `Configuration Error: ${path}.enabled must be a boolean (true or false, not a string).`
        );
    }
    if (block.regions === undefined || block.regions === null) {
        block.regions = [];
    } else if (
        !Array.isArray(block.regions) ||
        block.regions.some((region) => typeof region !== "string")
    ) {
        throw new Error(
            `Configuration Error: ${path}.regions must be a list of AWS Region names, for example ["us-west-2"].`
        );
    }
    if (block.maxBuckets === undefined || block.maxBuckets === null) {
        block.maxBuckets = RUNTIME_BUCKETS_DEFAULT_MAX;
    } else if (
        typeof block.maxBuckets !== "number" ||
        !Number.isInteger(block.maxBuckets) ||
        block.maxBuckets < 1 ||
        block.maxBuckets > RUNTIME_BUCKETS_MAX_LIMIT
    ) {
        throw new Error(
            `Configuration Error: ${path}.maxBuckets must be an integer from 1 to ${RUNTIME_BUCKETS_MAX_LIMIT}.`
        );
    }

    const regions = block.regions as string[];
    const partition = config.env.partition || "";
    const deploymentRegion = config.env.region || "";
    if (regions.length > 0 && (partition === "aws-us-gov" || partition === "aws-eusc")) {
        throw new Error(
            `Configuration Error: ${path}.regions must be empty in the '${partition}' partition. ` +
                "Buckets registered at run time stay in the deployment Region there until other Regions are validated."
        );
    }
    const seen = new Set<string>();
    for (const region of regions) {
        if (!AWS_REGION_NAME_PATTERN.test(region)) {
            throw new Error(
                `Configuration Error: ${path}.regions entry '${region}' is not a valid AWS Region name (for example 'us-west-2').`
            );
        }
        if (seen.has(region)) {
            throw new Error(
                `Configuration Error: ${path}.regions lists '${region}' more than once.`
            );
        }
        seen.add(region);
        if (region === deploymentRegion) {
            throw new Error(
                `Configuration Error: ${path}.regions lists the deployment Region '${region}', which is always allowed. List only other Regions.`
            );
        }
        const regionPartition = region_info.RegionInfo.get(region).partition;
        if (regionPartition && partition && regionPartition !== partition) {
            throw new Error(
                `Configuration Error: ${path}.regions entry '${region}' is in partition '${regionPartition}', not the deployment partition '${partition}'.`
            );
        }
    }

    if (block.enabled === true && config.app.iamRoleConfig?.useCustomVamsStackRoles === true) {
        console.warn(
            `Configuration Warning: ${path}.enabled is true with app.iamRoleConfig.useCustomVamsStackRoles. ` +
                "Pre-created VAMS roles must carry vams:stackname and the access tags vams:assetBucketsRead and " +
                "vams:assetBucketsWrite that the synth lists for each role in cdk.out/vams-iam-role-bundle.json, or " +
                "they cannot reach buckets registered at run time; vams-iam-roles plan and apply set them. Check a " +
                "role with: aws iam list-role-tags --role-name <role name>. See the external bucket guide."
        );
    }
}

/** Whether buckets can be registered at run time (`app.assetBuckets.runtimeRegistration.enabled`). */
export function isRuntimeBucketsEnabled(config: ConfigPublic): boolean {
    return config.app.assetBuckets?.runtimeRegistration?.enabled === true;
}

/**
 * External asset bucket entries whose bucketRegion is set and differs from the
 * deployment Region. Shared by getConfig() and the stacks that create per-Region
 * resources so the two agree on what "cross-Region" means.
 */
export function crossRegionExternalBuckets(
    externalAssetBuckets: ConfigPublicAssetS3Buckets[] | undefined,
    deploymentRegion: string
): ConfigPublicAssetS3Buckets[] {
    return (externalAssetBuckets || []).filter((bucketConfig) => {
        const region = bucketConfig && bucketConfig.bucketRegion;
        return !!region && region != "" && region != "UNDEFINED" && region != deploymentRegion;
    });
}

/** Distinct Regions of the cross-Region external buckets, in configuration order. */
export function crossRegionExternalBucketRegions(
    externalAssetBuckets: ConfigPublicAssetS3Buckets[] | undefined,
    deploymentRegion: string
): string[] {
    return Array.from(
        new Set(
            crossRegionExternalBuckets(externalAssetBuckets, deploymentRegion).map(
                (bucketConfig) => bucketConfig.bucketRegion as string
            )
        )
    );
}

/**
 * The Regions the VPC reaches Amazon S3 in through a cross-Region interface endpoint: the Regions
 * of the cross-Region external asset buckets when the VPC builder creates those endpoints (the VPC
 * on, addVpcEndpoints and addCrossRegionS3Endpoints on, not a context-only synth), otherwise none.
 * The VPC builder creates one endpoint per Region returned, and the isolated-subnet pipelines set
 * the same list on their vamsExecute Lambdas as the Regions an input may come from, so the two
 * cannot drift apart. With app.assetBuckets.runtimeRegistration on, the Regions a bucket may be
 * registered in at run time (`regions`) follow the external buckets' Regions, each once (#1735).
 */
export function crossRegionS3EndpointRegions(config: ConfigPublic): string[] {
    const vpcConfig = config.app.useGlobalVpc;
    if (
        !vpcConfig.enabled ||
        !vpcConfig.addVpcEndpoints ||
        !vpcConfig.addCrossRegionS3Endpoints ||
        config.env.loadContextIgnoreVPCStacks
    ) {
        return [];
    }
    const runtimeRegions = isRuntimeBucketsEnabled(config)
        ? config.app.assetBuckets.runtimeRegistration?.regions ?? []
        : [];
    return Array.from(
        new Set([
            ...crossRegionExternalBucketRegions(
                config.app.assetBuckets.externalAssetBuckets,
                config.env.region
            ),
            ...runtimeRegions.filter((region) => region !== config.env.region),
        ])
    );
}

/**
 * Whether the deployment builds the system-workflow reindexer: the `vectorReindexer` Lambda, the
 * system-workflow launch queue and its launcher, their dead-letter queues and alarms, and the
 * `lambdaFunctions/vectorReindexer` parameter. True whenever the system GenAI metadata pipeline is
 * enabled and registers its workflow, which the reindexer launches, with vector search on or off. With
 * vector search off a reindex run (`enqueue`) is the bulk way to analyze files that predate the
 * pipeline. Vector search on always builds it (getConfig() also requires the pipeline and its
 * registration then). Read after getConfig() has resolved `autoRegisterWithVAMS`.
 */
export function systemWorkflowReindexerEnabled(config: ConfigPublic): boolean {
    const pipeline = config.app.pipelines.useSystemGenAiMetadata;
    return (
        config.app.vectorSearch?.enabled === true ||
        (pipeline?.enabled === true && pipeline.autoRegisterWithVAMS === true)
    );
}

/**
 * The REST API custom domain host, or undefined when `app.api.apiGatewayRest.customDomain` is off.
 *
 * The REST API construct, the amplify-config function and the web CSP all read the host from here,
 * so the domain the API serves, the base URL the clients are given and the origin the browser may
 * call cannot disagree.
 */
export function apiCustomDomainHost(config: ConfigPublic): string | undefined {
    const customDomain = config.app.api.apiGatewayRest.customDomain;
    return customDomain && customDomain.enabled ? customDomain.domainHost : undefined;
}

/**
 * Whether the deployment serves the web app through a web distribution, CloudFront or an ALB. The
 * core stack builds the static web stack, which publishes the web URL parameters, only then; the
 * secure-config function gets the web URL parameter's name only then, so an API-only deployment
 * answers an empty web URL without a Parameter Store lookup.
 */
export function webDistributionEnabled(config: ConfigPublic): boolean {
    return config.app.useAlb.enabled || config.app.useCloudFront.enabled;
}

// One externally owned pipeline bridge allowed to register sub-executions on the orchestration bus.
// The bus resource policy grants events:PutEvents to the account root carrying an aws:PrincipalArn
// condition on roleArnPattern, so only roles matching the pattern can publish. invokeTargets lists
// the exact Lambda function, SQS queue and EventBridge bus ARNs in accountId that the shared workflow
// state-machine role may call for pipelines bound to that bridge.
export interface ConfigPublicExternalPipelineBridge {
    accountId: string; // 12-digit AWS account id of the bridge
    roleArnPattern: string; // arn:<partition>:iam::<accountId>:role/<path-or-name>, trailing * allowed
    invokeTargets?: string[]; // exact ARNs in accountId the workflow role may invoke (no wildcards)
}

//Public config values that should go into a configuration file
export interface ConfigPublic {
    name: string;
    env: {
        account: string;
        region: string;
        partition: string;
        coreStackName: string; //Will get overwritten always when generated
        loadContextIgnoreVPCStacks: boolean;
    };
    //removalPolicy: RemovalPolicy;
    //autoDelete: boolean;
    app: {
        baseStackName: string;
        assetBuckets: {
            createNewBucket: boolean;
            defaultNewBucketSyncDatabaseId: string;
            presignedUrlNetworkRestrictions: ConfigPresignedUrlNetworkRestrictions;
            // S3 Transfer Acceleration for the VAMS-created default asset bucket and, together
            // with it, the auxiliary bucket (#1610). Commercial partition only. Default false.
            useS3TransferAcceleration: boolean;
            // Bucket sync tags every file version it syncs from the VAMS-created bucket with
            // VAMS:databaseId and VAMS:assetId. Default true.
            tagSyncedObjects: boolean;
            // The folder layout of new assets in the VAMS-created bucket (#1979), as on an external
            // entry. Unset gives a new row "{databaseId}/{assetId}"; a stored row keeps its layout.
            assetLayout?: string;
            // Whether a direct write into a folder of the VAMS-created bucket that no asset owns creates
            // an asset. Default true.
            autoCreateAssets: boolean;
            // Whether a direct write into a folder named after a database that does not exist creates
            // that database. Only with assetLayout "{databaseId}/{assetId}". Default false.
            autoCreateDatabases: boolean;
            // Registering, changing and removing asset buckets at run time through the /buckets
            // routes (VAMS_APP_FEATURES.RUNTIMEBUCKETS). Off by default; see
            // validateRuntimeBucketRegistration.
            runtimeRegistration: {
                // Deploys the /buckets management routes. Default false.
                enabled: boolean;
                // Regions other than the deployment Region a run-time bucket may be in. [] (the
                // default) allows the deployment Region only.
                regions: string[];
                // The most run-time registrations that are not deleted. Default 25.
                maxBuckets: number;
            };
            externalAssetBuckets: [ConfigPublicAssetS3Buckets];
        };
        adminUserId: string;
        adminEmailAddress: string;
        iamRoleConfig: {
            useCustomBootstrapRoles: boolean;
            useCustomVamsStackRoles: boolean;
        };
        useFips: boolean;
        useWaf: boolean;
        // Workflow execution run cap and fair queue. An absent block is disabled; getConfig() fills every key.
        workflows?: {
            executionQueue?: {
                enabled: boolean;
                // Most user runs in flight at once; 0 is unlimited.
                maxInFlight: number;
                // Most system runs in flight at once; 0 is unlimited.
                systemMaxInFlight: number;
                // Most runs waiting per lane; a launch past it answers 429.
                maxQueued: number;
                // A run still queued after this many hours ends TIMED_OUT.
                maxQueueWaitHours: number;
                // perAsset, perWorkflow or none.
                fairness: string;
            };
        };
        addStackCloudTrailLogs: boolean;
        useKmsCmkEncryption: {
            enabled: boolean;
            optionalExternalCmkArn: string;
        };
        govCloud: {
            enabled: boolean;
            il6Compliant: boolean;
        };
        useGlobalVpc: {
            enabled: boolean;
            useForAllLambdas: boolean;
            addVpcEndpoints: boolean;
            // One Amazon S3 interface endpoint per distinct external-bucket Region that differs
            // from the deployment Region, created in the isolated subnets with private DNS, so
            // in-VPC Lambdas and pipelines reach those buckets without internet egress.
            // Cross-Region AWS PrivateLink is offered in the commercial partition only.
            addCrossRegionS3Endpoints: boolean;
            optionalExternalVpcId: string;
            optionalExternalIsolatedSubnetIds: string;
            optionalExternalPrivateSubnetIds: string;
            optionalExternalPublicSubnetIds: string;
            vpcCidrRange: string;
            // Subnet masks of a VPC that VAMS creates (not an imported one). A key left out keeps
            // the default; see lib/helper/vpcSubnetLayout.ts. Changing the mask of a subnet group
            // that is already deployed replaces its subnets.
            isolatedSubnetCidrMask: number;
            privateSubnetCidrMask: number;
            publicSubnetCidrMask: number;
        };
        openSearch: {
            useServerless: {
                enabled: boolean;
                nextGen: boolean;
                allowPublic: boolean;
                enableStandbyReplicas: boolean;
                minIndexingOcu: number;
                maxIndexingOcu: number;
                minSearchOcu: number;
                maxSearchOcu: number;
                deployDeferredIndexSchema: boolean;
            };
            useProvisioned: {
                enabled: boolean;
                availabilityZoneCount: number;
                numberOfShards: number;
                dataNodeInstanceType: string;
                masterNodeInstanceType: string;
                ebsInstanceNodeSizeGb: number;
            };
            reindexOnCdkDeploy: boolean;
        };
        vectorSearch: {
            enabled: boolean;
            indexingConcurrency: number;
            reindexOnCdkDeploy: boolean;
        };
        useLocationService: {
            enabled: boolean;
        };
        useAlb: {
            enabled: boolean;
            usePublicSubnet: boolean;
            addAlbS3SpecialVpcEndpoint: boolean;
            domainHost: string;
            certificateArn: string;
            optionalHostedZoneId: string;
        };
        useCloudFront: {
            enabled: boolean;
            customDomain: {
                enabled: boolean;
                domainHost: string;
                certificateArn: string;
                optionalHostedZoneId: string;
            };
        };
        pipelines: {
            deadlineCloudExecutionTypeEnabled: boolean;
            externalPipelineBridges: ConfigPublicExternalPipelineBridge[];
            executionLogReadPrefixes: string[];
            useConversion3dBasic: {
                enabled: boolean;
                autoRegisterWithVAMS: boolean;
                /** Read STEP (.step, .stp) input. The container image then includes cascadio (Open
                 *  CASCADE, LGPL-2.1 with the OCCT exception); without it a STEP run is refused before
                 *  download. Absent = false. */
                enableStepInput: boolean;
                /** AWS Batch Fargate tier for models the Lambda function cannot convert (off by default;
                 *  needs app.useGlobalVpc.enabled). Absent = off, largest job 120 GiB. */
                batchTier: {
                    enabled: boolean;
                    /** Memory in GiB of the largest job the tier may start: 30, 60 or 120. */
                    maxMemoryGiB: number;
                };
                /** The NVIDIA converter: native CAD input (Creo, JT, CATIA, NX, SolidWorks, Inventor,
                 *  Solid Edge, Parasolid, ACIS, DGN, IFC, IGES) through the `batch-cad` image. Needs
                 *  batchTier.enabled. The operator accepts the converter vendor's licence terms by
                 *  building the image. Absent = all keys false. */
                nvidiaCadConverter: {
                    /** Build the `batch-cad` image and its job definitions. Absent = false. */
                    enabled: boolean;
                    /** DWG, DXF, Revit (RVT, RFA) input through the same converter. Needs `enabled`.
                     *  Absent = false. */
                    enableAutoCadRevitInput: boolean;
                    /** Run on CPU-only Fargate instead of NVIDIA GPU instances. NVIDIA's terms license
                     *  Omniverse components to run on NVIDIA Platforms, so this may need a
                     *  licence from NVIDIA that the customer procures first. Absent = false (GPU instances). */
                    cpuOnlyWithLicense: boolean;
                    /** Build the `batch-cad` image in AWS CodeBuild instead of on the deploying host.
                     *  Absent = false. */
                    useCodeBuild: boolean;
                    /** Instance types of the GPU compute environment. Absent = the default list. */
                    instanceTypes: string[];
                };
            };
            useConversionCoordinateTransform: {
                enabled: boolean;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
            };
            useCogConversion: {
                enabled: boolean;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
            };
            useGenAiCadStepAgent: {
                enabled: boolean;
                // Where the agent container runs. "agentcore" is Amazon Bedrock AgentCore Runtime
                // (commercial partition only, CodeBuild-built arm64 image, warm sessions);
                // "fargate" is AWS Batch on Fargate in the private pipeline subnets.
                runtime: "agentcore" | "fargate";
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
                bedrockModelId: string;
                // OpenAI is opt-in: both empty disables the "openai" model provider for every run.
                openAi: {
                    modelId: string;
                    apiKeySecretArn: string;
                };
                // Deployment master switch for the agent's web search / page fetch tools.
                allowInternetResearch: boolean;
                // The Amazon Bedrock guardrail every model invocation and every fetched page runs
                // through (a PROMPT_ATTACK input filter at least). Both empty: the deployment
                // creates one; both set: an existing guardrail id and numbered version (or DRAFT).
                bedrockGuardrail: {
                    guardrailId: string;
                    guardrailVersion: string;
                };
                agentCore: {
                    // Fixed runtime session ids reused across runs so a session stays warm; 0 uses a
                    // fresh session per run.
                    warmSessionSlots: number;
                    idleRuntimeSessionTimeoutSeconds: number;
                    maxLifetimeSeconds: number;
                };
                // Wall-clock bound for one agent run, enforced by the container.
                maxRunSeconds: number;
            };
            usePreviewPcPotreeViewer: {
                enabled: boolean;
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
            };
            useSplatToolbox: {
                enabled: boolean;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
            };
            useGenAiVideoSopBom: {
                enabled: boolean;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                bedrockModelId: string;
                limits: {
                    maxVideoFiles: number;
                    maxTotalDurationMinutes: number;
                };
            };
            useRapidPipeline: {
                useEcs: {
                    enabled: boolean;
                    ecrContainerImageURI: string;
                    autoRegisterWithVAMS: boolean;
                };
                useEks: {
                    enabled: boolean;
                    ecrContainerImageURI: string;
                    autoRegisterWithVAMS: boolean;
                    eksClusterVersion: string;
                    nodeInstanceType: string;
                    minNodes: number;
                    maxNodes: number;
                    desiredNodes: number;
                    jobTimeout: number;
                    jobMemory: string;
                    jobCpu: string;
                    jobBackoffLimit: number;
                    jobTTLSecondsAfterFinished: number;
                    observability: {
                        enableControlPlaneLogs: boolean;
                        enableContainerInsights: boolean;
                    };
                };
            };
            useModelOps: {
                enabled: boolean;
                ecrContainerImageURI: string;
                autoRegisterWithVAMS: boolean;
            };
            useIsaacLabTraining: {
                enabled: boolean;
                acceptNvidiaEula: boolean;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                keepWarmInstance: boolean;
                instanceTypes: string[];
            };
            usePreview3dThumbnail: {
                enabled: boolean;
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
                computeTiers: {
                    standard: {
                        vcpu: number;
                        memoryGiB: number;
                    };
                    large: {
                        vcpu: number;
                        memoryGiB: number;
                    };
                };
                largeTierThresholdGiB: number;
                /** Most trigger launches per minute of the 3D Preview Thumbnail workflow (0 is unlimited). */
                launchRate?: { perAssetPerMinute: number; perWorkflowPerMinute: number };
            };
            /**
             * Media previews (images, TGA/TIFF and video): a Media Preview Thumbnail workflow on the 3D
             * preview thumbnail container, which deploys when this or usePreview3dThumbnail is enabled.
             * A missing block or key means off.
             */
            useMediaPreviews: {
                enabled: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
                /**
                 * Also write a smaller JPEG for an image the web already shows as its own preview
                 * (under 5 MiB), when the JPEG is meaningfully smaller. Off by default.
                 */
                downscaleSelfPreviewableImages: boolean;
                /** Most trigger launches per minute of the Media Preview Thumbnail workflow (0 is unlimited). */
                launchRate?: { perAssetPerMinute: number; perWorkflowPerMinute: number };
            };
            useSystemGenAiMetadata: {
                enabled: boolean;
                /** Most trigger launches per minute of the system GenAI metadata workflow (0 is unlimited). */
                launchRate?: { perAssetPerMinute: number; perWorkflowPerMinute: number };
                autoRegisterWithVAMS: boolean;
                autoRegisterAutoTriggerOnFileUpload: boolean;
                useFargateRenderer: boolean;
                useGenAiAnalysis: boolean;
                bedrockModels: {
                    analysisModelId: string;
                    textModelId: string;
                    analysisModelSupportsImages: boolean;
                    embeddingModelId: string;
                    embeddingDimensions: number;
                    inference: {
                        maxTokens: number;
                        temperature: number | null;
                    };
                };
                lambdaLimits: {
                    maxInputFileSizeMb: number;
                    maxPointCloudPoints: number;
                };
                bedrockGuardrail: {
                    guardrailIdentifier: string;
                    guardrailVersion: string;
                    create: {
                        enabled: boolean;
                        promptAttackInputStrength: SystemGenAiGuardrailPromptAttackStrength;
                        piiFilter: SystemGenAiGuardrailPiiFilter;
                    };
                };
            };
            useNvidiaCosmos: {
                enabled: boolean;
                huggingFaceToken: string;
                /** Existing Secrets Manager secret (complete ARN) holding the token; exactly one of this and huggingFaceToken. */
                huggingFaceTokenSecretArn?: string;
                useCodeBuild: boolean;
                useWarmInstances: boolean;
                warmInstanceCount: number;
                modelsPredict: {
                    text2world2B_v2: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    video2world2B_v2: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    text2world14B_v2: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    video2world14B_v2: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                };
                modelsTransfer?: {
                    transfer2B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                };
                modelsReason?: {
                    reason2B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    reason8B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                };
            };
            useNvidiaCosmos3: {
                enabled: boolean;
                huggingFaceToken: string;
                /** Existing Secrets Manager secret (complete ARN) holding the token; exactly one of this and huggingFaceToken. */
                huggingFaceTokenSecretArn?: string;
                useCodeBuild: boolean;
                useWarmInstances: boolean;
                warmInstanceCount: number;
                modelsOmni: {
                    nano16B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    super64B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    superText2Image64B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    superImage2Video64B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    edge4B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    edgeReason4B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                    nanoReason16B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        autoTriggerOnFileExtensionsUpload: string;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                };
            };
            useNvidiaGr00t: {
                enabled: boolean;
                huggingFaceToken: string;
                /** Existing Secrets Manager secret (complete ARN) holding the token; exactly one of this and huggingFaceToken. */
                huggingFaceTokenSecretArn?: string;
                useCodeBuild: boolean;
                useWarmInstances: boolean;
                warmInstanceCount: number;
                modelsFinetune: {
                    gr00tN1_7_3B: {
                        enabled: boolean;
                        autoRegisterWithVAMS: boolean;
                        instanceTypes: string[];
                        maxVCpus: number;
                    };
                };
            };
            /**
             * NVIDIA FoundationFlow scene flow, an NVIDIA Isaac research model (not a Cosmos model) in its
             * own nested stack. Its code and weights are licensed for non-commercial research or evaluation
             * use only, so enabling it requires `acceptNvidiaNonCommercialLicense: true`.
             */
            useNvidiaFoundationFlow: {
                enabled: boolean;
                acceptNvidiaNonCommercialLicense: boolean;
                huggingFaceToken: string;
                /** Existing Secrets Manager secret (complete ARN) holding the token; exactly one of this and huggingFaceToken. */
                huggingFaceTokenSecretArn?: string;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                autoTriggerOnFileExtensionsUpload: string;
                instanceTypes: string[];
                maxVCpus: number;
            };
            useImageTo3d: {
                enabled: boolean;
                huggingFaceToken: string;
                /** Existing Secrets Manager secret (complete ARN) holding the token; exactly one of this and huggingFaceToken. */
                huggingFaceTokenSecretArn?: string;
                useCodeBuild: boolean;
                autoRegisterWithVAMS: boolean;
                autoTriggerOnFileExtensionsUpload: string;
                instanceTypes: string[];
                maxVCpus: number;
                // Raise by one to start every model on an empty weight cache at its next run: generation N
                // reads and writes `hf_cache/gN/<model>` on EFS and `imageTo3d/hf_cache/gN/<model>/` in S3,
                // and 0 uses `hf_cache/<model>` and `imageTo3d/hf_cache/<model>/`. Running jobs keep theirs.
                modelCacheGeneration: number;
                models: {
                    sam3d: { enabled: boolean };
                    stable3dgen: { enabled: boolean };
                    trellis2: { enabled: boolean };
                    triposr: { enabled: boolean };
                    step1x3d: { enabled: boolean };
                    hunyuan3d: { enabled: boolean };
                    blenderagent: {
                        enabled: boolean;
                        bedrockModelId: string;
                        useStabilityImageEditing: boolean;
                    };
                };
            };
            // Download as Zip: user zip download jobs and the zipArchive system pipeline. The job
            // table, the vams.preparedDownloads/ lifecycle rule and the API routes deploy always;
            // `enabled` adds the zipArchive pipeline and the feature switch (routes answer 404 while it
            // is false). Every key is optional (see ZIP_DOWNLOADS_DEFAULTS).
            useZipDownloads: {
                enabled: boolean;
                maxFilesPerRequest: number;
                maxTotalBytesPerRequest: number;
                maxActiveRequestsPerUser: number;
                computeVcpu: number;
                computeMemoryGiB: number;
                useCodeBuild: boolean;
            };
        };
        addons: {
            useGarnetFramework: {
                enabled: boolean;
                garnetApiEndpoint: string;
                garnetApiToken: string;
                garnetIngestionQueueSqsUrl: string;
            };
            usePhysnaSync: {
                enabled: boolean;
                tenantId: string;
                apiBaseEndpoint: string;
                authTokenEndpoint: string;
                authType: string;
                credentialsSecretArn: string;
                clientId: string;
                clientSecret: string;
            };
        } & ConfigAddonLane;
        authProvider: {
            presignedUrlTimeoutSeconds: number;
            authorizerOptions: {
                allowedIpRanges: string[][];
                // Optional role name automatically granted to every authenticated user
                // who has no explicitly-assigned role. Primarily used with external IdP
                // logins so users get baseline access (e.g. "basicReadOnly")
                // without manual per-user role assignment. Empty string disables it.
                defaultUserRoleName?: string;
            };
            useCognito: {
                enabled: boolean;
                useSaml: boolean;
                useOidc: boolean;
                useUserPasswordAuthFlow: boolean;
                credTokenTimeoutSeconds: number;
                // When true, the user pool declares the `custom:groups` attribute that user pools created
                // by earlier versions carry; Amazon Cognito keeps a custom attribute for the life of the pool.
                retainLegacyGroupsAttribute: boolean;
                // Extra app client ids of the VAMS user pool whose ID and access tokens the API accepts,
                // alongside the web app client, e.g. a client registered for a remote MCP server.
                // Empty (the default) accepts the web app client only.
                additionalTokenAudiences?: string[];
            };
            useExternalOAuthIdp: {
                enabled: boolean;
                idpDisplayName: string;
                idpAuthProviderUrl: string;
                idpAuthClientId: string;
                idpAuthProviderScope: string;
                idpAuthProviderScopeMfa: string;
                idpAuthPrincipalDomain: string;
                idpAuthProviderTokenEndpoint: string;
                idpAuthProviderAuthorizationEndpoint: string;
                idpAuthProviderDiscoveryEndpoint: string;
                lambdaAuthorizorJWTIssuerUrl: string;
                lambdaAuthorizorJWTAudience: string;
                // Token claims compared with lambdaAuthorizorJWTAudience and additionalTokenAudiences, in order; the first one
                // present must name one of them. "aud" and/or "client_id". Default ["aud"].
                lambdaAuthorizorJWTAudienceClaims: string[];
                // Token claim whose value is the VAMS user id, for the authorizer and the web
                // application. "" (default) = not set: cognito:username, then username, then sub.
                lambdaAuthorizorJWTUserIdClaim: string;
                // Extra `aud` values the API accepts from the external IdP, alongside
                // lambdaAuthorizorJWTAudience. Empty (the default) accepts that audience only.
                additionalTokenAudiences?: string[];
            };
        };
        webUi: {
            optionalBannerHtmlMessage: string;
            allowUnsafeEvalFeatures: boolean;
            allowLocalhostAuthCallbacks: boolean;
        };
        auditLogging: {
            // Whether read actions (gets, lists, searches) write audit records. Absent = true.
            recordReads: boolean;
            // Audit log search: an on/off switch and its limits. Absent block or key = the default.
            search: {
                // Search capability only (routes, Lambda, query table, web page, CLI, MCP); recording
                // of audit events is not affected. Absent = true (false in aws-eusc). Refused as true in aws-eusc.
                enabled: boolean;
                maxQueryWindowDays: number; // days a search may span (default 31, ceiling 366)
                maxRows: number; // rows a search returns (default 1000, ceiling 10000)
                maxConcurrentQueries: number; // open searches VAMS-wide (default 5, ceiling 20)
                maxConcurrentQueriesPerUser: number; // open searches per user (default 2, at most the VAMS-wide value)
                queryDeadlineSeconds: number; // a search is stopped after this (default 300, ceiling 900)
                longPollWaitSeconds: number; // server wait of one poll (default 20, ceiling min(25, API timeout - 4))
                maxContainsTermLength: number; // characters of one contains term (default 64, ceiling 128)
                maxContainsTerms: number; // contains terms per search (default 3, ceiling 5)
                handleRetentionMinutes: number; // minutes a search handle (and its contains terms) lives after its last activity (default 60, 5 to 1440)
            };
        };
        uploadSessions: {
            // Resumable, session-tracked uploads (#1528). false = no files table, finaliser queue, alarms,
            // or UPLOADSESSIONS switch; the asset bucket lifecycle rules keep today's values. Absent = true.
            enabled: boolean;
            expiryDays: number; // days until an open session expires, not extendable (default 7, 1 to 30)
            maxOpenSessionsPerUser: number; // open sessions per user (default 25, 1 to 200)
            defaultPartSizeMiB: number; // part size of a session file (default 32, 5 to 512)
            maxFilesPerSession: number; // files per session (default 10000, up to 100000)
            maxSessionBytesGiB: number; // declared bytes per session (default 10240 = 10 TiB, at most the per-user value)
            maxOpenBytesPerUserGiB: number; // declared bytes across one user's open sessions (default 51200 = 50 TiB)
            urlExpirySeconds: number; // lifetime of a presigned part URL (default 3600, 300 to 86400)
            clientRequestsPerSecond: number; // API rate advertised to clients (default 5, 1 to 10)
            moveMaxConcurrency: number; // concurrent finaliser moves (default 10, 2 to 20)
        };
        api: {
            apiType: string;
            apiGatewayRest: {
                globalRateLimit: number;
                globalBurstLimit: number;
                endpointType: "REGIONAL" | "PRIVATE";
                optionalExternalPrivateApigVPCEId: string;
                apiGatewayTimeoutTime: number;
                customDomain: {
                    enabled: boolean;
                    domainHost: string;
                    certificateArn: string;
                    optionalHostedZoneId: string;
                };
            };
        };
        metadataSchema: {
            autoLoadDefaultAssetLinksSchema: boolean;
            autoLoadDefaultDatabaseSchema: boolean;
            autoLoadDefaultAssetSchema: boolean;
            autoLoadDefaultAssetFileSchema: boolean;
        };
        compliance: {
            autoLoadDefaultSchema: boolean;
            quarantineBlocksDownload: boolean;
        };
    };
}

//Internal variables to add to config that should not go into a normal config file (debugging only)
export interface Config extends ConfigPublic {
    enableCdkNag: boolean;
    dockerDefaultPlatform: string;
    s3AdditionalBucketPolicyJSON: any | undefined;
    iamRoleCustomizationJSON: any | undefined; // Loaded from policy/iamRoleConfig.json
    wafPolicyJSON: any | undefined; // Loaded from policy/wafPolicyConfig.json (undefined = legacy default rules)
    openSearchAssetIndexName: string; // Asset index name
    openSearchFileIndexName: string; // File index name
    openSearchAssetIndexNameSSMParam: string;
    openSearchFileIndexNameSSMParam: string;
    openSearchDomainEndpointSSMParam: string;
    vectorIndexName: string; // DynamoDB vector index on the embeddings table, derived from app.vectorSearch
    locationServiceApiKeyArnSSMParam: string; // Location Service API key SSM parameter
    webUrlDeploymentSSMParam: string; // Web URL Deployment SSM parameter
    resourceNamesSSMParamPrefix: string; // Prefix for resource-name SSM parameters
}
